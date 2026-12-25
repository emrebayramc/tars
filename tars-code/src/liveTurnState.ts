import type { ChatSurface } from "./host";

import {
  markWatchTerminalDelivered,
  type SurfaceState,
  type WatchResumeCursor,
  watchDoneKey,
  watchErrorKey,
} from "./watchState";

export interface CommentaryPayload {
  id: string;
  delta: string;
  after_user_turn_uid?: string;
}

export interface NextActionPayload {
  kind: "execute" | "wait" | "input";
  scope?: "continuation" | "correction" | "new_goal";
  text?: string;
  prerequisite?: string;
}

export interface LiveTurnDonePayload {
  text: string;
  session_id: string;
  approval?: string;
  turn_id?: number;
  turn_uid?: string;
  request_id?: string;
  rejected_queued_message_id?: string;
  session_draining?: boolean;
  delivery_assessment?: Record<string, unknown>;
  tool_availability?: Array<Record<string, unknown>>;
  next_action?: NextActionPayload;
  selected_work?: { text: string; root_id: string; node_id: string; revision: number };
  mode?: string;
  questions?: Array<{ id: string; prompt: string; options: Array<{ id: string; label: string; scope?: "continuation" | "correction" | "new_goal" }>; allow_multiple?: boolean }>;
  questions_preamble?: string;
  sessions?: Array<{ id: string; title: string; updated_at: string }>;
}

export interface LiveTurnErrorPayload {
  text: string;
  turn_id?: number;
  turn_uid?: string;
}

export interface DeliveredTerminalResult {
  delivered: boolean;
  key: string;
  suppressed: boolean;
}

export function advanceWatchResumeCursorForEvent(
  cursor: WatchResumeCursor,
  eventType: "progress" | "text_delta" | "reasoning_delta" | "commentary" | "fileChanged",
  charCount = 0,
): void {
  if (eventType === "progress") {
    cursor.progressOffset += 1;
  } else if (eventType === "text_delta") {
    cursor.textCharOffset += Math.max(0, charCount);
  } else if (eventType === "reasoning_delta") {
    cursor.reasoningCharOffset += Math.max(0, charCount);
  } else if (eventType === "commentary") {
    cursor.commentaryOffset += 1;
  } else if (eventType === "fileChanged") {
    cursor.fileChangeOffset += 1;
  }
}

export function deliverDoneEventToWebview(options: {
  webview: ChatSurface;
  sessionId: string;
  state: SurfaceState;
  payload: LiveTurnDonePayload;
  emitOutput?: boolean;
  sendSessionUpdate?: (message: Record<string, unknown>) => void;
}): DeliveredTerminalResult {
  const { webview, sessionId, state, payload } = options;
  const terminalKey = watchDoneKey(sessionId, payload);
  if (options.emitOutput === false) {
    return { delivered: false, key: terminalKey, suppressed: true };
  }
  const delivered = markWatchTerminalDelivered(state, terminalKey);
  if (delivered) {
    webview.postMessage({
      type: "chatResult",
      sessionId,
      text: payload.text,
      turn_id: payload.turn_id,
      turn_uid: payload.turn_uid,
      nextAction: payload.next_action,
      selectedWork: payload.selected_work,
      deliveryAssessment: payload.delivery_assessment,
      toolAvailability: payload.tool_availability,
      mode: payload.mode,
      approval: payload.approval,
      questions: payload.questions,
      questionsPreamble: payload.questions_preamble,
      rejectedQueuedMessageId: payload.rejected_queued_message_id,
      ...(payload.session_draining === true ? { sessionDraining: true } : {}),
    });
    const updateMessage = {
      type: "updateSessions",
      sessionId: payload.session_id,
      sessions: payload.sessions,
    };
    if (payload.sessions && options.sendSessionUpdate) {
      options.sendSessionUpdate(updateMessage);
    } else if (payload.sessions) {
      webview.postMessage(updateMessage);
    }
  }
  return { delivered, key: terminalKey, suppressed: false };
}

export function deliverErrorEventToWebview(options: {
  webview: ChatSurface;
  sessionId: string;
  state: SurfaceState;
  payload: LiveTurnErrorPayload;
  emitOutput?: boolean;
}): DeliveredTerminalResult {
  const { webview, sessionId, state, payload } = options;
  const terminalKey = watchErrorKey(sessionId, payload);
  if (options.emitOutput === false) {
    return { delivered: false, key: terminalKey, suppressed: true };
  }
  const delivered = markWatchTerminalDelivered(state, terminalKey);
  if (delivered) {
    webview.postMessage({ type: "chatError", sessionId, text: payload.text });
  }
  return { delivered, key: terminalKey, suppressed: false };
}
