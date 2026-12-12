import type * as vscode from 'vscode';

import type { SessionStatePayload } from './sessionMessages';

export interface RefreshPersistedTranscriptOptions {
  webview: vscode.Webview;
  sessionId: string;
  serverUrl: string;
  signal: AbortSignal;
  isCurrent: () => boolean;
  applySnapshot: (payload: SessionStatePayload) => void;
  requestHeaders: (webview?: vscode.Webview) => Record<string, string>;
  nodeFetch: typeof globalThis.fetch;
  formatError: (error: unknown) => string;
  tarsDiagLine: (line: string) => void;
}

export async function refreshPersistedTranscript(options: RefreshPersistedTranscriptOptions): Promise<boolean> {
  try {
    const url = new URL(`${options.serverUrl}/api/state`);
    url.searchParams.set('session_id', options.sessionId);
    const response = await options.nodeFetch(url.toString(), {
      headers: options.requestHeaders(options.webview),
      signal: AbortSignal.any([options.signal, AbortSignal.timeout(15_000)]),
    });
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}`);
    }
    const payload = await response.json() as SessionStatePayload;
    if (payload.session_id !== options.sessionId) {
      throw new Error('Session identity changed during transcript refresh');
    }
    if (!options.isCurrent()) return false;
    options.applySnapshot(payload);
    return true;
  } catch (error) {
    options.tarsDiagLine(
      `persisted transcript refresh ${options.sessionId}: ${options.formatError(error)}`,
    );
    return false;
  }
}
