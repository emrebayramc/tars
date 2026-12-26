# TARS desktop app

An Electron app that talks to a TARS backend: sessions by repository on the
left, one conversation in the middle, and changes, files, terminals and tasks
in a side panel.

## Run from source

Needs Node.js 22.12 or newer. On Linux, `npm install` also compiles the terminal
component, which needs Python 3, `make`, a C++ compiler and Node.js 22.22.2+,
24.15+ or 26+.

```bash
npm install
npm start
```

The app connects to `http://127.0.0.1:8787`. If no backend runs there, "Start
it" launches one from the `.venv` at the repository root, or from the TARS
folder chosen in Settings. The app starts that backend by itself when it opens
if a model is set, and stops it when it quits. Without a model, it opens a
guided setup, which is also under Help > Set Up TARS. `./scripts/tars-ui.sh`,
run from the repository root, starts both.

`npm test` checks types and runs the tests. `npm run package` builds the
release package for your system in `release/`, with the backend and its own
Python inside, and needs [uv](https://docs.astral.sh/uv/); see
[`docs/DISTRIBUTION.md`](../docs/DISTRIBUTION.md).

`overrides` in `package.json` holds build tools at versions without known
security problems. `tar` 8 needs `node-gyp` 13, and `minimatch` 11 needs `glob`
14, so change those together. Remove an override once the tool that uses the
package asks for a fixed version itself.

## Layout

- `src/app/`: the window, side panel, terminals, settings and MCP
- `src/`: sessions, streaming and local tools; reaches the app through
  `src/host.ts`
- `media/`: scripts of the chat page and sidebar
- `pages/`: layout and styles, and the window's own scripts
- `resources/`: icons, and the script that opens TARS after the macOS installer

## Settings

Settings (`Cmd+,` or `Ctrl+,`) covers where TARS runs, models, MCP servers,
your rules, web search and the command for "Open in my editor". The backend
stores the model settings and your rules. The rest is in `settings.json` in the
`TARS Desktop` folder of the system's application data; the access key,
QwenCloud key and sign-ins are encrypted separately. Pass
`--user-data-dir=<folder>` to use another folder.

`tars.releaseManifestUrl`, set only in that file, is where the app looks for
new versions. Empty turns the check off. Restart the app after editing the file.

## MCP servers

Servers come from `.tars/mcp.json` in each repository. TARS can use them only
when the app has an access key, because the app runs the tools then. The app asks
before it runs a repository's servers for the first time, and again when their
configuration changes. A server that needs a sign-in opens it in your browser
and returns to `http://localhost:33418/`. If the server does not register
clients itself, the app asks for a client ID;
Slack is one of these.
