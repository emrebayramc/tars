export type StallCause = "blocked" | "starved" | "mixed";

export interface EventLoopStallReport {
  lagMs: number;
  sampleIntervalMs: number;
  cpuMs: number;
  cpuRatio: number;
  cause: StallCause;
}

export interface EventLoopMonitorOptions {
  onStall: (report: EventLoopStallReport) => void;
  thresholdMs?: number;
  sampleIntervalMs?: number;
  now?: () => number;
  cpuUsage?: (previous?: NodeJS.CpuUsage) => NodeJS.CpuUsage;
  setTimer?: (handler: () => void, ms: number) => NodeJS.Timeout;
  clearTimer?: (handle: NodeJS.Timeout) => void;
}

export interface EventLoopMonitor {
  dispose(): void;
}

export const DEFAULT_STALL_THRESHOLD_MS = 500;
export const DEFAULT_SAMPLE_INTERVAL_MS = 250;
export const BLOCKED_CPU_RATIO = 0.5;
export const STARVED_CPU_RATIO = 0.15;

export function classifyStall(cpuRatio: number): StallCause {
  if (cpuRatio >= BLOCKED_CPU_RATIO) {
    return "blocked";
  }
  if (cpuRatio <= STARVED_CPU_RATIO) {
    return "starved";
  }
  return "mixed";
}

/**
 * Reports how long the extension-host event loop was blocked.
 *
 * A blocked loop is what makes Stop and session-switch clicks appear to do
 * nothing: the webview messages are queued but cannot be handled. Without this
 * signal the blocker can only be guessed at from VS Code's own "extension host
 * is unresponsive" line, which names no culprit and carries no duration.
 *
 * Wall-clock lag alone cannot say whose fault the stall is. CPU time consumed
 * across the same window separates the two causes that need opposite fixes:
 * work this process ran without yielding ("blocked") versus the OS descheduling
 * this process under host CPU or memory pressure ("starved"), where no
 * extension change can help.
 */
export function startEventLoopMonitor(options: EventLoopMonitorOptions): EventLoopMonitor {
  const thresholdMs = options.thresholdMs ?? DEFAULT_STALL_THRESHOLD_MS;
  const sampleIntervalMs = options.sampleIntervalMs ?? DEFAULT_SAMPLE_INTERVAL_MS;
  const now = options.now ?? Date.now;
  const cpuUsage = options.cpuUsage ?? ((previous?: NodeJS.CpuUsage) => process.cpuUsage(previous));
  const setTimer = options.setTimer ?? setTimeout;
  const clearTimer = options.clearTimer ?? clearTimeout;

  let handle: NodeJS.Timeout | undefined;
  let disposed = false;
  let expectedAt = now() + sampleIntervalMs;
  let cpuMark = cpuUsage();

  const tick = (): void => {
    if (disposed) {
      return;
    }
    const lagMs = now() - expectedAt;
    const delta = cpuUsage(cpuMark);
    if (lagMs >= thresholdMs) {
      const cpuMs = (delta.user + delta.system) / 1000;
      const elapsedMs = lagMs + sampleIntervalMs;
      const cpuRatio = elapsedMs > 0 ? cpuMs / elapsedMs : 0;
      options.onStall({ lagMs, sampleIntervalMs, cpuMs, cpuRatio, cause: classifyStall(cpuRatio) });
    }
    cpuMark = cpuUsage();
    expectedAt = now() + sampleIntervalMs;
    handle = setTimer(tick, sampleIntervalMs);
  };

  handle = setTimer(tick, sampleIntervalMs);

  return {
    dispose(): void {
      disposed = true;
      if (handle !== undefined) {
        clearTimer(handle);
      }
      handle = undefined;
    },
  };
}
