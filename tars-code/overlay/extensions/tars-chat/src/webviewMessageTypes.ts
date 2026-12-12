import * as vscode from "vscode";

import type {
  FileAttachment,
  QuestionAnswerSubmission,
} from "./chatStreamController";
import type { SessionSummary, SessionStatePayload } from "./sessionMessages";
import type { SurfaceState } from "./watchState";

export interface OpenTarsPanelOptions {
  pinnedSessionId?: string;
}

export interface CopyContext {
  text: string;
  filePath?: string;
  startLine?: number;
  endLine?: number;
  source: "editor" | "terminal";
  terminalName?: string;
  languageId?: string;
  timestamp: number;
}

export interface WebviewMessageControllerOptions {
  handleChat: (
    webview: vscode.Webview,
    text: string,
    files?: FileAttachment[],
    mode?: string,
    approval?: import("./chatRetryQueue").ApprovalDecision,
    questionAnswers?: QuestionAnswerSubmission[],
    queuedMessageId?: string,
    queueOriginId?: string,
    selectedNextActionSource?: string,
  ) => Promise<void>;
  cancelChat: (webview: vscode.Webview) => void;
  injectIntoTurn: (webview: vscode.Webview, text: string, files?: FileAttachment[], messageId?: string, sessionId?: string) => Promise<void>;
  initPanel: (webview: vscode.Webview, background?: boolean) => Promise<void>;
  startBackend: () => Promise<void>;
  checkHealth: (webview: vscode.Webview) => Promise<void>;
  loadSettings: (webview: vscode.Webview) => Promise<void>;
  saveSettings: (webview: vscode.Webview, settings: Record<string, string>) => Promise<void>;
  loadUserRules: (webview: vscode.Webview) => Promise<void>;
  saveUserRules: (webview: vscode.Webview, text: string) => Promise<void>;
  nodeFetch: typeof globalThis.fetch;
  requestHeaders: (webview?: vscode.Webview) => Record<string, string>;
  providerHeaders: (webview: vscode.Webview) => Promise<Record<string, string>>;
  configureQwen: () => Promise<boolean>;
  serverUrl: () => string;
  getDashboardWebview: () => vscode.Webview | undefined;
  getChatPanelWebview: () => vscode.Webview | undefined;
  broadcastToWebviews: (message: Record<string, unknown>) => void;
  setSurfaceSession: (webview: vscode.Webview, sessionId: string) => void;
  surfaceState: (webview: vscode.Webview) => SurfaceState;
  stopWatchStream: (webview?: vscode.Webview) => void;
  setWatchResumeCursor: (webview: vscode.Webview, snapshot?: SessionStatePayload["live_stream"] | null) => void;
  startWatchStream: (webview: vscode.Webview) => void;
  emptyLoadSessionMessage: (sessionId: string, sessions: SessionSummary[], preserveProgress?: boolean) => Record<string, unknown>;
  getLastKnownSessions: () => SessionSummary[];
  setLastKnownHistoryLength: (webview: vscode.Webview, value: number) => void;
  openTarsPanel: (options?: OpenTarsPanelOptions) => Promise<void>;
  revealPanelForSession: (sessionId: string) => vscode.Webview | undefined;
  syncChatPanel: (source: vscode.Webview) => Promise<void>;
  syncDashboardSessionFromChatWebview: (sourceWebview: vscode.Webview, sessionId?: string) => Promise<void>;
  newSession: (webview: vscode.Webview, repositoryPath?: string, model?: string) => Promise<Record<string, unknown> | undefined>;
  selectSession: (webview: vscode.Webview, sessionId: string, restoredFromDom?: boolean) => Promise<Record<string, unknown> | undefined>;
  adoptSessionMessage: (target: vscode.Webview, source: vscode.Webview, loadMessage: Record<string, unknown>) => void;
  exportSession: (webview: vscode.Webview, sessionId: string) => Promise<void>;
  fetchSessionDebugLogs: (webview: vscode.Webview, sessionId: string, tailLines?: number) => Promise<void>;
  importSession: (webview: vscode.Webview) => Promise<void>;
  deleteSession: (webview: vscode.Webview, sessionId: string) => Promise<void>;
  clearDeletedSessionState: (sessionIds: string[]) => void;
  requestRenameSession: (webview: vscode.Webview, sessionId: string, currentTitle?: string) => Promise<void>;
  renameSession: (webview: vscode.Webview, sessionId: string, title: string) => Promise<void>;
  repositoryPathForSession: (sessionId: string | undefined) => string | undefined;
  repositoryPathForId: (repositoryId: string | undefined) => string | undefined;
  registerBackendRepository: (backendRepositoryId: string | undefined, repositoryPath: string | undefined) => void;
  addRepository: (webview: vscode.Webview) => Promise<void>;
  setRepositoryHidden: (webview: vscode.Webview, repositoryId: string, hidden: boolean) => Promise<void>;
  toggleRepositoryTerminalForSession: (sessionId: string) => void;
  getLastCopyContext: () => CopyContext | undefined;
  tarsDiagLine: (line: string) => void;
}

export interface WebviewMessageController {
  handleWebviewMessage(webview: vscode.Webview, msg: unknown): Promise<void>;
}
