import * as fs from "node:fs";
import * as path from "node:path";

import { DEFAULT_LOCAL_URL, describeError, isLocalUrl, serverUrl } from "../backendConfig";
import type { EditorHost } from "../host";
import { configureBackend, configuredModel, localBackend, type LocalBackend } from "../localBackend";
import { saveServer } from "../setup";
import type { TarsApp } from "../tars";
import type { Page } from "./page";
import type { Shell } from "./shell";
import { PAGES } from "./skin";

interface Request {
  type?: string;
  provider?: string;
  settings?: Record<string, string>;
}

/** The guided setup: a model provider, its key, a model, and a first project. It opens when the server has no model. */
export function connectFirstRun({ shell, tars, host, appPath, dataFolder, useModel, addRepository, connect }: {
  shell: Shell; tars: TarsApp; host: EditorHost; appPath: string; dataFolder: string; useModel(model: string): void;
  addRepository(): Promise<void>; connect(): Promise<void>;
}): () => void {
  let page: Page | undefined;
  let offered = false;
  const html = fs.readFileSync(path.join(PAGES, "first-run.html"), "utf8");

  function backend(): LocalBackend {
    const found = localBackend(appPath, dataFolder);
    if (!found) throw new Error("TARS found no server to set up. Create a .venv in your TARS clone, or choose the clone's folder in Settings, under This app.");
    return found;
  }

  async function start(): Promise<void> {
    if (!isLocalUrl(serverUrl())) await saveServer(DEFAULT_LOCAL_URL);
    await tars.getRuntimeController().startBackend();
    if (!shell.home.backend.online) throw new Error("TARS saved your settings but could not start its server. The Help menu has its logs.");
  }

  /** Each answer goes back to the page under the name of its request. */
  const requests: Record<string, (request: Request) => Promise<object | undefined>> = {
    "setup.models": async ({ provider, settings = {} }) => configureBackend(backend(), settings, provider),
    "setup.save": async ({ settings = {} }) => {
      const reply = await configureBackend(backend(), settings);
      if (!reply.ok) return reply;
      await start();
      useModel(settings.TARS_AGENTIC_MODEL);
      return reply;
    },
    "setup.existing": async () => {
      const folder = await host.ui.selectFolder("Use This Folder");
      if (!folder) return undefined;
      const model = configuredModel(folder);
      if (!model) throw new Error("That folder has no .env file with a TARS model. Choose the folder you started TARS from.");
      await host.settings.setUser("rootPath", folder);
      await start();
      useModel(model);
      return { ok: true };
    },
    "setup.server": async () => {
      await connect();
      if (page && shell.home.backend.online) shell.closePage(page);
      return undefined;
    },
    "setup.project": async () => {
      await addRepository();
      return { ok: true, project: shell.home.repository?.name };
    },
    "setup.finish": async () => {
      if (page) shell.closePage(page);
      return undefined;
    },
  };

  function open(): void {
    if (page) {
      shell.show(page);
      return;
    }
    if (shell.home.backend.online && !tars.runsBackend()) {
      void host.ui.info("TARS is using a server that this app did not start. Change its settings where you started it.");
      return;
    }
    const opened = page = shell.addPage("other", "Set up TARS");
    opened.setHtml(() => html);
    opened.onDidDispose(() => { page = undefined; });
    opened.onDidReceiveMessage(message => {
      const request = message as Request;
      const type = request.type ?? "";
      requests[type]?.(request).catch(error => ({ ok: false, error: describeError(error) }))
        .then(reply => opened.postMessage({ type, ...reply ?? { cancelled: true } }));
    });
    shell.show(opened);
  }

  shell.sidebar.onPost(message => {
    const { type, needsSetup } = message as { type?: string; needsSetup?: boolean };
    if (type !== "backendStatus" || !needsSetup || offered) return;
    offered = true;
    open();
  });
  return open;
}
