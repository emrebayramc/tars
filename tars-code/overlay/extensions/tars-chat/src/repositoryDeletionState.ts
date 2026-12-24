import type { ChatSurface } from "./host";
import type { SurfaceState } from "./watchState";
import type { SessionSummary } from "./sessionMessages";

export function clearDeletedSessionState(
  ids: string[],
  options: {
    currentSessionId: () => string | undefined;
    clearGlobal: () => void;
    getLastSessionId: () => string | undefined;
    persistLastSessionId: (id: string) => void;
    getLastKnownSessions: () => SessionSummary[];
    setLastKnownSessions: (sessions: SessionSummary[]) => void;
    allOpenWebviews: () => ChatSurface[];
    surfaceState: (webview: ChatSurface) => SurfaceState;
    stopWatchStream: (webview: ChatSurface) => void;
  },
): void {
  if (options.currentSessionId() && ids.includes(options.currentSessionId()!)) options.clearGlobal();
  const lastId = options.getLastSessionId();
  if (lastId && ids.includes(lastId)) options.persistLastSessionId("");
  options.setLastKnownSessions(options.getLastKnownSessions().filter(session => !ids.includes(session.id)));
  for (const surface of options.allOpenWebviews()) {
    const state = options.surfaceState(surface);
    if (!ids.includes(state.currentSessionId || "")) continue;
    options.stopWatchStream(surface);
    state.sessionCookie = undefined;
    state.currentSessionId = undefined;
    state.lastConfirmedSessionId = undefined;
  }
}
