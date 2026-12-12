import * as crypto from "crypto";
import * as fs from "fs";
import * as path from "path";

import { chromeDebugEndpoint } from "./browserConnection";
import { ChromeTabConnection } from "./chromeTabConnection";
import { browserState, loadChromium, recordBrowserSource, workspaceContext, type BrowserState } from "./browserSession";
import { executionTimeoutMsForCall } from "./remoteToolExecutionWatchdog";
import { downloadBrowserResource, recordBrowserObservedResource } from "./browserDownloads";

type AnyPage = any;
type AnyBrowserContext = any;
type ConfirmWorkspaceSwitch = () => Promise<boolean>;

function pushBounded(lines: string[], line: string): void {
  lines.push(`${new Date().toISOString()} ${line}`);
  if (lines.length > 500) {
    lines.splice(0, lines.length - 500);
  }
}

function screenshotsDir(workspaceDir: string): string {
  const dir = path.join(workspaceDir, ".tars", "browser-screenshots");
  fs.mkdirSync(dir, { recursive: true });
  return dir;
}

function attachPage(state: BrowserState, page: AnyPage): void {
  if (!page || state.attachedPages.has(page)) {
    return;
  }
  state.attachedPages.add(page);
  if (!state.chrome && !state.tabIds.has(page)) state.tabIds.set(page, crypto.randomUUID());
  recordBrowserObservedResource(page, page.url());
  page.on("console", (msg: any) => {
    if (state.activePage !== page) return;
    pushBounded(state.consoleLines, `[${msg.type()}] ${msg.text()}`);
  });
  page.on("pageerror", (err: Error) => {
    if (state.activePage !== page) return;
    pushBounded(state.consoleLines, `[pageerror] ${err.message}`);
  });
  page.on("requestfailed", (request: any) => {
    if (state.activePage !== page) return;
    pushBounded(state.networkLines, `FAILED ${request.method()} ${request.url()} ${request.failure()?.errorText || ""}`.trim());
  });
  page.on("response", (response: any) => {
    if (state.activePage !== page) return;
    const request = response.request();
    recordBrowserObservedResource(page, response.url());
    pushBounded(state.networkLines, `${response.status()} ${request.method()} ${response.url()}`);
  });
}

async function connectCdp(state: BrowserState, chromium: any, endpoint: string): Promise<void> {
  if (state.activeCdpEndpoint === endpoint && state.browserContext) {
    recordBrowserSource(state, "chrome");
    state.workspaceSelected = false;
    state.requiresReconnect = false;
    return;
  }
  if (state.browserInit) {
    await state.browserInit;
  }
  const browser = await chromium.connectOverCDP(endpoint, { noDefaults: true }).catch((error: unknown) => {
    throw new Error(
      `Could not attach to Chrome's debugging endpoint before tabs could be listed. ` +
      `${error instanceof Error ? error.message : String(error)}`,
      { cause: error },
    );
  });
  const contexts = browser.contexts();
  const context = contexts[0];
  if (!context) {
    await browser.close().catch(() => undefined);
    throw new Error("The Chrome connection has no open profile context.");
  }
  const previousChrome = state.chrome;
  const previousCdp = state.cdpBrowser;
  state.chrome = undefined;
  state.selectedChromeTab = undefined;
  state.cdpBrowser = browser;
  state.browserContext = context;
  state.activeCdpEndpoint = endpoint;
  state.activePage = undefined;
  state.browserInit = undefined;
  state.workspaceSelected = false;
  state.consoleLines = [];
  state.networkLines = [];
  recordBrowserSource(state, "chrome");
  state.requiresReconnect = false;
  browser.on("disconnected", () => {
    if (state.cdpBrowser === browser) {
      invalidateBrowserState(state, true);
    }
  });
  for (const browserContext of contexts) {
    browserContext.on("page", (page: AnyPage) => attachPage(state, page));
    for (const page of browserContext.pages()) {
      attachPage(state, page);
    }
  }
  previousChrome?.close();
  if (previousCdp) {
    await previousCdp.close().catch(() => undefined);
  }
  if (state.cdpBrowser !== browser || !browser.isConnected()) {
    invalidateBrowserState(state, true);
    throw new Error("Chrome disconnected before tabs could be listed. Reconnect before continuing.");
  }
}

function isClosedBrowserContextError(error: unknown): boolean {
  const message = error instanceof Error ? error.message : String(error);
  return /target page, context or browser has been closed|browser context has been closed|browser has been closed/i.test(message);
}

function invalidateBrowserState(state: BrowserState, requiresReconnect = false): void {
  const chrome = state.chrome;
  state.chrome = undefined;
  state.selectedChromeTab = undefined;
  chrome?.close();
  state.browserContext = undefined;
  state.cdpBrowser = undefined;
  state.activeCdpEndpoint = undefined;
  state.activePage = undefined;
  state.browserInit = undefined;
  state.consoleLines = [];
  state.networkLines = [];
  state.requiresReconnect = requiresReconnect;
}

async function ensurePage(state: BrowserState, workspaceDir: string): Promise<AnyPage> {
  if (state.requiresReconnect) {
    throw new Error("Chrome is selected but not attached. Reconnect to Chrome before using a tab.");
  }
  if (state.activePage && !state.activePage.isClosed()) {
    return state.activePage;
  }
  if (state.chrome) {
    throw new Error("Chrome is connected. List tabs and select the intended tab before interacting.");
  }
  if (!state.workspaceSelected && !state.activeCdpEndpoint) {
    throw new Error("No browser source selected. Connect to chrome for signed-in work or explicitly choose workspace for an isolated browser.");
  }
  if (state.browserContext) {
    if (state.activeCdpEndpoint) {
      throw new Error("The selected Chrome tab is unavailable. Call browser_tabs and browser_select_tab before continuing.");
    }
    state.activePage = await state.browserContext.newPage();
    attachPage(state, state.activePage);
    return state.activePage;
  }
  if (!state.browserInit) {
    state.browserInit = (async () => {
      const context = await workspaceContext(workspaceDir);
      const page = await context.newPage();
      context.on("close", () => {
        if (state.browserContext === context && !state.cdpBrowser && !state.chrome) {
          invalidateBrowserState(state, false);
        }
      });
      state.browserContext = context;
      state.activePage = page;
      attachPage(state, page);
      return page;
    })();
  }
  try {
    return await state.browserInit;
  } catch (err) {
    state.browserInit = undefined;
    throw err;
  }
}

function connectedPages(state: BrowserState): AnyPage[] {
  const contexts = state.cdpBrowser ? state.cdpBrowser.contexts() : [state.browserContext];
  return contexts.flatMap((context: AnyBrowserContext) => context.pages())
    .filter((page: AnyPage) => !page.isClosed());
}

async function listTabs(state: BrowserState, timeout = 30_000): Promise<string> {
  if (state.requiresReconnect) {
    return "Chrome is selected but not attached. Reconnect to Chrome before listing tabs.";
  }
  if (state.chrome) {
    return JSON.stringify({ source: "chrome", tabs: await state.chrome.tabs(timeout, state.selectedChromeTab) });
  }
  if (!state.browserContext) {
    return "No browser source selected. Use browser_connect to choose Chrome or an isolated workspace browser.";
  }
  const tabs = await Promise.all(connectedPages(state).map(async (page: AnyPage) => {
    attachPage(state, page);
    const title = await page.title().catch(() => "");
    return { tab_id: state.tabIds.get(page), title, url: page.url(), selected: page === state.activePage };
  }));
  return JSON.stringify({ source: state.activeCdpEndpoint ? "chrome" : "workspace", tabs });
}

async function connectBrowser(
  state: BrowserState, args: Record<string, any>, workspaceDir: string,
  confirmWorkspaceSwitch?: ConfirmWorkspaceSwitch,
): Promise<string> {
  const source = String(args.source || "");
  if (source === "workspace") {
    if ((state.requiresReconnect || state.chrome || state.cdpBrowser) && !(await confirmWorkspaceSwitch?.())) {
      return "BLOCKED: Switching from Chrome to the workspace browser was not approved. Chrome remains selected; no workspace browser was opened.";
    }
    if (state.chrome || state.cdpBrowser) {
      const previousCdp = state.cdpBrowser;
      invalidateBrowserState(state);
      await previousCdp?.close().catch(() => undefined);
    }
    recordBrowserSource(state, "workspace");
    state.workspaceSelected = true;
    state.requiresReconnect = false;
    await ensurePage(state, workspaceDir);
    return listTabs(state);
  }
  let endpoint: string;
  if (source === "chrome") {
    endpoint = chromeDebugEndpoint(String(args.user_data_dir || "").trim() || undefined);
    const timeout = executionTimeoutMsForCall({ name: "browser_connect", args, call_id: "" });
    const deadline = Date.now() + timeout;
    let nextChrome: ChromeTabConnection | undefined;
    if (state.chrome?.endpoint !== endpoint) {
      nextChrome = await ChromeTabConnection.open(endpoint, timeout,
        disconnected => {
          if (state.chrome === disconnected) invalidateBrowserState(state, true);
        });
    }
    if (nextChrome) {
      const previousCdp = state.cdpBrowser;
      invalidateBrowserState(state, false);
      state.chrome = nextChrome;
      await previousCdp?.close().catch(() => undefined);
    }
    if (!state.chrome) {
      state.requiresReconnect = true;
      throw new Error("Chrome disconnected before tabs could be listed. Reconnect before continuing.");
    }
    recordBrowserSource(state, "chrome");
    state.workspaceSelected = false;
    state.requiresReconnect = false;
    try {
      return `${await listTabs(state, Math.max(1, deadline - Date.now()))}\nSelect the intended tab with browser_select_tab.`;
    } catch (error) {
      invalidateBrowserState(state, true);
      throw error;
    }
  } else if (source === "cdp") {
    endpoint = String(args.cdp_endpoint || "").trim();
    if (!endpoint) {
      throw new Error("browser_connect requires cdp_endpoint when source is cdp.");
    }
  } else {
    throw new Error("browser_connect source must be chrome, cdp, or workspace.");
  }
  await connectCdp(state, await loadChromium(), endpoint);
  return `${await listTabs(state)}\nSelect the intended tab with browser_select_tab before navigating or interacting.`;
}

async function selectTab(state: BrowserState, args: Record<string, any>): Promise<string> {
  if (state.requiresReconnect) {
    throw new Error("Chrome is not connected. Call browser_connect to reconnect.");
  }
  if (state.chrome) {
    const id = args.tab_id;
    if (typeof id !== "string") throw new Error("List Chrome tabs and select the exact returned tab handle.");
    if (state.selectedChromeTab === id && state.activePage && !state.activePage.isClosed()) {
      return `Chrome tab ${id} selected. URL: ${state.activePage.url()}`;
    }
    const chrome = state.chrome;
    const previous = state.cdpBrowser;
    const timeout = executionTimeoutMsForCall({ name: "browser_select_tab", args, call_id: "" });
    const { browser, page } = await chrome.select(await loadChromium(), id, timeout);
    if (state.chrome !== chrome || !browser.isConnected() || page.isClosed()) {
      await browser.close().catch(() => undefined);
      throw new Error("The requested Chrome tab became unavailable before selection.");
    }
    state.cdpBrowser = browser;
    state.browserContext = page.context();
    state.activePage = page;
    state.selectedChromeTab = id;
    state.consoleLines = [];
    state.networkLines = [];
    attachPage(state, page);
    const releaseSelection = () => {
      if (state.cdpBrowser !== browser) return;
      state.cdpBrowser = state.browserContext = state.activePage = undefined;
      state.selectedChromeTab = undefined;
      void browser.close().catch(() => undefined);
    };
    browser.on("disconnected", releaseSelection);
    page.on("close", releaseSelection);
    await previous?.close().catch(() => undefined);
    if (state.chrome !== chrome || state.cdpBrowser !== browser || !browser.isConnected() || page.isClosed()) {
      releaseSelection();
      throw new Error("The requested Chrome tab became unavailable before selection.");
    }
    return `Chrome tab ${id} selected. URL: ${page.url()}`;
  }
  if (!state.browserContext) {
    throw new Error("No browser is open. Call browser_connect first.");
  }
  const id = args.tab_id;
  const page = connectedPages(state).find((candidate: AnyPage) => {
    attachPage(state, candidate);
    return !candidate.isClosed() && state.tabIds.get(candidate) === id;
  });
  if (typeof id !== "string" || !page) {
    throw new Error(`Tab ${args.tab_id} is unavailable. Call browser_tabs to see the current tabs.`);
  }
  state.browserContext = page.context();
  if (state.activePage !== page) {
    state.consoleLines = [];
    state.networkLines = [];
  }
  state.activePage = page;
  return summarizePage(page);
}

async function summarizePage(page: AnyPage): Promise<string> {
  const [title, url, text, controls] = await Promise.all([
    page.title(),
    page.url(),
    page.locator("body").innerText({ timeout: 3000 }).catch(() => ""),
    page.locator("a,button,input,select,textarea,[role=button],[role=link]").evaluateAll((nodes: any[]) => (
      nodes.slice(0, 80).map((node, index) => {
        const element = node as any;
        const tag = element.tagName.toLowerCase();
        const label = (
          element.innerText ||
          element.getAttribute("aria-label") ||
          element.getAttribute("placeholder") ||
          element.getAttribute("name") ||
          ((tag === "button" || (tag === "input" && ["button", "submit", "reset"].includes(element.type)))
            ? element.getAttribute("value") : "") ||
          ""
        ).trim().replace(/\s+/g, " ");
        const id = element.getAttribute("id") || "";
        const name = element.getAttribute("name") || "";
        const type = element.getAttribute("type") || "";
        return `${index}: <${tag}${type ? ` type="${type}"` : ""}${id ? ` id="${id}"` : ""}${name ? ` name="${name}"` : ""}> ${label}`.trim();
      })
    )).catch(() => []),
  ]);
  const body = String(text || "").replace(/\n{3,}/g, "\n\n").slice(0, 12000);
  const controlText = Array.isArray(controls) && controls.length > 0
    ? `\n\nInteractive elements:\n${controls.join("\n")}`
    : "";
  return `URL: ${url}\nTitle: ${title}\n\nVisible text:\n${body}${controlText}`;
}

async function reportBrowserAction(
  page: AnyPage,
  action: string,
  previousUrl: string,
  options: { snapshot?: boolean; wait_for_url?: string },
): Promise<string> {
  const lines = [action];
  const expectedUrl = options.wait_for_url?.trim();
  const loadOptions = { waitUntil: "domcontentloaded", timeout: 10000 };
  if (expectedUrl) {
    try {
      await page.waitForURL(expectedUrl, loadOptions);
    } catch (error) {
      if (!(error instanceof Error) || error.name !== "TimeoutError") throw error;
      lines.push(`Expected URL not observed within 10 seconds: ${expectedUrl}`);
    }
  } else {
    await page.waitForLoadState(loadOptions.waitUntil, { timeout: loadOptions.timeout }).catch(() => undefined);
  }
  const url = page.url();
  const snapshot = options.snapshot === true || url !== previousUrl;
  const validationSelector = 'input:user-invalid, select:user-invalid, textarea:user-invalid, [aria-invalid="true"]';
  const messageSelector = '[role~="status"], [role~="alert"], [aria-live="polite"], [aria-live="assertive"], output';
  if (!snapshot) lines.push(`URL: ${url}`);
  try {
    const feedback: { messages: string[]; invalid: string[] } = await page
      .locator(`${validationSelector}, ${messageSelector}`)
      .evaluateAll((nodes: any[], invalidSelector: string) => {
        const messages = new Set<string>();
        const invalid = new Set<string>();
        const clip = (text: string, max: number) => text.replace(/\s+/g, " ").trim().slice(0, max);
        for (const node of nodes) {
          if (messages.size >= 4 && invalid.size >= 4) break;
          if (!node.getClientRects().length || node.ownerDocument.defaultView.getComputedStyle(node).visibility !== "visible") {
            continue;
          }
          if (node.matches(invalidSelector)) {
            if (invalid.size >= 4) continue;
            const label = clip(node.getAttribute("aria-label") || node.labels?.[0]?.textContent || node.getAttribute("name") || "", 80) || "Field";
            const errorId = node.getAttribute("aria-errormessage");
            const error = errorId && node.ownerDocument.getElementById(errorId)?.textContent;
            invalid.add(`${label}: ${clip(error || node.validationMessage || "", 160) || "Invalid value"}`);
          } else if (messages.size < 4) {
            const text = clip(node.innerText ?? node.textContent ?? "", 240);
            if (text) messages.add(text);
          }
        }
        return { messages: [...messages], invalid: [...invalid] };
      }, validationSelector);
    if (feedback.messages.length) lines.push("Current page messages:", ...feedback.messages);
    if (feedback.invalid.length) lines.push("Current form validation:", ...feedback.invalid);
  } catch (error) {
    if (isClosedBrowserContextError(error)) throw error;
    lines.push("Page feedback unavailable. Use browser_snapshot to inspect the page.");
  }
  if (snapshot) lines.push(await summarizePage(page));
  return lines.join("\n");
}

async function clickTarget(page: AnyPage, args: Record<string, any>): Promise<void> {
  const selector = String(args.selector || "").trim();
  const text = String(args.text || "").trim();
  if (selector) {
    await page.locator(selector).first().click({ timeout: 10000 });
    return;
  }
  if (text) {
    await page.getByText(text, { exact: false }).first().click({ timeout: 10000 });
    return;
  }
  throw new Error("browser_click requires selector or text");
}

async function typeTarget(page: AnyPage, args: Record<string, any>): Promise<void> {
  const selector = String(args.selector || "").trim();
  const text = String(args.text || "").trim();
  const value = String(args.value ?? "");
  if (!selector && !text) {
    throw new Error("browser_type requires selector or text");
  }
  const locator = selector
    ? page.locator(selector).first()
    : page.getByLabel(text, { exact: false }).first();
  await locator.fill(value, { timeout: 10000 });
  if (args.press_enter === true) {
    await locator.press("Enter");
  }
}

function tail(lines: string[], count: number): string {
  const n = Number.isFinite(count) && count > 0 ? Math.min(count, 200) : 80;
  return lines.slice(-n).join("\n") || "(no entries)";
}

async function executeBrowserToolOnce(
  state: BrowserState,
  name: string,
  args: Record<string, any>,
  workspaceDir: string,
  confirmWorkspaceSwitch?: ConfirmWorkspaceSwitch,
): Promise<string> {
  if (name === "browser_connect") {
    return connectBrowser(state, args, workspaceDir, confirmWorkspaceSwitch);
  }
  if (name === "browser_tabs") {
    return listTabs(state, executionTimeoutMsForCall({ name, args, call_id: "" }));
  }
  if (name === "browser_select_tab") {
    return selectTab(state, args);
  }
  const cdpEndpoint = name === "browser_navigate"
    ? String(args.cdp_endpoint || args.cdpEndpoint || "").trim()
    : "";
  if (name === "browser_navigate" && !String(args.url || "").trim()) {
    return "ERROR: browser_navigate requires url";
  }
  if (name === "browser_navigate" && cdpEndpoint && cdpEndpoint !== state.activeCdpEndpoint) {
    if (state.chrome) {
      throw new Error("Chrome is already selected. Use browser_select_tab, then navigate without an endpoint.");
    }
    await connectCdp(state, await loadChromium(), cdpEndpoint);
    const pages = connectedPages(state);
    if (pages.length !== 1) {
      return `BLOCKED: No tab was selected; no page was changed. ${await listTabs(state)}\nSelect a tab with browser_select_tab, then navigate.`;
    }
    state.activePage = pages[0];
    state.browserContext = pages[0].context();
  }
  const page = await ensurePage(state, workspaceDir);

  if (name === "browser_download") {
    return downloadBrowserResource(page, args, workspaceDir, clickTarget);
  }

  if (name === "browser_navigate") {
    await page.goto(String(args.url).trim(), { waitUntil: "domcontentloaded", timeout: 45000 });
    const attached = cdpEndpoint && state.activeCdpEndpoint === cdpEndpoint ? `\n\nAttached over CDP: ${state.activeCdpEndpoint}` : "";
    return `${await summarizePage(page)}${attached}`;
  }

  if (name === "browser_click") {
    const previousUrl = page.url();
    await clickTarget(page, args);
    return reportBrowserAction(page, "Clicked.", previousUrl, args);
  }

  if (name === "browser_type") {
    const previousUrl = page.url();
    await typeTarget(page, args);
    const action = args.press_enter === true ? "Filled the field and pressed Enter." : "Filled the field.";
    return reportBrowserAction(page, action, previousUrl, args);
  }

  if (name === "browser_scroll") {
    const deltaY = Number(args.delta_y ?? args.deltaY ?? 700);
    await page.mouse.wheel(0, Number.isFinite(deltaY) ? deltaY : 700);
    await page.waitForTimeout(500);
    return summarizePage(page);
  }

  if (name === "browser_snapshot") {
    return summarizePage(page);
  }

  if (name === "browser_screenshot") {
    const filePath = path.join(screenshotsDir(workspaceDir), `screenshot-${Date.now()}-${crypto.randomBytes(3).toString("hex")}.png`);
    await page.screenshot({ path: filePath, fullPage: args.full_page === true });
    return `${await summarizePage(page)}\n\nScreenshot: ${filePath}`;
  }


  if (name === "browser_console") {
    return tail(state.consoleLines, Number(args.lines || 120));
  }

  if (name === "browser_network") {
    return tail(state.networkLines, Number(args.lines || 120));
  }
  return `ERROR: Unknown browser tool: ${name}`;
}

export async function executeBrowserTool(
  name: string,
  args: Record<string, any>,
  workspaceDir: string,
  sessionId?: string,
  confirmWorkspaceSwitch?: ConfirmWorkspaceSwitch,
): Promise<string> {
  const state = browserState(workspaceDir, sessionId);
  const run = state.pending?.then(
    () => executeBrowserToolInSession(state, name, args, workspaceDir, confirmWorkspaceSwitch),
    () => executeBrowserToolInSession(state, name, args, workspaceDir, confirmWorkspaceSwitch),
  ) || executeBrowserToolInSession(state, name, args, workspaceDir, confirmWorkspaceSwitch);
  state.pending = run.then(() => undefined, () => undefined);
  return run;
}

async function executeBrowserToolInSession(
  state: BrowserState,
  name: string,
  args: Record<string, any>,
  workspaceDir: string,
  confirmWorkspaceSwitch?: ConfirmWorkspaceSwitch,
): Promise<string> {
  const attachedAtStart = Boolean(state.chrome || state.activeCdpEndpoint);
  const attemptedEndpoint = name === "browser_navigate" ? String(args.cdp_endpoint || args.cdpEndpoint || "").trim() : "";
  try {
    return await executeBrowserToolOnce(state, name, args, workspaceDir, confirmWorkspaceSwitch);
  } catch (error) {
    // Connection and tab-selection candidates must not tear down an active session.
    if (name === "browser_connect" || (name === "browser_select_tab" && state.chrome)
      || (attemptedEndpoint && attemptedEndpoint !== state.activeCdpEndpoint)) {
      throw error;
    }
    if (!isClosedBrowserContextError(error)) {
      throw error;
    }
    const wasAttached = attachedAtStart || Boolean(state.activeCdpEndpoint);
    if (state.chrome && !state.requiresReconnect) {
      const browser = state.cdpBrowser;
      state.cdpBrowser = state.browserContext = state.activePage = undefined;
      state.selectedChromeTab = undefined;
      await browser?.close().catch(() => undefined);
      throw new Error("The selected Chrome tab closed. List tabs and select one; the action was not retried.", { cause: error });
    }
    const previousCdp = state.cdpBrowser;
    invalidateBrowserState(state, wasAttached);
    await previousCdp?.close().catch(() => undefined);
    if (wasAttached) {
      throw new Error("Chrome disconnected. Reconnect and select a tab; the browser action was not retried.", { cause: error });
    }
    throw new Error("The workspace browser closed. The browser action was not retried; the next call can reopen it.", { cause: error });
  }
}
