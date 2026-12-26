import { describeError } from "./backendConfig";
import { host, type PickItem } from "./host";
import { backendScopeId } from "./backendSessionScope";

const QWEN_PREFIX = "qwencloud/";

interface SessionModelPick extends PickItem {
  model?: string;
}

export interface SessionModelSource {
  serverUrl: () => string;
  requestHeaders: () => Record<string, string> | Promise<Record<string, string>>;
  authHeaders?: () => Record<string, string>;
  fetch: typeof globalThis.fetch;
  configureQwen?: () => Promise<boolean>;
}

const EFFORTS = ["low", "medium", "high", "xhigh", "max"];

export function effortLabel(effort: string): string {
  return effort === "xhigh" ? "Extra high" : effort[0].toUpperCase() + effort.slice(1);
}

/** Ask how much the model should reason. */
export async function pickSessionEffort(current?: string): Promise<string | undefined> {
  const picked = await host().ui.pick(
    EFFORTS.map(effort => ({ label: effortLabel(effort), description: effort === current ? "Current" : undefined, effort })),
    { title: "Reasoning effort", placeHolder: "Higher is slower and uses more tokens." },
  );
  return picked?.effort;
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
      host().ui.error(`TARS could not load available session models: ${describeError(error)}`);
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
    host().ui.error("TARS has no available session models on this backend.");
    return undefined;
  }
  const picked = await host().ui.pick(choices, {
    title,
    placeHolder: "Choose the model for this session.",
    ignoreFocusOut: true,
  });
  if (!picked || picked.model) return picked?.model;
  if (!await source.configureQwen?.()) return undefined;
  const refreshed = await availableModels();
  if (!refreshed) return undefined;
  if (!refreshed.some(model => model.startsWith(QWEN_PREFIX))) {
    host().ui.warn("QwenCloud is not available on this backend with the saved credentials.");
    return undefined;
  }
  return pickSessionModel(title, source, currentModel);
}
