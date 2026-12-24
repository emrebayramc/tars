import type { ChatPanel, ChatSurface } from "./host";

import { updatePanelTitleForSession } from "./panelController";
import type { SessionSummary } from "./sessionMessages";
import type { SurfaceState } from "./watchState";

export function resolveSessionTitle(sessions: SessionSummary[], sessionId: string): string | undefined {
  const trimmedSessionId = (sessionId || "").trim();
  if (!trimmedSessionId) {
    return undefined;
  }
  const found = sessions.find((session) => session.id === trimmedSessionId);
  const trimmedTitle = (found?.title || "").trim();
  return trimmedTitle || undefined;
}

export function refreshEditorChatPanelTitles(options: {
  editorChatPanels: Set<ChatPanel>;
  surfaceState: (webview: ChatSurface) => SurfaceState;
  sessionTitleForId: (sessionId: string) => string | undefined;
}): void {
  for (const panel of options.editorChatPanels) {
    const sid = (options.surfaceState(panel.webview).currentSessionId || "").trim();
    const title = options.sessionTitleForId(sid);
    if (title) updatePanelTitleForSession(options.editorChatPanels, panel, sid, title);
  }
}
