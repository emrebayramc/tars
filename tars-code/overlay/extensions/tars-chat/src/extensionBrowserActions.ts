const fields: Record<string, readonly string[]> = {
  browser_tabs: [], browser_select_tab: ["tab_id"], browser_snapshot: [],
  browser_scroll: ["delta_y", "deltaY"], browser_click: ["selector", "text", "snapshot"],
  browser_type: ["selector", "text", "value", "press_enter", "snapshot"],
  browser_navigate: ["url", "tab_id"],
};

export function assertExtensionBrowserTool(name: string): void {
  if (!Object.hasOwn(fields, name)) {
    throw new Error(`BLOCKED: ${name} is not supported by the shared-tab extension source.`);
  }
}

export function extensionBrowserArgs(
  name: string, args: Record<string, unknown>, origin: string,
  managedOrigins?: readonly string[], allowFills = false,
): Record<string, unknown> {
  assertExtensionBrowserTool(name);
  const allowed = fields[name];
  if (Object.keys(args).some(key => !allowed.includes(key) && !["timeout_class", "timeout_seconds"].includes(key))) {
    throw new Error(`BLOCKED: ${name} contains arguments not supported by the shared-tab extension source. No action was dispatched.`);
  }
  const result: Record<string, unknown> = {};
  const string = (key: string, limit: number, required = false) => {
    const value = args[key];
    if (value === undefined && !required) return;
    if (typeof value !== "string" || value.length > limit || (required && !value)) {
      throw new Error(`BLOCKED: Invalid ${key} for ${name}.`);
    }
    result[key] = value;
  };
  const boolean = (key: string) => {
    if (args[key] === undefined) return;
    if (typeof args[key] !== "boolean") throw new Error(`BLOCKED: Invalid ${key} for ${name}.`);
    result[key] = args[key];
  };
  if (name === "browser_select_tab") {
    if (managedOrigins) {
      if (typeof args.tab_id !== "string" || !/^managed-[1-9]\d*$/.test(args.tab_id)
        || args.tab_id.length > 64) throw new Error("BLOCKED: Select a managed tab_id returned by browser_tabs.");
      result.tab_id = args.tab_id;
    } else {
      if (args.tab_id !== "shared") throw new Error("BLOCKED: Only tab_id shared may be selected with the extension source.");
      result.tab_id = "shared";
    }
  }
  if (name === "browser_click" || name === "browser_type") {
    string("selector", 1000);
    string("text", 1000);
    if (Object.keys(result).length !== 1 || !String(result.selector || result.text || "").trim()) {
      throw new Error(`BLOCKED: ${name} requires exactly one selector or text.`);
    }
    boolean("snapshot");
    if (name === "browser_type") {
      if (managedOrigins && !allowFills) throw new Error("BLOCKED: Field filling was not enabled in managed Chrome consent.");
      if (typeof args.value !== "string") throw new Error("BLOCKED: browser_type requires a string value (which may be empty).");
      string("value", 4000);
      boolean("press_enter");
    }
  }
  if (name === "browser_scroll") {
    if (args.delta_y !== undefined && args.deltaY !== undefined) throw new Error("BLOCKED: Specify one scroll delta.");
    const delta = args.delta_y ?? args.deltaY ?? 600;
    if (typeof delta !== "number" || !Number.isInteger(delta) || Math.abs(delta) > 10_000) {
      throw new Error("BLOCKED: Invalid shared-tab scroll delta.");
    }
    result.delta_y = delta;
  }
  if (name === "browser_navigate") {
    if (args.tab_id !== undefined) {
      if (!managedOrigins || args.tab_id !== "new") {
        throw new Error("BLOCKED: Only managed Chrome navigation accepts tab_id new; omit tab_id to navigate the selected tab.");
      }
      result.tab_id = "new";
    }
    string("url", 4096, true);
    const url = new URL(result.url as string);
    const scoped = managedOrigins ? url.protocol === "https:" && managedOrigins.includes(url.origin)
      : ["http:", "https:"].includes(url.protocol) && url.origin === origin;
    if (!scoped || url.username || url.password) {
      throw new Error("BLOCKED: Navigation must stay within the Chrome pairing's permitted origins, without credentials or a CDP endpoint.");
    }
    result.url = url.href;
  }
  return result;
}

export function extensionActionNeedsConfirmation(name: string): boolean {
  return ["browser_click", "browser_type", "browser_navigate"].includes(name);
}
