import { host, type Disposable, type HostContext, type SecretStore } from "./host";

export const DEFAULT_LOCAL_URL = "http://127.0.0.1:8787";

const PLACEHOLDER_HOST = "example.com";
const API_KEY_SECRET = "tars.apiKey";

export type BackendMode = "local" | "remote";

let apiKey = "";
let apiKeyStorage: SecretStore | undefined;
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

/** The backend API key, loaded from SecretStorage by initializeApiKey(). */
export function resolveApiKey(): string {
  return apiKey;
}

async function migrateApiKeySetting(): Promise<void> {
  // tars.apiKey is still accepted as input (tarside.sh writes it); move it
  // into SecretStorage so the key does not stay in settings.json.
  const { settings } = host();
  const legacy = (settings.getUser<string>("apiKey") || "").trim();
  if (!legacy) return;
  await storeApiKey(legacy);
  await settings.setUser("apiKey", undefined);
}

export async function initializeApiKey(context: HostContext): Promise<void> {
  apiKeyStorage = context.secrets;
  await migrateApiKeySetting();
  apiKey = (await context.secrets.get(API_KEY_SECRET)) || "";
  context.subscriptions.push(context.secrets.onDidChange(async event => {
    if (event.key !== API_KEY_SECRET) return;
    const next = (await context.secrets.get(API_KEY_SECRET)) || "";
    if (next === apiKey) return;
    apiKey = next;
    fireApiKeyChanged();
  }));
  context.subscriptions.push(host().settings.onDidChange(affects => {
    if (!affects("apiKey")) return;
    migrateApiKeySetting().catch(error => {
      void host().ui.error(`TARS: could not move tars.apiKey into secure storage: ${String(error)}`);
    });
  }));
}

export async function storeApiKey(value: string): Promise<void> {
  if (!apiKeyStorage) throw new Error("TARS credential storage is unavailable");
  const next = value.trim();
  if (next) await apiKeyStorage.store(API_KEY_SECRET, next);
  else await apiKeyStorage.delete(API_KEY_SECRET);
  if (next !== apiKey) {
    apiKey = next;
    fireApiKeyChanged();
  }
}
