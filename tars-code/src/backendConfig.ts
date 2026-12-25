import { host, type Disposable, type HostContext, type SecretStore } from "./host";

export const DEFAULT_LOCAL_URL = "http://127.0.0.1:8787";

const PLACEHOLDER_HOST = "example.com";
const API_KEY_SECRET = "tars.apiKey";

export type BackendMode = "local" | "remote";

let apiKey = "";
let apiKeyStorage: SecretStore | undefined;
let savingApiKey = false;
const apiKeyListeners = new Set<() => void>();

export function onDidChangeApiKey(listener: () => void): Disposable {
  apiKeyListeners.add(listener);
  return { dispose: () => { apiKeyListeners.delete(listener); } };
}

function fireApiKeyChanged(): void {
  for (const listener of [...apiKeyListeners]) listener();
}

export function normalizeUrl(value: string): string {
  return value.trim().replace(/\/+$/, "");
}

export function isLocalUrl(value: string): boolean {
  const normalized = normalizeUrl(value).toLowerCase();
  return normalized.includes("127.0.0.1") || normalized.includes("localhost");
}

export function validateHttpUrl(value: string): string | undefined {
  try {
    const parsed = new URL(value);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
      return "Use an http:// or https:// URL.";
    }
    return undefined;
  } catch {
    return "Enter a valid backend URL.";
  }
}

export function isPlaceholderUrl(value: string): boolean {
  const normalized = normalizeUrl(value);
  if (!normalized) {
    return false;
  }
  try {
    const host = new URL(normalized).hostname.toLowerCase();
    return host === PLACEHOLDER_HOST || host.endsWith(`.${PLACEHOLDER_HOST}`);
  } catch {
    return false;
  }
}

/** An error in words for the user. */
export function describeError(error: unknown, unreachable = "TARS can’t reach its backend."): string {
  // This is how fetch reports every network problem.
  if (error instanceof TypeError && error.message === "fetch failed") return unreachable;
  return error instanceof Error ? error.message : String(error);
}

/** The backend URL from user settings; empty when the user has not set one. */
export function configuredServerUrl(): string {
  return normalizeUrl(host().settings.getUser<string>("serverUrl") || "");
}

export function serverUrl(): string {
  return configuredServerUrl() || DEFAULT_LOCAL_URL;
}

export function backendModeForUrl(value: string): BackendMode {
  return isLocalUrl(value) ? "local" : "remote";
}

/** Whether an address belongs to another server than the one in use, so the saved key is not for it. */
export function isOtherServer(url: string): boolean {
  const serverOf = (value: string) => validateHttpUrl(value) ? value : new URL(value).origin;
  return serverOf(url || DEFAULT_LOCAL_URL) !== serverOf(serverUrl());
}

/** The backend API key, loaded from SecretStorage by initializeApiKey(). */
export function resolveApiKey(): string {
  return apiKey;
}

async function migrateApiKeySetting(): Promise<void> {
  // A key written to settings.json by hand moves into encrypted storage.
  const { settings } = host();
  const legacy = (settings.getUser<string>("apiKey") || "").trim();
  if (!legacy) return;
  await saveConnection({ key: legacy });
  await settings.setUser("apiKey", undefined);
}

/** A key that this computer can no longer decrypt has to be entered again. */
async function readApiKey(secrets: SecretStore): Promise<string> {
  try {
    return (await secrets.get(API_KEY_SECRET)) || "";
  } catch (error) {
    void host().ui.error(`TARS could not read your saved access key. Enter it again in Settings. ${String(error)}`);
    return "";
  }
}

function moveApiKeySetting(): Promise<void> {
  return migrateApiKeySetting().catch(error => {
    void host().ui.error(`TARS could not move tars.apiKey into secure storage: ${String(error)}`);
  });
}

export async function initializeApiKey(context: HostContext): Promise<void> {
  apiKeyStorage = context.secrets;
  await moveApiKeySetting();
  apiKey = await readApiKey(context.secrets);
  context.subscriptions.push(context.secrets.onDidChange(async event => {
    if (event.key !== API_KEY_SECRET || savingApiKey) return;
    const next = await readApiKey(context.secrets);
    if (next === apiKey) return;
    apiKey = next;
    fireApiKeyChanged();
  }));
  context.subscriptions.push(host().settings.onDidChange(affects => {
    if (affects("apiKey")) void moveApiKeySetting();
  }));
}

async function writeApiKey(value: string): Promise<void> {
  if (!apiKeyStorage) throw new Error("TARS credential storage is unavailable");
  savingApiKey = true;
  try {
    if (value) await apiKeyStorage.store(API_KEY_SECRET, value);
    else await apiKeyStorage.delete(API_KEY_SECRET);
  } finally {
    savingApiKey = false;
  }
}

/** Changes the address, the key, or both. No request ever pairs one server's address with the other's key. */
export async function saveConnection({ url, key }: { url?: string; key?: string }): Promise<void> {
  const next = key?.trim() ?? apiKey;
  if (key !== undefined) await writeApiKey(next);
  const keyChanged = next !== apiKey;
  apiKey = next;
  // Its listeners run right away and see the new key too.
  if (url !== undefined) await host().settings.setUser("serverUrl", url);
  if (keyChanged) fireApiKeyChanged();
}
