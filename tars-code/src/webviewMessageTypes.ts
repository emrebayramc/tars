import type { OpenTarsPanelOptions } from "./panelController";
import type { ChatSurface } from "./host";

import type {
  FileAttachment,
  QuestionAnswerSubmission,
} from "./chatStreamController";
import type { SessionSummary, SessionStatePayload } from "./sessionMessages";
import type { SurfaceState } from "./watchState";

export interface WebviewMessageControllerOptions {
  handleChat: (
    webview: ChatSurface,
    text: string,
    files?: FileAttachment[],
    mode?: string,
    approval?: import("./chatRetryQueue").ApprovalDecision,
    questionAnswers?: QuestionAnswerSubmission[],
    queuedMessageId?: string,
    queueOriginId?: string,
    selectedNextActionSource?: string,
  ) => Promise<void>;
  cancelChat: (webview: ChatSurface) => void;
  injectIntoTurn: (webview: ChatSurface, text: string, files?: FileAttachment[], messageId?: string, sessionId?: string) => Promise<void>;
  initPanel: (webview: ChatSurface, background?: boolean) => Promise<void>;
  startBackend: () => Promise<void>;
  checkHealth: (webview: ChatSurface) => Promise<void>;
  loadSettings: (webview: ChatSurface) => Promise<void>;
  saveSettings: (webview: ChatSurface, settings: Record<string, string>) => Promise<void>;
  loadUserRules: (webview: ChatSurface) => Promise<void>;
  saveUserRules: (webview: ChatSurface, text: string) => Promise<void>;
  loadAllowedFolders: (webview: ChatSurface) => Promise<void>;
  removeAllowedFolder: (webview: ChatSurface, folder: string) => Promise<void>;
  nodeFetch: typeof globalThis.fetch;
  requestHeaders: (webview?: ChatSurface) => Record<string, string>;
  providerHeaders: (webview: ChatSurface) => Promise<Record<string, string>>;
  configureQwen: () => Promise<boolean>;
  serverUrl: () => string;
  getDashboardWebview: () => ChatSurface | undefined;
  getChatPanelWebview: () => ChatSurface | undefined;
  broadcastToWebviews: (message: Record<string, unknown>) => void;
  setSurfaceSession: (webview: ChatSurface, sessionId: string) => void;
  surfaceState: (webview: ChatSurface) => SurfaceState;
  stopWatchStream: (webview?: ChatSurface) => void;
  setWatchResumeCursor: (webview: ChatSurface, snapshot?: SessionStatePayload["live_stream"] | null) => void;
  startWatchStream: (webview: ChatSurface) => void;
  emptyLoadSessionMessage: (sessionId: string, sessions: SessionSummary[], preserveProgress?: boolean) => Record<string, unknown>;
  getLastKnownSessions: () => SessionSummary[];
  setLastKnownHistoryLength: (webview: ChatSurface, value: number) => void;
  openTarsPanel: (options?: OpenTarsPanelOptions) => Promise<void>;
  revealPanelForSession: (sessionId: string) => ChatSurface | undefined;
  syncChatPanel: (source: ChatSurface) => Promise<void>;
  syncDashboardSessionFromChatWebview: (sourceWebview: ChatSurface, sessionId?: string) => Promise<void>;
  newSession: (webview: ChatSurface, repositoryPath?: string, model?: string, effort?: string) => Promise<Record<string, unknown> | undefined>;
  selectSession: (webview: ChatSurface, sessionId: string, restoredFromDom?: boolean) => Promise<Record<string, unknown> | undefined>;
  adoptSessionMessage: (target: ChatSurface, source: ChatSurface, loadMessage: Record<string, unknown>) => void;
  exportSession: (webview: ChatSurface, sessionId: string) => Promise<void>;
  fetchSessionDebugLogs: (webview: ChatSurface, sessionId: string, tailLines?: number) => Promise<void>;
  importSession: (webview: ChatSurface) => Promise<string | undefined>;
  deleteSession: (webview: ChatSurface, sessionId: string) => Promise<void>;
  clearDeletedSessionState: (sessionIds: string[]) => void;
  requestRenameSession: (webview: ChatSurface, sessionId: string, currentTitle?: string) => Promise<void>;
  renameSession: (webview: ChatSurface, sessionId: string, title: string) => Promise<void>;
  repositoryPathForSession: (sessionId: string | undefined) => string | undefined;
  repositoryPathForId: (repositoryId: string | undefined) => string | undefined;
  registerBackendRepository: (backendRepositoryId: string | undefined, repositoryPath: string | undefined) => void;
  addRepository: (webview: ChatSurface) => Promise<unknown>;
  setRepositoryHidden: (webview: ChatSurface, repositoryId: string, hidden: boolean) => Promise<void>;
  toggleRepositoryTerminalForSession: (sessionId: string) => void;
  tarsDiagLine: (line: string) => void;
}

export interface StartSessionRequest {
  repositoryId?: string;
  repositoryPath?: string;
  /** Ask for a model when omitted. */
  model?: string;
  /** The backend's default when omitted. */
  effort?: string;
  firstMessage?: { text: string; files?: import("./chatStreamController").FileAttachment[] };
}

export interface OpenedSession {
  sessionId: string;
  webview: ChatSurface;
}

export interface WebviewMessageController {
  /** Create a session and show it; false when nothing was created. */
  startSession(webview: ChatSurface, request: StartSessionRequest): Promise<boolean>;
  handleWebviewMessage(webview: ChatSurface, msg: unknown): Promise<void>;
}
