import { describeError, isLocalUrl, serverUrl, validateHttpUrl } from "../backendConfig";
import type { FileAttachment } from "../chatStreamController";
import type { HostUi, KeyValueStore } from "../host";
import { pickSessionEffort } from "../sessionModelSelection";
import type { TarsApp } from "../tars";
import { createPullRequestCounts, type Repository } from "./pullRequests";
import type { Shell } from "./shell";

const HOME_KEY = "desktop.home";

interface SidebarUpdate {
  type?: string;
  online?: boolean;
  problem?: string;
  canStart?: boolean;
  needsSetup?: boolean;
  text?: string;
  /** The user has already seen the text. */
  shown?: boolean;
  repositories?: (Repository & { hidden?: boolean; unavailable?: boolean })[];
}

/** Connects the "What's next?" screen and the sidebar's own buttons to TARS. */
export function connectHome(shell: Shell, tars: TarsApp, ui: HostUi, state: KeyValueStore) {
  const { home, sidebar } = shell;
  const saved = state.get<{ repositoryId?: string; model?: string; effort?: string }>(HOME_KEY) ?? {};
  const pullRequests = createPullRequestCounts(sidebar, tars.log);
  let repositories: Repository[] = [];
  home.model = saved.model;
  home.effort = saved.effort;

  function save(): void {
    void state.update(HOME_KEY, { repositoryId: home.repository?.id, model: home.model, effort: home.effort });
    shell.changed();
  }

  function showBackend(): void {
    const url = serverUrl();
    home.backend.label = isLocalUrl(url) ? "Local" : validateHttpUrl(url) ? url : new URL(url).hostname;
    shell.changed();
  }

  // The sidebar is told about every backend, session, and repository change.
  sidebar.onPost(message => {
    const update = message as SidebarUpdate;
    if (update.type === "backendContext") showBackend();
    if (update.type === "backendStatus") {
      home.backend.online = update.online;
      home.backend.problem = update.problem;
      home.backend.canStart = update.canStart;
      home.backend.needsSetup = update.needsSetup;
      shell.changed();
    }
    if (update.type === "chatError" && update.text && !update.shown) void ui.error(update.text);
    if (!Array.isArray(update.repositories)) return;
    repositories = update.repositories.filter(entry => !entry.hidden && !entry.unavailable && entry.path);
    const chosen = home.repository?.id ?? saved.repositoryId;
    home.repository = repositories.find(entry => entry.id === chosen) ?? repositories[0];
    shell.changed();
    pullRequests.refresh(repositories);
  });
  showBackend();

  async function addRepository(): Promise<void> {
    const id = await tars.addRepository(sidebar);
    const added = repositories.find(entry => entry.id === id);
    if (!added) return;
    home.repository = added;
    save();
  }

  async function pickRepository(): Promise<void> {
    if (!repositories.length) return addRepository();
    const items: { label: string; description?: string; repository?: Repository }[] = [
      ...repositories.map(repository => ({ label: repository.name, description: repository.path, repository })),
      { label: "Add repository…" },
    ];
    const picked = await ui.pick(items, { title: "Repository", placeHolder: "Find a repository", matchOnDescription: true });
    if (!picked) return;
    if (!picked.repository) return addRepository();
    home.repository = picked.repository;
    save();
  }

  async function pickModel(): Promise<void> {
    const model = await tars.pickModel(sidebar, home.model);
    if (!model) return;
    home.model = model;
    save();
  }

  async function pickEffort(): Promise<void> {
    const effort = await pickSessionEffort(home.effort);
    if (!effort) return;
    home.effort = effort;
    save();
  }

  async function setUpConnection(): Promise<void> {
    if (!await tars.promptForConnectionSetup(true)) return;
    showBackend();
    await tars.getRuntimeController().initPanel(sidebar);
  }

  async function startSession(message: { text: string; files: FileAttachment[] }): Promise<boolean> {
    if (!home.repository) await pickRepository();
    if (home.repository && !home.model) await pickModel();
    const { repository, model, effort } = home;
    if (!repository || !model) return false;
    return tars.startSession(sidebar, {
      repositoryId: repository.id, repositoryPath: repository.path, model, effort, firstMessage: message,
    });
  }

  const actions: Record<string, () => void | Promise<void>> = {
    "pick-repository": pickRepository,
    "pick-model": pickModel,
    "pick-effort": pickEffort,
    "connection": setUpConnection,
    "start-backend": () => tars.handleWebviewMessage(sidebar, { type: "startBackend" }),
    "check-backend": () => tars.handleWebviewMessage(sidebar, { type: "checkHealth" }),
    "home": () => shell.show(undefined),
    "add-repository": addRepository,
  };

  async function run(action: string): Promise<void> {
    try {
      await actions[action]?.();
    } catch (error) {
      void ui.error(describeError(error));
    }
  }

  shell.events.on("action", run);
  shell.events.on("start-session", (message, reply: (started: boolean) => void) => {
    startSession(message).then(reply, async error => {
      reply(false);
      // The screen itself says when the server is gone.
      await tars.getRuntimeController().checkHealth(sidebar);
      if (home.backend.online !== false) void ui.error(describeError(error));
    });
  });
  sidebar.onDidReceiveMessage(message => {
    const { type, repositoryId } = message as { type?: string; repositoryId?: string };
    if (type?.startsWith("desktop.")) {
      shell.events.emit("action", type.slice("desktop.".length));
      return;
    }
    if (type === "addRepository") {
      void run("add-repository");
      return;
    }
    if (type === "newSessionMenu") {
      const repository = repositories.find(entry => entry.id === repositoryId);
      shell.show(undefined);
      // A new server lists its own folder before any repository is added.
      if (!repository) return void run("pick-repository");
      home.repository = repository;
      save();
      return;
    }
    tars.handleWebviewMessage(sidebar, message).catch(error => { void ui.error(describeError(error)); });
  });
  return {
    run,
    addRepository,
    useModel(model: string): void {
      home.model = model;
      save();
    },
  };
}
