# TARS desktop app: agent instructions

Follow the repository root `AGENTS.md`; the notes below are specific to this
folder.

- `src/app/` is the Electron app: window, side panel, terminals, settings and
  MCP. The rest of `src/` is TARS's client code. It reaches the app only
  through `src/host.ts` and must not import `electron`.
- `media/` holds the scripts of the chat page and sidebar; `pages/` holds the
  layout and styles, plus the window's own scripts. Pages allow no inline
  scripts.
- The app defaults to a local backend at `http://127.0.0.1:8787`. Remote URLs
  and API keys come from user settings only. Do not build in a private backend
  or telemetry.
