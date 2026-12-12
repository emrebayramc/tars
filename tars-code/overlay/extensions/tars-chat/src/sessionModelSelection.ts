import * as vscode from "vscode";
import { backendScopeId } from "./backendSessionScope";

const QWEN_PREFIX = "qwencloud/";

interface SessionModelPick extends vscode.QuickPickItem {
  model?: string;
}

export interface SessionModelSource {
  serverUrl: () => string;
  requestHeaders: () => Record<string, string> | Promise<Record<string, string>>;
  authHeaders?: () => Record<string, string>;
  fetch: typeof globalThis.fetch;
  configureQwen?: () => Promise<boolean>;
}

/** Ask for a session model; switching retains local history but starts a new provider chain. */
export async function pickSessionModel(
  title: string, source: SessionModelSource, currentModel?: string,
): Promise<string | undefined> {
  async function availableModels(): Promise<string[] | undefined> {
    const base = source.serverUrl();
    const scope = backendScopeId(base);
    try {
      let headers: Record<string, string>;
      let credentialsUnavailable = false;
      try {
        headers = await source.requestHeaders();
      } catch (error) {
        if (!source.authHeaders) throw error;
        credentialsUnavailable = true;
        headers = source.authHeaders();
      }
      if (scope !== backendScopeId(source.serverUrl())) return undefined;
      const response = await source.fetch(`${base}/api/session-models`, {
        headers, redirect: "error",
      });
      if (scope !== backendScopeId(source.serverUrl())) return undefined;
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const payload = await response.json() as { models?: unknown };
      if (!Array.isArray(payload.models) || !payload.models.every(model => typeof model === "string")) {
        throw new Error("invalid model catalog");
      }
      return credentialsUnavailable
        ? payload.models.filter(model => !model.startsWith(QWEN_PREFIX))
        : payload.models;
    } catch (error) {
      vscode.window.showErrorMessage(`TARS could not load available session models: ${String(error)}`);
      return undefined;
    }
  }
  const enabled = await availableModels();
  if (!enabled) return undefined;
  const offerQwenSetup = source.configureQwen && !enabled.some(model => model.startsWith(QWEN_PREFIX));
  const choices: SessionModelPick[] = enabled
    .map(model => ({ label: model, model }))
    .sort((left, right) => Number(right.model === currentModel) - Number(left.model === currentModel));
  if (offerQwenSetup) {
    choices.push({ label: "QwenCloud", description: "Set up your QwenCloud credentials" });
  }
  if (!choices.length) {
    vscode.window.showErrorMessage("TARS has no available session models on this backend.");
    return undefined;
  }
  const picked = await vscode.window.showQuickPick(choices, {
    title,
    placeHolder: "Choose the model for this session.",
    ignoreFocusOut: true,
  });
  if (!picked || picked.model) return picked?.model;
  if (!await source.configureQwen?.()) return undefined;
  const refreshed = await availableModels();
  if (!refreshed) return undefined;
  if (!refreshed.some(model => model.startsWith(QWEN_PREFIX))) {
    vscode.window.showWarningMessage("QwenCloud is not available on this backend with the saved credentials.");
    return undefined;
  }
  return pickSessionModel(title, source, currentModel);
}
