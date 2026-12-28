# Local development

You can run the whole backend and the terminal client on your machine with one
model API key. No cloud storage account is needed. This page covers setup,
connecting the desktop app, optional web search, the checks to run, and
where local state is written.

## Set up the backend

You need Python 3.11+, git, and a model that supports the Responses API with
tool calling.

```bash
git clone https://github.com/emrebayramc/tars.git
cd tars
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
cp .env.example .env
```

Set the model in `.env`. The minimal OpenAI setup is two lines:

```bash
TARS_AGENTIC_MODEL=openai/<model>
OPENAI_API_KEY=sk-...
```

For an OpenAI-compatible endpoint, also set `OPENAI_BASE_URL`. For Azure OpenAI,
use `TARS_AGENTIC_MODEL=azure/<deployment>` with `AZURE_OPENAI_API_KEY`,
`AZURE_OPENAI_ENDPOINT` and `AZURE_OPENAI_API_VERSION`. For Claude, install the
`anthropic` extra (`pip install -e '.[dev,anthropic]'`) and set
`TARS_AGENTIC_MODEL=anthropic/<model>` (for example
`anthropic/claude-sonnet-5-5`) with `ANTHROPIC_API_KEY`. For a model on your
own machine, see [Local models](#local-models). The provider settings
are read in `src/tars/model_provider.py` (`connection_kwargs`), and the server
refuses to start without them (`require_model_configuration` in
`src/tars/agentic/model/model_catalog.py`). `tars-setup --mode local` writes these
values interactively.

Check the setup:

```bash
tars-doctor            # Python, git, node, gh, and the model settings
tars-doctor --desktop  # also require the Node version the desktop app needs
```

`tars-doctor` (`src/tars/doctor.py`) reads `.env` but never prints secret
values. If `TARS_REMOTE_URL` is set, it checks that backend's `/api/health` and
`/api/health/ready` instead of the local model settings.

Web search is off by default, so a local run needs no Docker. See
[Web search](#web-search-optional) to turn it on.

### Windows

The backend runs natively on Windows. In PowerShell:

```powershell
git clone https://github.com/emrebayramc/tars.git
cd tars
py -3.11 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e '.[dev]'
Copy-Item .env.example .env
$env:PYTHONUTF8 = "1"   # recommended: UTF-8 for files and child-process output
tars serve
```

What differs from macOS and Linux:

- The `Shell` tool runs commands in PowerShell 7 (`pwsh`) when it is on `PATH`,
  otherwise in the built-in Windows PowerShell 5.1, with `-NoProfile`
  (`shell_argv` in `src/tars/local_processes.py`). The model is told which
  shell it has. Commands sent to the desktop app run on its machine
  instead.
- Cancelling or timing out a command kills its process tree with
  `taskkill /T /F` right away; Windows has no graceful stop for a console
  tree. A child that outlived its parent command is not reached.
- An operator execution policy (`TARS_EXECUTION_POLICY`) blocks local `Shell`
  commands on Windows, because its plans are POSIX argv.
- PR delivery validation commands run through `sh -lc`. To use them, put Git
  for Windows' `bin` directory (for example `C:\Program Files\Git\bin`) on
  `PATH`.
- The `scripts/*.sh` launchers need bash. Without bash,
  run `tars serve` and `tars text` from the repository root; both load `.env`
  from the current directory. For web search, start SearXNG yourself with
  `docker compose up -d searxng`.

## Local models

TARS can run against a model served on your machine by Ollama, LM Studio or
vLLM, through their OpenAI-compatible Responses API (`/v1/responses`). Use the
`local/` prefix, not `openai/`:

```bash
TARS_AGENTIC_MODEL=local/qwen3:4b
TARS_LOCAL_BASE_URL=http://localhost:11434/v1
# TARS_LOCAL_API_KEY=...   # only if the server requires a key
```

The prefix tells TARS what a local server cannot do, which an
`openai/<model>` name with `OPENAI_BASE_URL` cannot express:

- A local server applies an output schema as a grammar over the whole reply,
  so it can no longer emit tool calls. TARS therefore reports the final answer
  through a `FinishTurn` tool instead of a schema-constrained message
  (`src/tars/agentic/terminal/terminal_transport.py`).
- It ignores `tool_choice="required"`. When TARS must force that single
  tool, it sends the tool's schema as the output schema and reads the reply as
  the call (`_schema_forced_tool` in `src/tars/model_provider.py`).
- It accepts `previous_response_id` but keeps no history, so the model would
  silently lose context. TARS sends the full input on every request instead.

With Ollama (tested with 0.40):

```bash
brew install ollama            # or see https://ollama.com/download
ollama pull qwen3:4b           # about 2.5 GB
OLLAMA_CONTEXT_LENGTH=32768 ollama serve
```

Ollama's default context of 4096 tokens is too small: the TARS instructions
and tool schemas alone are about 10,000 tokens, and the server rejects the
request. Set `OLLAMA_CONTEXT_LENGTH` (or the server's equivalent) to at least
32768 and set `TARS_DEFAULT_CONTEXT_WINDOW_TOKENS` to the same value so TARS
compacts replay before it overflows.

Hardware and quality:

- A 4B model at 32K context needs about 6 GB of free memory; on an Apple
  silicon Mac each model step takes 10 to 40 seconds. Larger models need
  proportionally more memory and time.
- Small models call tools correctly but often fill TARS's typed terminal
  decision inconsistently, and TARS rejects such a decision rather than guess.
  With `qwen3:4b`, a turn that reads a file runs the tool and gives the right
  answer, but the decision is usually rejected. Use the largest model your
  machine can run for real coding work.
- Embeddings are separate: set `TARS_EMBEDDING_MODEL=local/<embedding-model>`
  only if the server serves one.

## Run the terminal client

```bash
./scripts/tars-text.sh -p /path/to/your/project
```

The script resolves relative `-p` paths from the caller's working directory,
activates `.venv`, fills unset variables from `.env`, starts SearXNG if
configured, and runs `tars text`. `tars text` (`src/tars/text_mode.py`) first
looks for a server at `TARS_SERVER_URL` (default `http://127.0.0.1:8787`). If
one answers `/api/health`, it streams turns over `POST /api/chat/stream`: it
sends the `-p` directory (or the current directory) as the session workspace
and `TARS_API_KEY`, when set, as a bearer token. Pass `--session` (`-s`) to
resume a session, `--message` (`-m`, or `-` for stdin) for a single turn, and
`--mode` (`auto`, `execute`, `plan`, `investigate`) to choose a turn mode.
Otherwise it runs a standalone loop in the same process that calls `run_turn`
directly.

Use `--stream` to require the server instead of falling back to standalone.
`--model provider/deployment` starts new sessions with a model offered by
`/api/session-models`. It cannot be combined with `--session`. Creating
a session makes no model request, so a model that does not work fails on the
first message.
`tars-doctor` checks server readiness without making a model request.
If a stream disconnects, inspect the session before repeating an action.

To run the server separately, for example under a debugger:

```bash
tars serve                 # 127.0.0.1:8787; change with --host and --port
tars serve --reload        # restart on code changes
```

Then run `tars text` in a second terminal. Other `tars` commands are `status`,
`metrics`, `version`, `project`, `memory`, `soul` and `skill` (`src/tars/cli.py`).

Local browser tools (`browser` pack) work directly from the backend and terminal
client without the desktop app: `browser_connect(source="workspace")` launches
an isolated headless Chrome/Chromium instance over CDP and `browser_screenshot`
returns both the saved PNG path and a model-visible image. Set
`TARS_BROWSER_EXECUTABLE` if your Chrome/Chromium binary is in a non-standard path.

## Connect the desktop app

The desktop app needs Node.js 22.12 or newer. See
[`tars-code/README.md`](../tars-code/README.md).

```bash
./scripts/tars-ui.sh
```

The script activates `.venv`, loads `.env`, and starts `tars serve` on
`127.0.0.1:8787` unless a backend already answers there. It then installs the
app's packages on first run and opens it. A backend it started stops when the
app quits. To open the app on its own, run `npm start` in `tars-code/`.

### Who executes tools

- **Without an API key** (the local default), the app does not declare itself
  a tool executor. The backend runs tools itself.
- **With an API key set** in the app, it sends `X-Tool-Execution: remote` and
  the list of tools it supports (`tars-code/src/extensionConnection.ts`). The
  backend then sends tool calls to the app, which runs them in the session's
  repository (`src/tars/server/stream_state.py`).

MCP servers always run in the app. A backend that the app starts reaches them
through a private local address (`tars-code/src/mcpBridge.ts`). Any other
backend needs an API key for them.

To test the app's executor against a local backend, set the same key as
`TARS_API_KEY` in `.env` and as the access key in the app's settings.

If neither `TARS_API_KEY` nor `TARS_USER_KEYS` is set, the backend accepts
unauthenticated requests. Keep it on `127.0.0.1`.

## Web search (optional)

`WebSearch` uses a local SearXNG container defined in `docker-compose.yml`.

It needs Docker.

1. Set `TARS_SEARXNG_SECRET` in `.env` to any random string, for example the
   output of `openssl rand -hex 32`.
2. Set `TARS_WEB_SEARCH_PROVIDER=searxng` and
   `TARS_WEB_SEARCH_ENDPOINT=http://localhost:9185/` (commented out in
   `.env.example`).
3. Run `docker compose up -d searxng`.

`./scripts/tars-text.sh` runs step 3 for you through
`scripts/searxng_startup.py`. `./scripts/tars-ui.sh` does not, so
start the container yourself when you use the desktop app.

## Checks to run

See [Checks in CONTRIBUTING.md](../CONTRIBUTING.md#checks).

## Debugging prompts

Three scripts rebuild what TARS sent to the model from a session export
(`GET /api/sessions/export/<session_id>`). Run them from the repo root with
`PYTHONPATH=src`:

- `scripts/dump_session_prompt_from_export.py` prints the instructions and
  input for each iteration.
- `scripts/check_prompt_prefix_stability.py` reports where the full prompt
  first changes between consecutive iterations, which breaks prompt caching.
- `scripts/check_replay_prefix_stability.py` does the same for the replayed
  tool calls only.

## Where local state lives

Paths are relative to the backend's working directory: the directory you run
`tars serve` or `tars text` from (`TARS_UI_WORKING_DIR` overrides it for the
server). For `tars-ui.sh`, that is the repository root. All of these are ignored by
git; never commit them.

| Path | What | Code |
| --- | --- | --- |
| `.tars_sessions/<id>.json` | Session snapshots. Override the directory with `TARS_UI_SESSIONS_DIR`. | `src/tars/server/session_store_helpers.py` |
| `.tars_sessions/<id>.checkpoint.jsonl` | Journal for remote tool calls in flight, used for restart recovery. | `src/tars/server/session_checkpoint.py` |
| `.tars_sessions/<id>.llm-requests/` | Exact model request bodies for a session, kept out of session state. | `src/tars/llm_request_store.py` |
| `.tars_uploads/` | Chat uploads. With an absolute `TARS_UI_SESSIONS_DIR`, uploads go to its `uploads/` subdirectory; `TARS_UI_UPLOADS_DIR` overrides both. | `src/tars/chat_text.py` |
| `.tars/server.log` | Server log, rotated at 10 MB. Override with `TARS_LOG_FILE`. | `src/tars/server/server_logging.py` |
| `.tars/metrics.json` | Usage metrics read by `tars metrics`. | `src/tars/metrics.py` |
| `.tars/tool-results/<session>/` | Full output of tool results that were truncated for the model. Written in the directory the tool ran in, which may be your workspace rather than the backend's working directory. | `src/tars/agentic/tools/tool_result_artifacts.py` |
| `.tars_memory/` | Project memory (events and facts). | `src/tars/memory/store.py` |
| `~/.tars/` | Per-user files: `memory/`, `objectives/` (or `TARS_OBJECTIVE_DIR`), `transcripts/` (or `TARS_TRANSCRIPTS_DIR`), `skills/`, `subagents.json`, `user_rules.md`, and the `projects.json`/`current.json` pair used by `--project`. | `src/tars/memory/store.py`, `src/tars/transcripts/writer.py`, `src/tars/project/manager.py` |

A workspace's own guidance lives in its `.tars/` directory: `rules.md`,
`skills/`, `mcp.json` and `subagents.json`. Those files are inputs you may
choose to commit in that workspace; the runtime files above are not. The desktop app
lists the runtime files in the repository's `.git/info/exclude`, so Git ignores them
without a change to the project (`tars-code/src/projectFiles.ts`).

To inspect a turn, use the session export at
`GET /api/sessions/export/<session_id>` before reading logs or session files.

## Objective Tree storage

Objective Tree records, delivery journals and acceptance records are stored under
`TARS_OBJECTIVE_DIR` (default `~/.tars/objectives`) by
`create_objective_storage` in `src/tars/agentic/objective/objective_storage.py`.
Set `TARS_OBJECTIVE_CONTAINER_URL` (with the `objective-blob` extra) to use an
Azure blob container instead.

`TARS_OBJECTIVE_STORAGE_ENABLED=false` turns storage off. Without a store:

- `record_primary_user_turn` records a simple primary scope for the turn and
  skips Objective Tree intake.
- The objective result fence accepts results without checking an objective
  origin.
- The tool list drops `UpdateObjectiveTree`, `VerifyObjectiveEvidence`,
  `GetObjectiveConstraint` and `ListObjectiveWork`, and keeps `TodoWrite` for
  task tracking (`_tools_for_state` in `src/tars/agentic/tools/tool_schema.py`).

The optional PostgreSQL turn journal
(`checkpoint-postgres` extra) is described in
[`infra/tars-checkpoint.md`](../infra/tars-checkpoint.md).
