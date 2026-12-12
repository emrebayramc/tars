import * as vscode from "vscode";
import {
  DEFAULT_LOCAL_URL,
  configuredServerUrl,
  isLocalUrl,
  isPlaceholderUrl,
  normalizeUrl,
  resolveApiKey,
  storeApiKey,
  validateHttpUrl,
} from "./backendConfig";

let skippedSetupThisSession = false;

export function needsConnectionSetup(): boolean {
  const activeUrl = configuredServerUrl();
  if (!activeUrl || isPlaceholderUrl(activeUrl)) {
    return true;
  }
  if (isLocalUrl(activeUrl)) {
    return false;
  }
  return !resolveApiKey();
}

export async function promptForConnectionSetup(force = false): Promise<boolean> {
  if (!force && !needsConnectionSetup()) {
    return true;
  }
  if (!force && skippedSetupThisSession) {
    return false;
  }

  const pick = await vscode.window.showWarningMessage(
    "TARS needs a backend URL and access key before it can run agent sessions.",
    { modal: true },
    "Set Backend URL",
    "Use Local Backend",
    "Later",
  );

  if (pick === "Use Local Backend") {
    const cfg = vscode.workspace.getConfiguration("tars");
    await cfg.update("serverUrl", DEFAULT_LOCAL_URL, vscode.ConfigurationTarget.Global);
    skippedSetupThisSession = false;
    return true;
  }

  if (pick !== "Set Backend URL") {
    skippedSetupThisSession = true;
    return false;
  }

  const configuredUrl = configuredServerUrl();
  const existingUrl = isPlaceholderUrl(configuredUrl) ? "" : configuredUrl;
  const backendUrl = await vscode.window.showInputBox({
    title: "TARS Backend URL",
    prompt: "Enter the TARS backend URL.",
    value: existingUrl,
    ignoreFocusOut: true,
    validateInput: validateHttpUrl,
  });
  if (!backendUrl) {
    skippedSetupThisSession = true;
    return false;
  }

  const normalizedUrl = normalizeUrl(backendUrl);
  if (isPlaceholderUrl(normalizedUrl)) {
    await vscode.window.showErrorMessage("Configure a real TARS backend URL before saving setup.");
    skippedSetupThisSession = true;
    return false;
  }

  const accessKey = await vscode.window.showInputBox({
    title: "TARS Access Key",
    prompt: "Enter the access key for this backend.",
    password: true,
    ignoreFocusOut: true,
    placeHolder: resolveApiKey() ? "Leave blank to keep the saved key" : undefined,
  });
  if (accessKey === undefined || (!accessKey.trim() && !resolveApiKey())) {
    skippedSetupThisSession = true;
    return false;
  }

  const cfg = vscode.workspace.getConfiguration("tars");
  await cfg.update("serverUrl", normalizedUrl, vscode.ConfigurationTarget.Global);
  if (accessKey.trim()) await storeApiKey(accessKey);
  skippedSetupThisSession = false;
  return true;
}
