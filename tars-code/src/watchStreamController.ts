import { buildTaskUpdateMessage } from './taskUpdateMessage';
import { backendScopeId } from './backendSessionScope';
import type { ChatSurface } from './host';
import { shouldWatchHandleToolExecute, takeOverForWatchToolExecute } from './watchStreamToolTakeover';
import { installStreamLivenessWatchdog } from './streamLiveness';
import { dispatchRemoteToolExecute } from './streamToolExecution';
import { refreshPersistedTranscript } from './watchTranscriptRefresh';
import { buildLoadSessionMessage, type SessionSummary } from './sessionMessages';
import {
  type ActiveModelPayload,
  type ContextInspectorPayload,
  type LiveStreamSnapshot,
  type SkillsPayload,
  type SurfaceState,
  type UsagePayload,
  emptyWatchCursor,
  markWatchTerminalsDeliveredFromHistory,
  watchCursorFromSnapshot,
  watchDoneKey,
  watchErrorKey,
} from './watchState';
import {
  advanceWatchResumeCursorForEvent,
  deliverDoneEventToWebview,
  deliverErrorEventToWebview,
  type CommentaryPayload,
  type LiveTurnDonePayload,
} from './liveTurnState';

export interface CreateWatchStreamControllerOptions {
  surfaceState: (webview: ChatSurface) => SurfaceState;
  isSurfaceDisposed: (webview: ChatSurface) => boolean;
  allOpenWebviews: () => ChatSurface[];
  activeChatWebview: () => ChatSurface | undefined;
  getCurrentSessionId: () => string | undefined;
  getGlobalWatchRetryTimer: () => ReturnType<typeof setTimeout> | undefined;
  setGlobalWatchRetryTimer: (timer: ReturnType<typeof setTimeout> | undefined) => void;
  getGlobalWatchAbort: () => AbortController | undefined;
  setGlobalWatchAbort: (abort: AbortController | undefined) => void;
  requestHeaders: (webview?: ChatSurface) => Record<string, string>;
  modelHeaders?: (origin: string, scope: string) => Promise<Record<string, string>>;
  nodeFetch: typeof globalThis.fetch;
  setLastKnownSessions: (sessions: SessionSummary[]) => void;
  serverUrl: () => string;
  initPanel: (webview: ChatSurface, preserveStreaming?: boolean) => Promise<void>;
  formatError: (err: unknown) => string;
  tarsDiagLine: (line: string) => void;
  handleRemoteToolExecute: (
    webview: ChatSurface,
    base: string,
    sid: string | undefined,
    eventData: string,
    label: string,
    isCurrent?: () => boolean,
  ) => Promise<void>;
  broadcastToWebviews: (message: Record<string, unknown>) => void;
  getSidebarWebview: () => ChatSurface | undefined;
  getChatPanelWebview: () => ChatSurface | undefined;
  getActiveAbort: (sid: string) => AbortController | undefined;
  /** Test seam for exercising the controller's liveness timeout wiring. */
  installLivenessWatchdog?: typeof installStreamLivenessWatchdog;
}

export interface WatchStreamController {
  stopWatchStream(webview?: ChatSurface): void;
  reconnectAfterChatStreamDrop(webview: ChatSurface, chatSessionId: string): Promise<void>;
  scheduleWatchReconnect(webview: ChatSurface, sid: string, delayMs?: number): void;
  setWatchResumeCursor(webview: ChatSurface, snapshot?: LiveStreamSnapshot | null): void;
  advanceWatchResumeCursor(webview: ChatSurface, eventType: string, charCount?: number): void;
  startWatchStream(webviewOrTakeover?: ChatSurface | boolean, maybeTakeover?: boolean): void;
}

export function createWatchStreamController(opts: CreateWatchStreamControllerOptions): WatchStreamController {
  function stopWatchStream(webview?: ChatSurface) {
    if (!webview) {
      for (const wv of opts.allOpenWebviews()) {
        stopWatchStream(wv);
      }
      const globalRetry = opts.getGlobalWatchRetryTimer();
      if (globalRetry) {
        opts.tarsDiagLine('watch stream: clearing global retry timer');
        clearTimeout(globalRetry);
        opts.setGlobalWatchRetryTimer(undefined);
      }
      const globalAbort = opts.getGlobalWatchAbort();
      if (globalAbort) {
        opts.tarsDiagLine('watch stream: aborting global stream');
        globalAbort.abort();
        opts.setGlobalWatchAbort(undefined);
      }
      return;
    }

    const state = opts.surfaceState(webview);
    const sid = state.currentSessionId || opts.getCurrentSessionId() || 'unknown';
    if (state.watchRetryTimer) {
      opts.tarsDiagLine(`watch stream ${sid}: clearing retry timer`);
      clearTimeout(state.watchRetryTimer);
      state.watchRetryTimer = undefined;
    }
    if (state.watchAbort) {
      opts.tarsDiagLine(`watch stream ${sid}: aborting active stream`);
      state.watchAbort.abort();
      state.watchAbort = undefined;
    }
  }

  async function reconnectAfterChatStreamDrop(webview: ChatSurface, chatSessionId: string): Promise<void> {
    const state = opts.surfaceState(webview);
    if (state.currentSessionId !== chatSessionId) {
      return;
    }
    state.chatStreamOwnsLiveEvents = false;
    opts.tarsDiagLine(`chat stream ${chatSessionId}: dropped; starting watch takeover and refreshing state`);
    startWatchStream(webview, true);
    await opts.initPanel(webview, true);
  }

  function scheduleWatchReconnect(webview: ChatSurface, sid: string, delayMs = 3000): void {
    if (opts.isSurfaceDisposed(webview)) {
      opts.tarsDiagLine(`watch stream ${sid}: surface closed; not scheduling reconnect`);
      return;
    }
    const state = opts.surfaceState(webview);
    const scheduledAbort = state.watchAbort;
    if (state.watchRetryTimer) {
      opts.tarsDiagLine(`watch stream ${sid}: replacing pending reconnect timer`);
      clearTimeout(state.watchRetryTimer);
    }
    opts.tarsDiagLine(`watch stream ${sid}: scheduling reconnect in ${delayMs}ms`);
    state.watchRetryTimer = setTimeout(() => {
      state.watchRetryTimer = undefined;
      if (opts.isSurfaceDisposed(webview)) {
        opts.tarsDiagLine(`watch stream ${sid}: reconnect timer skipped because the surface closed`);
        return;
      }
      const activeWatch = state.watchAbort;
      if (state.currentSessionId !== sid) {
        opts.tarsDiagLine(`watch stream ${sid}: reconnect timer skipped current=${state.currentSessionId || '(none)'} aborted=${activeWatch?.signal.aborted === true}`);
        return;
      }
      if (activeWatch && activeWatch !== scheduledAbort && !activeWatch.signal.aborted) {
        opts.tarsDiagLine(`watch stream ${sid}: reconnect timer skipped because a newer watch is active`);
        return;
      }
      opts.tarsDiagLine(`watch stream ${sid}: reconnect timer fired; starting takeover watch`);
      startWatchStream(webview, true);
    }, delayMs);
  }

  function setWatchResumeCursor(webview: ChatSurface, snapshot?: LiveStreamSnapshot | null): void {
    const state = opts.surfaceState(webview);
    state.watchResumeCursor = watchCursorFromSnapshot(snapshot);
  }

  function advanceWatchResumeCursor(webview: ChatSurface, eventType: string, charCount = 0): void {
    const cursor = opts.surfaceState(webview).watchResumeCursor;
    if (eventType === 'progress' || eventType === 'text_delta' || eventType === 'reasoning_delta' || eventType === 'commentary' || eventType === 'fileChanged') {
      advanceWatchResumeCursorForEvent(cursor, eventType, charCount);
    }
  }

  function startWatchStream(webviewOrTakeover?: ChatSurface | boolean, maybeTakeover = false) {
    const webview = typeof webviewOrTakeover === 'object' ? webviewOrTakeover : opts.activeChatWebview();
    const takeover = typeof webviewOrTakeover === 'boolean' ? webviewOrTakeover : maybeTakeover;
    if (!webview) {
      return;
    }
    if (opts.isSurfaceDisposed(webview)) {
      return;
    }
    const state = opts.surfaceState(webview);
    const sid = state.currentSessionId || opts.getCurrentSessionId();
    if (!sid) {
      return;
    }
    const requestedOrigin = opts.serverUrl();
    const requestedScope = backendScopeId(requestedOrigin);
    stopWatchStream(webview);

    const abort = new AbortController();
    state.watchAbort = abort;
    const watchUrl = new URL(`${requestedOrigin}/api/sessions/${sid}/watch`);
    watchUrl.searchParams.set('follow', '1');
    if (state.watchResumeCursor.turnUid) {
      watchUrl.searchParams.set('turn_uid', state.watchResumeCursor.turnUid);
    }
    if (takeover) {
      watchUrl.searchParams.set('takeover', '1');
    }
    if (state.watchResumeCursor.progressOffset > 0) {
      watchUrl.searchParams.set('progress_offset', String(state.watchResumeCursor.progressOffset));
    }
    if (state.watchResumeCursor.textCharOffset > 0) {
      watchUrl.searchParams.set('text_char_offset', String(state.watchResumeCursor.textCharOffset));
    }
    if (state.watchResumeCursor.reasoningCharOffset > 0) {
      watchUrl.searchParams.set('reasoning_char_offset', String(state.watchResumeCursor.reasoningCharOffset));
    }
    if (state.watchResumeCursor.commentaryOffset > 0) {
      watchUrl.searchParams.set('commentary_offset', String(state.watchResumeCursor.commentaryOffset));
    }
    if (state.watchResumeCursor.fileChangeOffset > 0) {
      watchUrl.searchParams.set('file_change_offset', String(state.watchResumeCursor.fileChangeOffset));
    }

    opts.tarsDiagLine(`watch stream ${sid}: starting takeover=${takeover}`);

    let livenessTripped = false;
    let terminalEventSeen = false;
    let followsSession = false;
    let refreshingTranscript = false;
    const ownsWatch = () => !abort.signal.aborted && !opts.isSurfaceDisposed(webview)
      && state.watchAbort === abort && state.currentSessionId === sid
      && backendScopeId(opts.serverUrl()) === requestedScope;
    const refreshTranscript = () => {
      if (refreshingTranscript) return;
      refreshingTranscript = true;
      void refreshPersistedTranscript({
        webview, sessionId: sid, serverUrl: requestedOrigin, signal: abort.signal,
        isCurrent: () => ownsWatch() && !state.chatStreamOwnsLiveEvents,
        requestHeaders: opts.requestHeaders, nodeFetch: opts.nodeFetch,
        formatError: opts.formatError, tarsDiagLine: opts.tarsDiagLine,
        applySnapshot: payload => {
          state.lastKnownHistoryLength = payload.history?.length ?? 0;
          if (payload.sessions) opts.setLastKnownSessions(payload.sessions);
          markWatchTerminalsDeliveredFromHistory(state, sid, payload.history);
          setWatchResumeCursor(webview, payload.live_stream);
          state.watchResumeCursor.turnUid = payload.live_stream?.turn_uid
            ?? payload.turns?.at(-1)?.turn_uid ?? '';
          state.watchResumeCursor.evidenceRounds = payload.turn_evidence_rounds?.length ?? 0;
          webview.postMessage({
            ...buildLoadSessionMessage(sid, payload, true), reconcileTranscript: true,
          });
          startWatchStream(webview, takeover);
        },
      }).then(applied => {
        if (!applied && ownsWatch()) {
          scheduleWatchReconnect(webview, sid);
        }
      });
    };

    (async () => {
      let liveness: ReturnType<typeof installStreamLivenessWatchdog> | undefined;
      try {
        const authHeaders = opts.requestHeaders(webview);
        let modelHeaders: Record<string, string> = {};
        try {
          modelHeaders = (await opts.modelHeaders?.(requestedOrigin, requestedScope)) ?? {};
        } catch {
          opts.tarsDiagLine(`watch stream ${sid}: model credentials unavailable; continuing with session authentication`);
        }
        if (abort.signal.aborted || backendScopeId(opts.serverUrl()) !== requestedScope
          || opts.surfaceState(webview).currentSessionId !== sid) return;
        const res = await opts.nodeFetch(watchUrl.toString(), {
          headers: { ...authHeaders, ...modelHeaders, "X-TARS-Client-Model-Resume": "1" },
          signal: abort.signal,
        });
        if (!res.ok || !res.body) {
          if (res.status === 404) {
            opts.tarsDiagLine(`watch stream ${sid}: HTTP 404; stopping reconnect for missing session`);
            stopWatchStream(webview);
            await opts.initPanel(webview, true).catch(err => opts.tarsDiagLine(`watch stream ${sid}: state refresh after 404 failed: ${opts.formatError(err)}`));
            return;
          }
          opts.tarsDiagLine(`watch stream ${sid}: HTTP ${res.status}; retrying state reload`);
          if (res.status !== 401 && res.status !== 403) {
            scheduleWatchReconnect(webview, sid);
          }
          return;
        }

        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        let eventType = '';
        let eventData = '';

        liveness = (opts.installLivenessWatchdog ?? installStreamLivenessWatchdog)({
          abort,
          label: 'watch stream',
          sessionId: sid,
          diag: (line: string) => {
            livenessTripped = true;
            opts.tarsDiagLine(line);
          },
          onTimeout: () => {
            void reader.cancel().catch(error => opts.tarsDiagLine(
              `watch stream sid=${sid}: failed to cancel stalled reader: ${opts.formatError(error)}`,
            ));
          },
        });

        while (true) {
          liveness.waitingForBytes();
          const { done, value } = await reader.read();
          liveness.gotBytes();
          if (done || abort.signal.aborted) {
            opts.tarsDiagLine(`watch stream ${sid}: reader ended done=${done} aborted=${abort.signal.aborted}`);
            break;
          }
          if (opts.surfaceState(webview).currentSessionId !== sid) {
            opts.tarsDiagLine(`watch stream ${sid}: stopping because active session changed to ${opts.surfaceState(webview).currentSessionId || '(none)'}`);
            break;
          }

          buffer += decoder.decode(value, { stream: true });
          const lines = buffer.split('\n');
          buffer = lines.pop() || '';

          for (const rawLine of lines) {
            const line = rawLine.replace(/\r$/, '');
            if (line.startsWith('event: ')) {
              eventType = line.slice(7).trim();
            } else if (line.startsWith('data: ')) {
              eventData = line.slice(6);
            } else if (line === '' && eventType) {
              if (eventType === 'watch_ready' || eventType === 'turn_changed') {
                const d = JSON.parse(eventData) as {
                  follow?: boolean; turn_uid?: string; history_length: number;
                };
                if (eventType === 'watch_ready') {
                  followsSession = d.follow === true;
                }
                if (eventType === 'turn_changed' || d.turn_uid !== state.watchResumeCursor.turnUid) {
                  state.watchResumeCursor = { ...emptyWatchCursor(), turnUid: d.turn_uid };
                  terminalEventSeen = false;
                }
                if (!state.chatStreamOwnsLiveEvents && (
                  eventType === 'turn_changed' || d.history_length !== state.lastKnownHistoryLength
                )) {
                  opts.tarsDiagLine(`watch stream ${sid}: reconciling transcript for turn ${d.turn_uid || '(none)'}`);
                  refreshTranscript();
                }
                eventType = '';
                eventData = '';
                continue;
              }
              // Keep dispatching tools while history loads. Display events are
              // restored from the snapshot and its replacement watch's cursors.
              if (refreshingTranscript && eventType !== 'tool_execute') {
                eventType = '';
                eventData = '';
                continue;
              }
              const passiveWatchDuringChat = !takeover && state.chatStreamOwnsLiveEvents && opts.surfaceState(webview).currentSessionId === sid;
              if (
                passiveWatchDuringChat &&
                (eventType === 'admission_progress' || eventType === 'progress' || eventType === 'text_delta' || eventType === 'reasoning_delta' || eventType === 'commentary' || eventType === 'fileChanged' || eventType === 'contextUpdate' || eventType === 'skillUpdate' || eventType === 'modelUpdate' || eventType === 'usageUpdate')
              ) {
                if (eventType === 'progress' && eventData) {
                  advanceWatchResumeCursorForEvent(state.watchResumeCursor, 'progress');
                } else if (eventType === 'text_delta' && eventData) {
                  const d = JSON.parse(eventData) as { delta: string };
                  advanceWatchResumeCursorForEvent(state.watchResumeCursor, 'text_delta', d.delta.length);
                } else if (eventType === 'reasoning_delta' && eventData) {
                  const d = JSON.parse(eventData) as { delta: string };
                  advanceWatchResumeCursorForEvent(state.watchResumeCursor, 'reasoning_delta', d.delta.length);
                } else if (eventType === 'commentary') {
                  advanceWatchResumeCursorForEvent(state.watchResumeCursor, 'commentary');
                } else if (eventType === 'fileChanged') {
                  advanceWatchResumeCursorForEvent(state.watchResumeCursor, 'fileChanged');
                } else if (eventType === 'contextUpdate' && eventData) {
                  const sidebarWebview = opts.getSidebarWebview();
                  if (sidebarWebview && sidebarWebview !== opts.getChatPanelWebview()) {
                    const d = JSON.parse(eventData) as ContextInspectorPayload;
                    try {
                      sidebarWebview.postMessage({
                        type: 'contextUpdate', sessionId: sid, contextInspector: d,
                      });
                    } catch {
                      // webview disposed
                    }
                  }
                } else if (eventType === 'skillUpdate' && eventData) {
                  const sidebarWebview = opts.getSidebarWebview();
                  if (sidebarWebview && sidebarWebview !== opts.getChatPanelWebview()) {
                    const d = JSON.parse(eventData) as SkillsPayload;
                    try {
                      sidebarWebview.postMessage({
                        type: 'skillUpdate', sessionId: sid, skills: d,
                      });
                    } catch {
                      // webview disposed
                    }
                  }
                } else if (eventType === 'modelUpdate' && eventData) {
                  const d = JSON.parse(eventData) as ActiveModelPayload;
                  opts.broadcastToWebviews({ type: 'modelUpdate', sessionId: sid, activeModel: d });
                } else if (eventType === 'usageUpdate' && eventData) {
                  const d = JSON.parse(eventData) as UsagePayload;
                  opts.broadcastToWebviews({ type: 'usageUpdate', sessionId: sid, usage: d });
                }
                eventType = '';
                eventData = '';
              } else if (eventType === 'update' && eventData) {
                const d = JSON.parse(eventData) as { history_length: number; last_role?: string };
                const historyAdvanced = d.history_length > state.lastKnownHistoryLength;
                if (!followsSession) {
                  state.lastKnownHistoryLength = Math.max(state.lastKnownHistoryLength, d.history_length);
                }
                if (historyAdvanced && !state.chatStreamOwnsLiveEvents) {
                  if (followsSession) refreshTranscript();
                  else void opts.initPanel(webview, true);
                }
              } else if (eventType === 'turn_evidence' && eventData) {
                const d = JSON.parse(eventData) as { rounds: number };
                if (!state.chatStreamOwnsLiveEvents && (
                  !followsSession || d.rounds !== (state.watchResumeCursor.evidenceRounds ?? 0)
                )) {
                  if (followsSession) refreshTranscript();
                  else void opts.initPanel(webview, true);
                }
              } else if (eventType === 'admission_progress' && eventData) {
                const d = JSON.parse(eventData) as { text: string };
                webview.postMessage({ type: 'progress', sessionId: sid, lines: [d.text] });
              } else if (eventType === 'progress' && eventData) {
                const d = JSON.parse(eventData) as { text: string };
                advanceWatchResumeCursorForEvent(state.watchResumeCursor, 'progress');
                webview.postMessage({ type: 'progress', sessionId: sid, lines: [d.text] });
                webview.postMessage({ type: 'thinking', sessionId: sid, text: '' });
              } else if (eventType === 'text_delta' && eventData) {
                const d = JSON.parse(eventData) as { delta: string };
                advanceWatchResumeCursorForEvent(state.watchResumeCursor, 'text_delta', d.delta.length);
                webview.postMessage({ type: 'text_delta', sessionId: sid, delta: d.delta });
              } else if (eventType === 'reasoning_delta' && eventData) {
                const d = JSON.parse(eventData) as { delta: string };
                advanceWatchResumeCursorForEvent(state.watchResumeCursor, 'reasoning_delta', d.delta.length);
                webview.postMessage({ type: 'reasoning_delta', sessionId: sid, delta: d.delta });
              } else if (eventType === 'commentary' && eventData) {
                const d = JSON.parse(eventData) as CommentaryPayload;
                advanceWatchResumeCursorForEvent(state.watchResumeCursor, 'commentary');
                webview.postMessage({ type: 'commentary', sessionId: sid, ...d });
              } else if (eventType === 'tool_execute' && eventData) {
                if (!shouldWatchHandleToolExecute(state, sid, takeover)) {
                  opts.tarsDiagLine(`watch stream ${sid}: ignoring tool_execute while chat owns live events`);
                } else {
                  if (takeOverForWatchToolExecute(state, sid, activeSid => opts.getActiveAbort(activeSid), takeover)) {
                    opts.tarsDiagLine(`watch stream ${sid}: actionable tool_execute arrived on takeover watch while chat claimed live events; taking over`);
                  }
                  dispatchRemoteToolExecute({
                    execute: () => opts.handleRemoteToolExecute(webview, opts.serverUrl(), sid, eventData, 'watch',
                      () => !abort.signal.aborted && state.watchAbort === abort
                        && state.currentSessionId === sid && !state.chatStreamOwnsLiveEvents),
                    formatError: opts.formatError,
                    tarsDiagLine: opts.tarsDiagLine,
                    context: `watch stream ${sid}: remote tool execution failed`,
                  });
                }
              } else if (eventType === 'fileChanged' && eventData) {
                advanceWatchResumeCursorForEvent(state.watchResumeCursor, 'fileChanged');
              } else if (eventType === 'taskUpdate' && eventData) {
                opts.broadcastToWebviews(buildTaskUpdateMessage(sid, eventData));
              } else if (eventType === 'contextUpdate' && eventData) {
                const d = JSON.parse(eventData) as ContextInspectorPayload;
                opts.broadcastToWebviews({ type: 'contextUpdate', sessionId: sid, contextInspector: d });
              } else if (eventType === 'skillUpdate' && eventData) {
                const d = JSON.parse(eventData) as SkillsPayload;
                opts.broadcastToWebviews({ type: 'skillUpdate', sessionId: sid, skills: d });
              } else if (eventType === 'modelUpdate' && eventData) {
                const d = JSON.parse(eventData) as ActiveModelPayload;
                opts.broadcastToWebviews({ type: 'modelUpdate', sessionId: sid, activeModel: d });
              } else if (eventType === 'usageUpdate' && eventData) {
                const d = JSON.parse(eventData) as UsagePayload;
                opts.broadcastToWebviews({ type: 'usageUpdate', sessionId: sid, usage: d });
              } else if (eventType === 'session_drain' && eventData) {
                const data = JSON.parse(eventData) as { draining?: boolean };
                webview.postMessage({ type: 'sessionDrain', sessionId: sid, draining: data.draining === true });
              } else if (eventType === 'done' && eventData) {
                const d = JSON.parse(eventData) as LiveTurnDonePayload;
                const terminalKey = watchDoneKey(sid, d);
                terminalEventSeen = true;
                if (state.watchDeliveredTerminalKeys.includes(terminalKey)) {
                  opts.tarsDiagLine(`watch stream ${sid}: skipping duplicate terminal done key=${terminalKey}`);
                  eventType = '';
                  eventData = '';
                  continue;
                }
                if (state.chatStreamOwnsLiveEvents) {
                  opts.tarsDiagLine(`watch stream ${sid}: terminal done arrived while chat owned live events; forcing takeover`);
                  state.chatStreamOwnsLiveEvents = false;
                  const active = opts.getActiveAbort(sid);
                  if (active && !active.signal.aborted) {
                    active.abort();
                  }
                }
                const terminalResult = deliverDoneEventToWebview({
                  webview,
                  sessionId: sid,
                  state,
                  payload: d,
                  emitOutput: !state.chatStreamOwnsLiveEvents,
                  sendSessionUpdate: (message) => opts.broadcastToWebviews(message),
                });
                if (!terminalResult.delivered && !terminalResult.suppressed) {
                  opts.tarsDiagLine(`watch stream ${sid}: skipping duplicate terminal done key=${terminalResult.key}`);
                }
              } else if (eventType === 'error' && eventData) {
                const d = JSON.parse(eventData) as { text: string; turn_id?: number; turn_uid?: string };
                terminalEventSeen = true;
                const terminalKey = watchErrorKey(sid, d);
                if (state.watchDeliveredTerminalKeys.includes(terminalKey)) {
                  opts.tarsDiagLine(`watch stream ${sid}: skipping duplicate terminal error key=${terminalKey}`);
                  eventType = '';
                  eventData = '';
                  continue;
                }
                if (state.chatStreamOwnsLiveEvents) {
                  opts.tarsDiagLine(`watch stream ${sid}: terminal error arrived while chat owned live events; forcing takeover`);
                  state.chatStreamOwnsLiveEvents = false;
                  const active = opts.getActiveAbort(sid);
                  if (active && !active.signal.aborted) {
                    active.abort();
                  }
                }
                const terminalResult = deliverErrorEventToWebview({
                  webview,
                  sessionId: sid,
                  state,
                  payload: d,
                  emitOutput: !state.chatStreamOwnsLiveEvents,
                });
                if (!terminalResult.delivered && !terminalResult.suppressed) {
                  opts.tarsDiagLine(`watch stream ${sid}: skipping duplicate terminal error key=${terminalResult.key}`);
                }
              }
              eventType = '';
              eventData = '';
            }
          }
        }
      } catch (e: unknown) {
        if (e instanceof Error && e.name === 'AbortError') {
          if (
            (!terminalEventSeen || followsSession)
            && livenessTripped
            && !opts.isSurfaceDisposed(webview)
            && opts.surfaceState(webview).watchAbort === abort
            && opts.surfaceState(webview).currentSessionId === sid
          ) {
            scheduleWatchReconnect(webview, sid);
          }
          return;
        }
        opts.tarsDiagLine(`watch stream ${sid}: ${String(e)}; retrying state reload`);
      } finally {
        liveness?.dispose();
      }

      if (
        (!terminalEventSeen || followsSession)
        && (!abort.signal.aborted || livenessTripped)
        && !opts.isSurfaceDisposed(webview)
        && opts.surfaceState(webview).watchAbort === abort
        && opts.surfaceState(webview).currentSessionId === sid
      ) {
        scheduleWatchReconnect(webview, sid);
      }
    })();
  }

  return {
    stopWatchStream,
    reconnectAfterChatStreamDrop,
    scheduleWatchReconnect,
    setWatchResumeCursor,
    advanceWatchResumeCursor,
    startWatchStream,
  };
}
