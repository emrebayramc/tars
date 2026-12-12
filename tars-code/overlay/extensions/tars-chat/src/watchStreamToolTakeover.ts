export interface WatchToolTakeoverState {
  chatStreamOwnsLiveEvents: boolean;
  currentSessionId?: string;
}

export function shouldWatchHandleToolExecute(
  state: WatchToolTakeoverState,
  sessionId: string,
  takeover: boolean,
): boolean {
  return takeover || !state.chatStreamOwnsLiveEvents || state.currentSessionId !== sessionId;
}

/**
 * Transfer live-event ownership only on an explicit takeover watch.
 * Passive watches stay passive while a healthy chat stream owns live events;
 * explicit takeover watches remain the zombie-stream recovery path.
 */
export function takeOverForWatchToolExecute(
  state: WatchToolTakeoverState,
  sessionId: string,
  getActiveAbort: (sessionId: string) => AbortController | undefined,
  takeover = false,
): boolean {
  if (!takeover || !state.chatStreamOwnsLiveEvents || state.currentSessionId !== sessionId) {
    return false;
  }
  state.chatStreamOwnsLiveEvents = false;
  const active = getActiveAbort(sessionId);
  if (active && !active.signal.aborted) {
    active.abort();
  }
  return true;
}
