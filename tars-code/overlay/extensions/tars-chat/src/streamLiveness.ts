// IDE-side liveness watchdog for the chat / watch SSE streams.
//
// Why this exists:
// A remote TARS backend dispatches IDE-bridge tool
// calls (Read/Glob/Shell/...) by writing a `tool_execute` SSE frame onto a
// long-lived HTTP response. Between the backend and the IDE there are several
// hops (ingress proxy, NAT, Wi-Fi). Any of them can silently break a
// TCP connection in a way both peers' OS layers still believe is alive: the
// backend's `signal_sse()` write returns success into the proxy's send buffer,
// the IDE's `reader.read()` blocks forever waiting for bytes that never come.
//
// Symptom: server logs
// `remote tool execution: sending 3 tool(s) to client`, waits 75s, raises
// `RuntimeError: Timed out waiting for remote tool results`. No
// `POST /api/tool-results` ever lands because the IDE never saw the
// `tool_execute` frame. `watch_for_disconnect` does not rotate the turn token
// because `request.is_disconnected()` still believes the socket is open.
//
// Cursor doesn't pay this cost because Cursor's agentic loop runs in the same
// process as the tool executor — there is no IDE↔server transport for tool
// dispatch (function call, not SSE frame). TARS keeps the cloud-hosted loop
// on purpose; the price is that the IDE side must enforce its own liveness on
// the streams that wire the loop to the local executor.
//
// What this gives us:
// During an active turn the server emits explicit `event: ping` SSE events
// every ~1.5s while quiet (see `event_generator` in `src/tars/server/server.py`
// and `watch_generator` in `src/tars/server/routes_watch.py`). On top of that
// `sse-starlette` writes `: ping` comment-keepalives every 15s. If no bytes
// arrive within `DEFAULT_STREAM_LIVENESS_TIMEOUT_MS` (default 30s, ~20x the
// quiet-period ping cadence and 2x the comment-keepalive interval), the
// stream is a zombie socket and we abort the underlying `AbortController` so
// the reader's catch path runs and triggers `reconnectAfterChatStreamDrop`
// (chat) or `scheduleWatchReconnect` (watch). The handoff opens
// `GET /api/sessions/<sid>/watch?takeover=1`, which lets the watch
// generator re-emit any pending
// `_pending_tool_events` that the dead chat socket swallowed.

export const DEFAULT_STREAM_LIVENESS_TIMEOUT_MS = 30_000;
export const DEFAULT_STREAM_LIVENESS_POLL_MS = 5_000;

export interface StreamLivenessWatchdog {
  waitingForBytes(): void;
  gotBytes(): void;
  tripped(): boolean;
  dispose(): void;
}

export interface InstallStreamLivenessOptions {
  abort: AbortController;
  label: string;
  sessionId: string;
  diag?: (line: string) => void;
  timeoutMs?: number;
  pollMs?: number;
  now?: () => number;
  /** Cancels a blocked reader after the stream has gone silent. */
  onTimeout?: () => void;
}

export function installStreamLivenessWatchdog(
  opts: InstallStreamLivenessOptions,
): StreamLivenessWatchdog {
  const timeoutMs = opts.timeoutMs ?? DEFAULT_STREAM_LIVENESS_TIMEOUT_MS;
  const pollMs = opts.pollMs ?? DEFAULT_STREAM_LIVENESS_POLL_MS;
  const now = opts.now ?? (() => Date.now());
  const diag = opts.diag ?? ((_line: string) => undefined);

  let waitingSince: number | null = null;
  let tripped = false;

  const interval = setInterval(() => {
    if (tripped) return;
    if (opts.abort.signal.aborted) return;
    if (waitingSince === null) return;
    const idle = now() - waitingSince;
    if (idle >= timeoutMs) {
      tripped = true;
      const idleSec = Math.round(idle / 1000);
      diag(
        `${opts.label} sid=${opts.sessionId}: no bytes from server in ${idleSec}s ` +
          `(timeout ${Math.round(timeoutMs / 1000)}s) — cancelling reader for SSE failover`,
      );
      try {
        opts.onTimeout?.();
      } catch (error) {
        diag(`${opts.label} sid=${opts.sessionId}: failed to cancel stalled reader: ${String(error)}`);
      }
      opts.abort.abort();
    }
  }, pollMs);

  return {
    waitingForBytes(): void {
      if (tripped) return;
      waitingSince = now();
    },
    gotBytes(): void {
      if (tripped) return;
      waitingSince = null;
    },
    tripped(): boolean {
      return tripped;
    },
    dispose(): void {
      clearInterval(interval);
    },
  };
}
