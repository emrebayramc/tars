import * as vscode from "vscode";
import { backendScopeId } from "./backendSessionScope";

interface QwenCredential {
  key: string;
  base: string;
}

const DEFAULT_QWEN_BASE = "https://token-plan.maas.qwencloudapi.com/compatible-mode/v1";

function validQwenBase(value: string): boolean {
  try {
    const url = new URL(value);
    const host = url.hostname.toLowerCase();
    return url.protocol === "https:" && (!url.port || url.port === "443")
      && !url.username && !url.password && !url.search && !url.hash
      && (host === "token-plan.maas.qwencloudapi.com"
        || host === "dashscope.aliyuncs.com"
        || host.endsWith(".dashscope.aliyuncs.com"));
  } catch {
    return false;
  }
}

export function createClientQwenCredentials(
  storage: () => vscode.SecretStorage | undefined, serverUrl: () => string,
) {
  const storageKey = (url: string) => `tars.qwenCredentials.${backendScopeId(url)}`;
  async function read(scopeKey = storageKey(serverUrl())): Promise<QwenCredential> {
    const stored = await storage()?.get(scopeKey);
    if (!stored) return { key: "", base: "" };
    let parsed: QwenCredential;
    try {
      parsed = JSON.parse(stored) as QwenCredential;
    } catch {
      throw new Error("Saved QwenCloud credentials are unreadable");
    }
    if (!parsed || typeof parsed !== "object") {
      throw new Error("Saved QwenCloud credentials are unreadable");
    }
    return {
      key: typeof parsed.key === "string" ? parsed.key : "",
      base: typeof parsed.base === "string" ? parsed.base : "",
    };
  }

  async function configured(): Promise<boolean> {
    const value = await read();
    return !!(value.key && value.base);
  }

  async function base(): Promise<string> {
    return (await read()).base;
  }

  async function update(nextBase: string, key: string, clear: boolean): Promise<void> {
    const secrets = storage();
    if (!secrets) throw new Error("TARS credential storage is unavailable");
    const scopeKey = storageKey(serverUrl());
    if (clear) {
      await secrets.delete(scopeKey);
      return;
    }
    const current = key.trim() ? { key: "", base: "" } : await read(scopeKey);
    const next = { base: nextBase.trim(), key: key.trim() || current.key };
    if (!!next.base !== !!next.key) {
      throw new Error("QwenCloud API key and base URL must both be configured");
    }
    if (next.base || next.key) await secrets.store(scopeKey, JSON.stringify(next));
    else await secrets.delete(scopeKey);
  }

  async function configure(): Promise<boolean> {
    const backend = serverUrl();
    const scope = backendScopeId(backend);
    if (!secureBackend(backend)) {
      void vscode.window.showErrorMessage("Use HTTPS to send QwenCloud credentials to a remote TARS backend.");
      return false;
    }
    let saved: QwenCredential;
    try {
      saved = await read();
    } catch {
      saved = { key: "", base: "" };
    }
    if (scope !== backendScopeId(serverUrl())) return false;
    const base = await vscode.window.showInputBox({
      title: "QwenCloud base URL",
      value: saved.base || DEFAULT_QWEN_BASE,
      ignoreFocusOut: true,
      validateInput: value => validQwenBase(value.trim())
        ? undefined : "Use an HTTPS QwenCloud or DashScope endpoint.",
    });
    if (base === undefined || scope !== backendScopeId(serverUrl())) return false;
    const key = await vscode.window.showInputBox({
      title: "QwenCloud API key",
      prompt: "Stored in this IDE for the selected TARS account.",
      password: true,
      ignoreFocusOut: true,
      validateInput: value => value.trim() ? undefined : "Enter your QwenCloud API key.",
    });
    if (key === undefined || scope !== backendScopeId(serverUrl())) return false;
    try {
      await update(base, key, false);
      return scope === backendScopeId(serverUrl());
    } catch {
      void vscode.window.showErrorMessage("Could not save QwenCloud credentials in the IDE.");
      return false;
    }
  }

  async function headers(serverUrl: string, scope = backendScopeId(serverUrl)): Promise<Record<string, string>> {
    const { key, base } = await read(`tars.qwenCredentials.${scope}`);
    if (!key && !base) return {};
    if (!key || !base) throw new Error("QwenCloud API key and base URL must both be configured");
    if (!secureBackend(serverUrl)) {
      throw new Error("A secure TARS backend connection is required to send a Qwen API key");
    }
    return { "X-TARS-Qwen-API-Key": key, "X-TARS-Qwen-API-Base": base };
  }

  return { configured, base, update, configure, headers };
}

function secureBackend(value: string): boolean {
  try {
    const url = new URL(value);
    return url.protocol === "https:" || (url.protocol === "http:" &&
      ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname));
  } catch {
    return false;
  }
}
