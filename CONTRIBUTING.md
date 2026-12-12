# Contributing to TARS

Thanks for helping. TARS is experimental and maintained on a best-effort basis,
so reviews may take a while. Small, focused pull requests get merged fastest.

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev,vector,objective-blob,checkpoint-postgres]'
cp .env.example .env   # fill in local values only
```

See the [README](README.md) for model configuration and running modes. For the
desktop editor, also read [`tars-code/README.md`](tars-code/README.md) and
[`tars-code/AGENTS.md`](tars-code/AGENTS.md).

## Checks

Run these before opening a pull request. They match CI
(`.github/workflows/ci.yml`). The full suite needs the extras from the setup
step above (`.[dev,vector,objective-blob,checkpoint-postgres]`).

```bash
python -m compileall -q src
ruff check src tests
python -m pytest -q  # pytest.ini adds the offline guard and test env
```

The editor extension has its own `*.test.ts` files under
`tars-code/overlay/extensions/tars-chat/src/`. After `./tars-code/prepare.sh`
and `npm i` in the generated tree, run them from
`tars-code/vscode/extensions/tars-chat`:

```bash
npx tsc -p . && npm test
```

## Pull requests

- Solve one problem per pull request and explain why, not only what.
- Keep the change as small as it can be while still being complete.
- Update docs when user-visible behavior or configuration changes.
- Add a test only when it guards real behavior; delete tests that no longer
  match the code instead of bending them to pass.
- Use clear, imperative commit messages.

## Secrets

- Never commit `.env`, API keys, tokens, private keys, or local runtime state
  (`.tars*`, logs, uploads, session exports, `scratch/`).
- Put new settings in `.env.example` with a placeholder value only.
- If you commit a secret by accident, rotate it first, then tell a maintainer.

## Design principles

[`AGENTS.md`](AGENTS.md) holds the project's design rules. It is written as
instructions for AI coding agents working on this repository. The design rules
apply to human contributors too; its working rules about not writing tests and
not running checks unless asked are for AI agents only. Humans should follow
the checks and pull request guidance on this page. In short:

- One visible stream per turn; no hidden runtimes or reviewer gates.
- Users choose modes and continuations; subagents are explicit and visible.
- Choose the simplest design that works. Remove dead code when its replacement
  lands.
- Keep always-loaded prompts tiny; put procedures in on-demand skills.
- Do not infer intent or success from regexes over natural language. Use typed
  state, tool evidence, and model judgment.
- Fix the root cause at its first invalid state, not with workarounds.
- Never swallow Python exceptions.

## Security issues

Do not open public issues for vulnerabilities. See [`SECURITY.md`](SECURITY.md).
