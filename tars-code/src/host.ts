/**
 * What TARS needs from the desktop app it runs in. `app/` provides it; the rest
 * of `src/` uses this interface and does not import "electron".
 */

export interface Disposable {
  dispose(): void;
}

export function disposeAll(...items: Disposable[]): Disposable {
  return { dispose: () => { for (const item of items) item.dispose(); } };
}

export interface KeyValueStore {
  keys(): readonly string[];
  get<T>(key: string): T | undefined;
  update(key: string, value: unknown): PromiseLike<void>;
}

export interface SecretStore {
  get(key: string): PromiseLike<string | undefined>;
  store(key: string, value: string): PromiseLike<void>;
  delete(key: string): PromiseLike<void>;
  onDidChange(listener: (event: { key: string }) => void): Disposable;
}

/** Per-install state the app hands to TARS once at startup. */
export interface HostContext {
  /** Where the app is installed, or the `tars-code` folder of a clone. */
  appPath: string;
  storagePath: string;
  globalState: KeyValueStore;
  workspaceState: KeyValueStore;
  secrets: SecretStore;
  subscriptions: Disposable[];
}

/** One web page showing TARS UI. Its object identity keys per-page state. */
export interface ChatSurface {
  postMessage(message: unknown): PromiseLike<boolean>;
}

export interface PageResources {
  cspSource: string;
  mediaUri(name: string): string;
}

export interface ChatPanel {
  readonly webview: ChatSurface;
  title: string;
  setHtml(build: (page: PageResources) => string): void;
  reveal(): void;
  onDidReceiveMessage(listener: (message: unknown) => void): Disposable;
  onDidActivate(listener: () => void): Disposable;
  onDidDispose(listener: () => void): Disposable;
}

export interface ChatPanelOptions {
  viewType: string;
  title: string;
  /** Open next to the active panel instead of in its place. */
  beside?: boolean;
  preserveFocus?: boolean;
  retainWhenHidden: boolean;
  /** Allow the page to load files from the `media` directory. */
  loadsMedia: boolean;
}

export interface PickItem {
  label: string;
  description?: string;
}

export interface HostUi {
  info(message: string, ...actions: string[]): PromiseLike<string | undefined>;
  warn(message: string, ...actions: string[]): PromiseLike<string | undefined>;
  error(message: string, ...actions: string[]): PromiseLike<string | undefined>;
  /** Blocks until answered; undefined means the user cancelled. */
  modal(
    level: "info" | "warn", message: string, detail: string | undefined, ...actions: string[]
  ): PromiseLike<string | undefined>;
  /** Stays open when the app loses focus; undefined means the user cancelled. */
  input(options: {
    title: string;
    prompt?: string;
    value?: string;
    placeHolder?: string;
    password?: boolean;
    validateInput?: (value: string) => string | undefined;
  }): PromiseLike<string | undefined>;
  pick<T extends PickItem>(
    items: readonly T[],
    options: { title: string; placeHolder?: string; matchOnDescription?: boolean; ignoreFocusOut?: boolean },
    signal?: AbortSignal,
  ): PromiseLike<T | undefined>;
  selectFolder(openLabel: string): PromiseLike<string | undefined>;
  selectFile(options: { openLabel: string; filters: Record<string, string[]> }): PromiseLike<string | undefined>;
  saveFile(options: {
    defaultPath: string; filters: Record<string, string[]>; saveLabel?: string;
  }): PromiseLike<string | undefined>;
  createPanel(options: ChatPanelOptions): ChatPanel;
  createLog(name: string): HostLog;
}

export interface HostLog extends Disposable {
  appendLine(line: string): void;
  show(): void;
}

/** TARS settings, named without the `tars.` prefix. */
export interface HostSettings {
  get<T>(name: string): T | undefined;
  /** The value from user settings only. */
  getUser<T>(name: string): T | undefined;
  setUser(name: string, value: unknown): PromiseLike<void>;
  onDidChange(listener: (affects: (name: string) => boolean) => void): Disposable;
}

export interface HostWorkspace {
  folders(): { name: string; path: string }[];
  onDidChangeFolders(listener: () => void): Disposable;
}

/** Paths are absolute. Lines and columns are one-based. */
export interface HostFiles {
  showText(filePath: string, options: { preview: boolean; lines?: { start: number; end: number } }): Promise<void>;
  showUntitled(content: string, language: string): Promise<void>;
  /** Open any file with the viewer that suits it. */
  open(filePath: string, position?: { line: number; column: number }): PromiseLike<void>;
  revealFolder(folderPath: string): PromiseLike<void>;
  /** Creates missing parent folders. */
  write(filePath: string, content: Uint8Array): PromiseLike<void>;
  /** Replace saved files together, refusing changed or unsaved ones and rolling back on failure. */
  replaceContents(
    replacements: ReadonlyMap<string, string>, expectedOriginals?: ReadonlyMap<string, string>,
  ): Promise<void>;
}

export interface TerminalOutput {
  opened(write: (chunk: string) => void): void;
  /** May be called more than once. */
  closed(): void;
}

export interface HostTerminals {
  /** Show a read-only terminal whose text comes from `output`. */
  openOutput(name: string, output: TerminalOutput): void;
  toggleRepository(repository: { id: string; path: string; name: string }): void;
}

export interface McpTool {
  /** Starts with the server's name. */
  name: string;
  description?: string;
}

/** The MCP servers of each repository. They start when a repository first uses them. */
export interface HostMcp {
  /** `unavailable` says why each other server cannot be used. */
  listTools(root: string): Promise<{ tools: McpTool[]; unavailable: Record<string, string> }>;
  callTool(root: string, name: string, args: Record<string, unknown>): Promise<unknown>;
}

export interface EditorHost {
  readonly ui: HostUi;
  readonly settings: HostSettings;
  readonly workspace: HostWorkspace;
  readonly files: HostFiles;
  readonly terminals: HostTerminals;
  readonly mcp: HostMcp;
  writeClipboard(text: string): PromiseLike<void>;
  openExternal(url: string): PromiseLike<boolean>;
}

let current: EditorHost | undefined;

export function setHost(host: EditorHost): void {
  current = host;
}

export function host(): EditorHost {
  if (!current) throw new Error("TARS host is not initialized");
  return current;
}
