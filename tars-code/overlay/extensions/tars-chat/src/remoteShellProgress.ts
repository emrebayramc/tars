import { activeShellStatusForSession } from "./shellProcessRegistry";

/** Observation only: never executes, extends, or cancels an operation. */
export function startRemoteShellProgress(
  sessionId: string,
  callIds: ReadonlySet<string>,
  emit: (message: string) => void,
): () => void {
  const timer = setInterval(() => {
    for (const shell of activeShellStatusForSession(sessionId)) {
      if (!callIds.has(shell.callId)) continue;
      const output = shell.lastOutputAtMs === undefined
        ? "no output yet"
        : `${shell.outputBytes} output bytes; last output ${Math.max(0, Math.floor((Date.now() - shell.lastOutputAtMs) / 1000))}s ago`;
      emit(`Shell [${shell.callId}] running for ${shell.elapsedSeconds}s; ${output}; timeout ${shell.timeoutSeconds}s. Output is available in the TARS terminal.`);
    }
  }, 10_000);
  return () => clearInterval(timer);
}
