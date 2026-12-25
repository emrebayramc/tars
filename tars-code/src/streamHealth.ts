import type { ChatSurface } from "./host";

/** Poll `/api/health` during long SSE streams — O(1) on server; shows active agent turns in the webview. */
export function startHealthPollForStream(
  webview: ChatSurface,
  signal: AbortSignal,
  base: string,
  getHeaders: () => Record<string, string>,
): ReturnType<typeof setInterval> {
  const tick = async () => {
    if (signal.aborted) {
      return;
    }
    try {
      const res = await fetch(`${base}/api/health`, { headers: getHeaders(), signal });
      if (!res.ok) {
        return;
      }
      const j = (await res.json()) as { active_agent_turns?: number; load?: string };
      webview.postMessage({
        type: "serverLoad",
        activeAgentTurns: typeof j.active_agent_turns === "number" ? j.active_agent_turns : 0,
        load: j.load === "busy" ? "busy" : "idle",
      });
    } catch {
      // aborted or transient
    }
  };
  void tick();
  return setInterval(() => {
    void tick();
  }, 5000);
}
