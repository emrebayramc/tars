import { host } from "./host";
import {
  DEFAULT_LOCAL_URL,
  configuredServerUrl,
  isLocalUrl,
  isOtherServer,
  isPlaceholderUrl,
  normalizeUrl,
  resolveApiKey,
  serverUrl,
  saveConnection,
  validateHttpUrl,
} from "./backendConfig";

let skippedSetupThisSession = false;

export function needsConnectionSetup(): boolean {
  const activeUrl = serverUrl();
  if (isPlaceholderUrl(activeUrl)) {
    return true;
  }
  if (isLocalUrl(activeUrl)) {
    return false;
  }
  return !resolveApiKey();
}

export async function saveServer(url: string, key?: string): Promise<void> {
  const forgetsKey = !key && !!resolveApiKey() && isOtherServer(url);
  await saveConnection({ url, key: key || (forgetsKey ? "" : undefined) });
  if (forgetsKey) void host().ui.info("TARS removed the saved access key. It belonged to the server you used before.");
}

let openQuestion: Promise<boolean> | undefined;

/** Several pages can need the connection at once. The user is asked once. */
export function promptForConnectionSetup(force = false): Promise<boolean> {
  openQuestion ??= askForConnection(force).finally(() => { openQuestion = undefined; });
  return openQuestion;
}

async function askForConnection(force: boolean): Promise<boolean> {
  if (!force && !needsConnectionSetup()) {
    return true;
  }
  if (!force && skippedSetupThisSession) {
    return false;
  }

  const pick = await host().ui.modal(
    "warn",
    "TARS needs a backend URL and access key before it can run agent sessions.",
    undefined,
    "Set Backend URL",
    "Use Local Backend",
  );

  if (pick === "Use Local Backend") {
    await saveServer(DEFAULT_LOCAL_URL);
    skippedSetupThisSession = false;
    return true;
  }

  if (pick !== "Set Backend URL") {
    skippedSetupThisSession = true;
    return false;
  }

  const configuredUrl = configuredServerUrl();
  const existingUrl = isPlaceholderUrl(configuredUrl) ? "" : configuredUrl;
  const backendUrl = await host().ui.input({
    title: "TARS Backend URL",
    prompt: "Enter the TARS backend URL.",
    value: existingUrl,
    validateInput: validateHttpUrl,
  });
  if (!backendUrl) {
    skippedSetupThisSession = true;
    return false;
  }

  const normalizedUrl = normalizeUrl(backendUrl);
  if (isPlaceholderUrl(normalizedUrl)) {
    await host().ui.error("Configure a real TARS backend URL before saving setup.");
    skippedSetupThisSession = true;
    return false;
  }

  const keepsKey = !!resolveApiKey() && !isOtherServer(normalizedUrl);
  const accessKey = await host().ui.input({
    title: "TARS Access Key",
    prompt: "Enter the access key for this backend.",
    password: true,
    placeHolder: keepsKey ? "Leave blank to keep the saved key" : isLocalUrl(normalizedUrl) ? "Leave blank if it has none" : undefined,
  });
  if (accessKey === undefined) {
    skippedSetupThisSession = true;
    return false;
  }
  if (!accessKey.trim() && !keepsKey && !isLocalUrl(normalizedUrl)) {
    void host().ui.error("TARS did not save this address. A server on another computer needs its access key.");
    skippedSetupThisSession = true;
    return false;
  }

  await saveServer(normalizedUrl, accessKey.trim());
  skippedSetupThisSession = false;
  return true;
}
