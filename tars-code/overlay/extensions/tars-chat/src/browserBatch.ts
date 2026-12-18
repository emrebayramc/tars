export function browserBatchBlock(batch: ReadonlyArray<{ name: string; args?: Record<string, unknown> }>): string | undefined {
  const browsers = batch.filter(call => call.name.startsWith("browser_"));
  const selectsSourceOrTab = (call: { name: string; args?: Record<string, unknown> }) => (
    call.name === "browser_connect" || call.name === "browser_select_tab"
    || (call.name === "browser_navigate" && (call.args?.tab_id === "new"
      || Boolean(String(call.args?.cdp_endpoint || call.args?.cdpEndpoint || "").trim())))
  );
  if (browsers.length > 1 && browsers.some(selectsSourceOrTab)) {
    return "BLOCKED: confirm the browser connection or tab selection in a separate batch; no new tools in this batch were executed.";
  }
  return undefined;
}
