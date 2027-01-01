# TARS

TARS is an agentic coding assistant. A Python backend runs the agent loop,
calls the model, and executes tools such as shell commands, file edits, search,
git and pull requests. You talk to it from a terminal client, from a desktop
app, or from Slack.

## Project status

TARS is experimental and maintained on a best-effort basis. Expect rough edges
and breaking changes.

What works:

- The terminal client and the backend server on macOS, Linux and Windows
  (on Windows the agent's shell is PowerShell; see
  [local development](docs/local_development.md#windows)).
- The desktop app on macOS, run from source or packaged, and release builds
  for macOS (Apple Silicon), Windows x64 and Linux x64 (`.tar.gz`, `.deb`,
  `.rpm`). Releases are signed and notarized only when the maintainer's
  signing certificates are configured; otherwise they are ad-hoc signed or
  unsigned. See [distribution](docs/DISTRIBUTION.md).
- Models from the OpenAI API or an OpenAI-compatible endpoint (`openai/`),
  Azure OpenAI (`azure/`) and QwenCloud (`qwencloud/`).
- Optional web search through a local SearXNG container.
- An experimental Android client in `mobile/` that connects directly to a
  backend (not published to an app store).

Experimental:

- Anthropic models (`anthropic/<model>`, `anthropic` extra). Live testing so
  far is a few manual runs with Claude Sonnet 5.6 on 0.3.25: multi-step tool
  use, prompt caching and messages sent during a turn. Automated tests use
  recorded API events only; reports welcome. Known limitation: TARS rebuilds
  the conversation from its own compacted history, so Claude's thinking blocks
  are not sent back between tool steps.
- Local models (`local/<model>` with Ollama, LM Studio or vLLM). Tool calls
  work, but small models (around 4B parameters) often fail TARS's final
  answer checks; use a larger model. See
  [local development](docs/local_development.md#local-models).

## Install the desktop app

Release packages carry the backend and its own Python, so there is nothing else
to set up. On macOS, open `tars-macos-arm64.pkg` and follow the installer; on
Windows, run `tars-setup-windows-x64.exe`. TARS then asks for a model provider,
its key, a model and a project folder, and starts and stops its backend itself.
You need git; on a Mac, `xcode-select --install` adds it. Packages that are not
signed yet show a warning from the system the first time.

Search your chats from the sidebar, or press Cmd+K (Ctrl+K on Windows and
Linux). It looks through titles and messages in every project.

To build the package for your own system, see
[distribution](docs/DISTRIBUTION.md#artifacts).

## Quick start (from source)

You need Python 3.11+, git, and a model API key. On Windows, follow the PowerShell steps in
[local development](docs/local_development.md#windows) instead.

```bash
git clone https://github.com/emrebayramc/tars.git
cd tars
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
cp .env.example .env
```

Edit `.env` and set one model and its provider. The backend refuses to start
without them. The minimal OpenAI setup is two lines:

```bash
TARS_AGENTIC_MODEL=openai/<model>
OPENAI_API_KEY=sk-...
```

- **OpenAI or an OpenAI-compatible endpoint:** `TARS_AGENTIC_MODEL=openai/<model>`
  and `OPENAI_API_KEY`, plus `OPENAI_BASE_URL` for a non-OpenAI endpoint.
- **Azure OpenAI:** `TARS_AGENTIC_MODEL=azure/<deployment>` and
  `AZURE_OPENAI_API_KEY` (or a Microsoft Entra ID token in `AZURE_OPENAI_AD_TOKEN`),
  `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_API_VERSION`.
- **Anthropic:** install the `anthropic` extra, then
  `TARS_AGENTIC_MODEL=anthropic/<model>` (for example
  `anthropic/claude-sonnet-5-5`) and `ANTHROPIC_API_KEY`.
- **Local model (Ollama, LM Studio, vLLM):** `TARS_AGENTIC_MODEL=local/<model>`
  and `TARS_LOCAL_BASE_URL` (for Ollama, `http://localhost:11434/v1`). See
  [Local models](docs/local_development.md#local-models) for hardware and
  quality caveats.

The model must support tool calling. TARS has no default chat model; you
always name one. (The optional image and video tools default to the Azure
deployment names `gpt-image-2` and `sora-2`; change them with
`TARS_IMAGE_MODEL` and `TARS_VIDEO_MODEL`.)

`tars-setup --mode local` can write these values interactively. Then start the
terminal client on the project you want TARS to work in:

```bash
./scripts/tars-text.sh -p /path/to/your/project
```

Without `-p`, TARS works in this repository. Relative `-p` paths resolve from
your current directory. Use `-s <session-id>` to resume a session, `-m <prompt>`
(or `-m -` to read from stdin) for a one-shot turn, and `--mode`
(`auto|execute|plan|investigate`) to pick a turn mode. Type `/help` in the
prompt for interactive commands. Runtime logs are hidden; set
`TARS_LOG_LEVEL=INFO` to see them.

The terminal client first looks for a running backend at `TARS_SERVER_URL`
(default `http://127.0.0.1:8787`) and streams your turns over SSE, with
`TARS_API_KEY` as a bearer token if set. If no backend answers, it runs the
agent in the same process instead. With a remote backend, the `-p` path must
exist on the backend's machine, because that is where the tools run.

`tars-doctor` checks your setup without printing secrets.

## TARS for Chrome

[Mini-TARS for Chrome 0.5.0](chrome-extension/README.md) connects Chrome to a local Mac
terminal backend or the TARS desktop app without remote debugging. Install the
separate source native host `com.tars.chrome` for the extension's actual ID. The
installer's `--enable` flag saves explicit user opt-in in
`~/.tars/chrome-native/enabled-v1` after successful host installation. Without that
flag, installation does not create opt-in or remove an existing marker. Explicit
`TARS_CHROME_PAIRING_UI=native` launch remains an alternative. See the extension README
for the install command and manual alternatives. Do not enable native pairing for a shared backend.
Persistent opt-in activates Python pairing only on an established loopback-only,
single-user Mac backend; the desktop app must run on that Mac. It does not
switch your configured backend or browser source, or authorize actions by itself.

Use the minimal chat side panel with History, New chat, model selection and streaming
responses from your existing local backend (default `http://127.0.0.1:8787`, editable
in Settings as a strict loopback HTTP port URL). On macOS, `server_auth.py` admits
only exact installed extension origins from the same-user, non-symlink native-host
manifest (maximum 16KB); Host checks and required API keys remain enforced.

In Chrome's side panel, choose Auto or Ask mode and click
**Connect to TARS on this Mac**. Chrome requests optional `https://*/*` access
on that click; confirm **All HTTPS websites (default port 443, no credentials)**
in the native Mac dialog. No origin allowlist is needed. Request an extension connection in your
TARS session. The extension worker polls for one authorized pending session and transfers
the one-time code privately; codes and channel tokens are not saved or sent to chat.
The local trust boundary is your OS user, not protection from malicious same-user code.

Each managed connection starts with zero tabs and accesses only tabs TARS directly
creates in that window—not existing tabs, site popups, moved or replacement tabs.
Old tabs are never reclaimed. HTTPS opening/navigation, selection, reading
and scrolling run without repeated panel prompts; switching active tabs does not
change TARS's selected tab. HTTPS permission must remain granted. Non-HTTPS,
non-default-port or credential-bearing redirects block page access, not network traffic.

**Auto** is the default on new Connect consent and skips per-action panel prompts
for eligible clicks, typing, Enter, navigation and managed tab selection. **Ask**
requires **Allow once**, declining after 25 seconds without approval. Switching to
Ask saves immediately; upgrading to Auto requires native consent when needed.
Typing may autosave or trigger website actions; password/card/OTP/token/file/hidden
and private fields remain blocked. Auto never bypasses `/authorize`, page checks, TARS tool
approval or operator policy. Visible page text and action data can reach the configured
backend/model provider and remain in TARS records; filtering is not a privacy guarantee.

Chrome stores a random per-profile device ID, `scope: "all-https"`, `autoActions`,
consent flag and reconnect preference locally. Native v3 grants contain exactly
`{version:3, scope:"all-https", autoActions}` and are keyed by a hash of extension ID
and device ID. Old v1/v2 consent records require fresh confirmation, never silent
expansion. Worker-owned polling and live sessions survive panel close/switch;
new panels subscribe to current state. A half-minute alarm resumes device polling.
Only explicit Stop/Forget, permission/window loss or connection expiry/failure ends
the live session. **Stop connection and reconnect**
disables reconnect until **Resume**, which uses only saved consent and existing site
grants. **Forget device** stops the session and removes the native grant and local
preferences; a failed Forget retains the identity disabled for an explicit retry.
Neither operation closes tabs, undoes actions, deletes sent data or removes Chrome
site permissions. Remove site grants in extension settings. Unknown write outcomes
are not replayed, even after reconnect.

Manual **Share this tab** remains a secondary option: read a one-time code in the
owner's private local UI, never chat, and enter it on the intended HTTP(S) tab. It
disables automatic reconnect and requires **Allow once** for clicks, typing and
same-origin navigation. See the [privacy policy](docs/chrome-privacy.md) for data flow,
permissions and separate revocation controls.

## Running modes

| Mode | Command | Notes |
| --- | --- | --- |
| Terminal | `./scripts/tars-text.sh -p <project>` | Loads `.env`, starts SearXNG if configured, runs `tars text` on the project. |
| Server | `tars serve` | HTTP and SSE backend on `127.0.0.1:8787` (change with `--host`, `--port`). |
| Desktop app | `./scripts/tars-ui.sh` | Loads `.env`, starts the backend if none is running, and opens the app from source. Needs Node.js 22.12+. See [`tars-code/README.md`](tars-code/README.md). Release builds include the backend; see [Install the desktop app](#install-the-desktop-app). |
| Slack bot | `tars-slack` | Needs the `slack` extra. See [`docs/HEADLESS_SLACK_CLIENT.md`](docs/HEADLESS_SLACK_CLIENT.md). |
| Docker | `docker compose --profile backend up -d` | Self-hosted backend on `127.0.0.1:${TARS_BACKEND_PORT:-8787}`, configured from `.env`. See [Docker](#docker). |

Web search is off by default. To enable it, set
`TARS_WEB_SEARCH_PROVIDER=searxng` and `TARS_SEARXNG_SECRET` (any random
string, for example `openssl rand -hex 32`) in `.env`. `scripts/tars-text.sh`
then starts a local SearXNG container through Docker; with other launchers, run
`docker compose up -d searxng` yourself.

### Docker

The container refuses to start without `TARS_API_KEY` or `TARS_USER_KEYS`
(set `TARS_ALLOW_UNAUTHENTICATED=1` only for trusted local use). It runs as an
unprivileged user and keeps its state in the `tars-data` volume at `/data`.

- Inside the container `localhost` is the container itself. For a model
  served on your machine, use
  `TARS_LOCAL_BASE_URL=http://host.docker.internal:<port>/v1`.
- The agent works on files inside the container, not on your machine. To get
  a project in, send `clone <repository-url>` as a chat message (from the
  desktop app, the Android app or Slack): the backend clones it into a managed
  workspace you can then select. The container needs Git access to the
  repository (for example `GH_TOKEN`). Alternatively, mount a project
  directory under `/data/workspaces` in a `docker-compose.override.yml`.
- Web search runs as a separate service:
  `docker compose --profile search --profile backend up -d`, with
  `TARS_WEB_SEARCH_PROVIDER=searxng`, `TARS_SEARXNG_SECRET` and
  `TARS_WEB_SEARCH_ENDPOINT=http://searxng:8080/` in `.env`.

### Remote backends and access

To use a backend running elsewhere, enter its address and key in the desktop
app's settings, or set `TARS_SERVER_URL` (terminal client) or
`TARS_REMOTE_URL` (`tars-doctor`) and `TARS_API_KEY`.
If neither `TARS_API_KEY` nor `TARS_USER_KEYS` is set, the backend accepts
unauthenticated requests, so keep it on localhost. Without a key it answers
only requests addressed to `127.0.0.1`, `localhost` or `::1` (add names with
`TARS_ALLOWED_HOSTS`), and it always refuses browser requests from other
sites, so web pages cannot drive it.

`TARS_USER_KEYS` separates sessions between users, not filesystems: every user
can run shell commands as the backend's OS user and can point a session at any
directory it can read. Give keys only to people you would give a shell on that
host. With `TARS_USER_KEYS`, only the users in `TARS_ADMIN_USERS` can change
server settings and the shared user rules.

## Configuration

All settings are environment variables. [`.env.example`](.env.example) lists
them with comments. Only `TARS_AGENTIC_MODEL` and its provider credentials are
required. The backend reads `.env` when it starts, so restart it after a change.
With `tars serve`, a variable already set in your shell wins over `.env`; TARS
prints a warning when a TARS or provider setting differs.

Every agent role uses `TARS_AGENTIC_MODEL` unless you override it:

- `TARS_SESSION_MODELS`: comma-separated models offered in the session model
  picker, for example `azure/<deployment>,azure/<other-deployment>`. Without it,
  the picker offers only `TARS_AGENTIC_MODEL`. TARS does not look up which models
  your provider has; all `azure/` models must be deployed in the resource named by
  `AZURE_OPENAI_ENDPOINT`.
- Role overrides: `TARS_CODING_MODEL` (turns in sessions with no model
  picked), `TARS_LIGHT_MODEL` (summaries), `TARS_STRONG_MODEL`,
  `TARS_EXPLORE_MODEL` (explore subagents), `TARS_ORCHESTRATOR_MODEL`
  (subagents), `TARS_TITLE_MODEL` (session titles) and `TARS_MEMORY_MODEL`.
- `TARS_EMBEDDING_MODEL` (for example `openai/text-embedding-3-small`): needed
  only for the codebase index and vector memory. It has no
  default; those features report a configuration error when it is unset.
- `QWEN_API_KEY` and `QWEN_API_BASE` for `qwencloud/<model>` names.
- `ANTHROPIC_API_KEY` and optional `ANTHROPIC_BASE_URL` for
  `anthropic/<model>` names. TARS calls the Messages API statelessly with
  prompt caching on the instructions and transcript. Anthropic has no
  embeddings API, so `TARS_EMBEDDING_MODEL` must name another provider.
- `TARS_LOCAL_BASE_URL` and optional `TARS_LOCAL_API_KEY` for `local/<model>`
  names served through an OpenAI-compatible Responses API.
- `TARS_MODEL_PRICING`: per-token USD rates by model ID. Without a rate, cost is
  reported as unknown.
- `TARS_DEFAULT_CONTEXT_WINDOW_TOKENS` (default 200000),
  `TARS_DEFAULT_REASONING_EFFORT` (default medium; the desktop app can set another
  effort per session) and `TARS_DEFAULT_VERBOSITY` (low, medium or high; default
  medium).

The backend keeps state on local disk. Objective Tree records live under
`TARS_OBJECTIVE_DIR` (default `~/.tars/objectives`). To keep them in an Azure
blob container instead, set `TARS_OBJECTIVE_CONTAINER_URL` and install the
`objective-blob` extra. `TARS_OBJECTIVE_STORAGE_ENABLED=false` turns Objective
Tree storage off.

Telemetry is off. OpenTelemetry traces are exported only when you set
`OTEL_EXPORTER_OTLP_ENDPOINT` or `TARS_OTEL_CONSOLE` (requires the `otel` extra). Model-call traces carry
model names, token counts and estimated cost, not prompts or responses.

## Optional extras

Install with `pip install -e '.[extra1,extra2]'`.

| Extra | Adds |
| --- | --- |
| `anthropic` | Anthropic SDK for `anthropic/<model>` names. |
| `slack` | Slack bot (`tars-slack`). |
| `telegram` | Telegram channel. |
| `vector` | Vector memory (LanceDB). |
| `otel` | OpenTelemetry SDK and OTLP exporter for trace export. |
| `objective-blob` | `azure-identity` for durable Objective Tree storage in Azure Blob Storage (the Blob SDK is a base dependency). |
| `checkpoint-postgres` | PostgreSQL turn journal. See [`infra/tars-checkpoint.md`](infra/tars-checkpoint.md). |
| `voice` | Azure Speech for the GenerateNarration tool. The Azure Speech SDK is proprietary-licensed. |
| `all` | All of the above except `voice`, which you must request explicitly because of its proprietary licence. |
| `dev` | `pytest`, `ruff` and `requests`. |

## Repository map

- `src/tars/agentic/`: agent loop, tools, prompt assembly, model catalog.
- `src/tars/server/`: FastAPI backend, sessions, SSE streaming.
- `src/tars/skills/`: built-in skills the agent loads on demand.
- `src/tars/slack/`: Slack bot.
- `tars-code/`: desktop app (Electron).
- `mobile/android/`: experimental Android client.
- `scripts/`: launchers, prompt-debugging and release helpers.
- `infra/`: container entrypoint and PostgreSQL schema.
- `tests/`: pytest suite.
- `docs/`: design notes.

## Documentation

Start at [`docs/README.md`](docs/README.md). Release builds are described in
[`docs/DISTRIBUTION.md`](docs/DISTRIBUTION.md) and planned provider support in
[`docs/ROADMAP.md`](docs/ROADMAP.md).

## Contributing and security

- [`CONTRIBUTING.md`](CONTRIBUTING.md): setup, checks, pull requests.
- [`GOVERNANCE.md`](GOVERNANCE.md): roles, reviews, decisions, and how to
  become a committer or maintainer. Current ones are in
  [`MAINTAINERS.md`](MAINTAINERS.md).
- [`AGENTS.md`](AGENTS.md): design rules, written as instructions for AI coding
  agents working on this repository.
- [`SECURITY.md`](SECURITY.md): report vulnerabilities privately.
- [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md).

## License

MIT. See [`LICENSE`](LICENSE). Third-party notices are in
[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
