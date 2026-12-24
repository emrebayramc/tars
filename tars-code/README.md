# TARS Code (desktop editor)

This folder contains the TARS desktop editor: [Code - OSS](https://github.com/microsoft/vscode)
at a pinned commit, a small set of patches, and a built-in `tars-chat`
extension that talks to a TARS backend.

Code - OSS is copyright Microsoft Corporation and MIT licensed; its license and
third-party notices are in `vscode/LICENSE.txt` and
`vscode/ThirdPartyNotices.txt` once the tree is generated. TARS is not Visual
Studio Code and is not affiliated with or endorsed by Microsoft.

`desktop/` is its replacement in progress: a standalone app without Code - OSS
that reuses the `tars-chat` code. See [The standalone app](#the-standalone-app).

## Layout

- `desktop/`: the standalone app: window, sidebar, page styles, and its version
  of `src/host.ts`
- `upstream.conf`: Code - OSS repository and pinned commit
- `dropped-paths.txt`: upstream paths TARS does not ship
- `patches/`: TARS changes to upstream files, applied in order
- `overlay/`: TARS-owned files copied on top, including
  `overlay/extensions/tars-chat/` (the chat extension) and
  `overlay/product.json` (product name, identifiers, and defaults)
- `prepare.sh`: generates `vscode/` from the pieces above
- `vscode/`: generated source tree (git-ignored)
- `run.sh`: prepare, build, and launch the editor with a local backend
- `tarside.sh`: prepare, build, and launch the editor against a remote backend

No extension marketplace, update server, settings sync, or telemetry endpoint is
configured in `product.json`.

## The standalone app

```bash
cd tars-code/desktop
npm install
npm start
```

It connects to `http://127.0.0.1:8787` until you choose another backend at the
bottom of the sidebar. "Start it" launches a local backend from the `.venv` at
the repository root, or from `tars.rootPath` in `settings.json`. Settings and
encrypted keys are kept in the `TARS Desktop` folder of the system's
application data; pass `--user-data-dir=<folder>` after `npx electron .` to use
another one. File contents open in your default editor, or with the command in
`tars.editorCommand`.

Not there yet: the changes, files, terminal, and tasks panel, MCP servers that
need a sign-in, packaging, and updates.

## Generate the source tree

```bash
./tars-code/prepare.sh
```

The first run fetches the pinned commit (needs network and `git`). Re-running
is safe: unchanged files are not rewritten, and `node_modules` and build outputs
are kept. `run.sh` and `tarside.sh` run it for you.

`vscode/` is its own git repository with upstream checked out and the TARS
changes staged, so inside it `git diff --cached` shows all TARS changes and
`git diff` shows your local edits. To keep a local edit, carry it back:

- upstream file: regenerate the patch that owns the file, for example
  `git -C tars-code/vscode diff HEAD -- src/main.ts src/commandLineConfiguration.ts`
  for `patches/08-argv-config-module.patch` (keep its one-line description)
- TARS-owned file: edit it under `overlay/`
- removed upstream path: add it to `dropped-paths.txt`

`prepare.sh` (and so `run.sh` and `tarside.sh`) stops while tracked files in
`vscode/` have edits that are not carried back. To discard them and
regenerate, run it with `TARS_DISCARD_LOCAL_EDITS=1`.

To move to a newer Code - OSS, change the commit in `upstream.conf`, run
`prepare.sh`, and refresh any patch that no longer applies.

## Run with a local backend (macOS/Linux)

Prerequisites: the TARS Python package installed in `.venv` at the repository
root (see the root `README.md`), `nvm`, and the native build tools Code - OSS
needs.

```bash
./tars-code/run.sh
```

The script selects the Node version from `vscode/.nvmrc`, installs npm
dependencies, compiles the editor and the `tars-chat` extension, starts
`tars serve` on `127.0.0.1:8787` (override the port with `TARS_SERVE_PORT`),
and launches the editor. Pass `--recompile` to force a core rebuild. If
`TARS_REMOTE_URL` is set, the script uses that backend and does not start a
local one.

## Run against a remote backend

```bash
TARS_REMOTE_URL=https://tars-backend.example.com \
TARS_API_KEY=<your-key> \
./tars-code/tarside.sh
```

This writes `tars.serverUrl` and `tars.apiKey` into the user settings of a
separate profile directory (`~/.tars-code`, override with `TARS_USER_DATA_DIR`).
On startup the extension moves the key into the editor's secure storage and
clears `tars.apiKey`.

## Manual build

Run `./tars-code/prepare.sh`, then from `tars-code/vscode`:

```bash
nvm install && nvm use
npm i
npm run compile
npx tsc -p extensions/tars-chat/tsconfig.json
./scripts/code.sh
```

Start a backend separately with `tars serve --host 127.0.0.1 --port 8787`.

## Settings

- `tars.serverUrl`: backend URL (default `http://127.0.0.1:8787`)
- `tars.apiKey`: API key for a remote backend (empty for local). Set it in the
  TARS settings panel or `TARS: Set Backend URL and Key`; it is kept in secure
  storage, not in `settings.json`
- `tars.rootPath`: TARS checkout (with its `.venv`) used to start the backend
  and local SearXNG; defaults to the checkout the editor was built from
- `tars.webSearch.provider`, `tars.webSearch.endpoint`,
  `tars.webSearch.apiKey`: web search for the backend the editor starts;
  override the matching `TARS_WEB_SEARCH_*` variables
- `tars.oauthBrowserApp`, `tars.oauthChromeProfileDirectory`,
  `tars.oauthChromeUserDataDir`: optional browser and Chrome profile for OAuth
  sign-in windows
- `tars.releaseManifestUrl`: optional release manifest for update notices;
  update checks are off when it is empty

These are user settings; workspace settings cannot override them.

In the editor, open the **TARS** activity bar icon or run `TARS: Open Chat`.
