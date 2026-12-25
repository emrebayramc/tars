import type { ChatPanel, ChatSurface } from "./host";

import {
  activeChatWebview as pickActiveChatWebview,
  allOpenWebviews as collectOpenWebviews,
  broadcastToWebviews as postToWebviews,
} from "./webviewSurfaceHelpers";

export function createExtensionWebviewSurfaces(options: {
  getDashboardWebview: () => ChatSurface | undefined;
  editorChatPanels: Set<ChatPanel>;
  getChatPanelWebview: () => ChatSurface | undefined;
}) {
  const allOpenWebviews = (): ChatSurface[] =>
    collectOpenWebviews(options.getDashboardWebview(), options.editorChatPanels);
  const activeChatWebview = (): ChatSurface | undefined =>
    pickActiveChatWebview(options.getChatPanelWebview(), options.getDashboardWebview());
  const broadcastToWebviews = (message: Record<string, unknown>): void => {
    postToWebviews(allOpenWebviews(), message);
  };

  return { activeChatWebview, allOpenWebviews, broadcastToWebviews };
}
