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

Every pull request needs one approving review from a committer or maintainer
other than its author. Some paths also need their code owner's review; see
[`.github/CODEOWNERS`](.github/CODEOWNERS). For how reviews, decisions and
roles work, see [`GOVERNANCE.md`](GOVERNANCE.md).

## Sign off your commits

TARS uses the [Developer Certificate of Origin](https://developercertificate.org/)
(DCO). By signing off a commit, you certify that you wrote the change or have
the right to submit it under the project's MIT license.

Sign off by adding `-s` when you commit:

```bash
git commit -s -m "Fix the session export path"
```

This adds a line with your name and email to the commit message:

```text
Signed-off-by: Your Name <you@example.com>
```

Use your real name or a name you are known by. A GitHub noreply address is
fine. A check on each pull request fails if a commit is not signed off. To fix
earlier commits on your branch, run `git rebase --signoff main` and force-push
the branch.

## Changes written with AI agents

AI coding agents are welcome, and [`AGENTS.md`](AGENTS.md) is written for
them. The person who opens the pull request is its author and is responsible
for it:

- Say in the pull request description when an agent wrote a substantial part
  of the change, and which one.
- Read and understand every line before asking for review. You should be able
  to explain any part of it to a reviewer without asking the agent.
- Run the checks above yourself.
- Your sign-off covers the agent's output too. Do not submit code you do not
  have the right to submit.
- Do not let an agent open pull requests or post review comments on its own.
  Pull requests with no human author engaged may be closed without review.

Agent-written changes get the same review as any other change.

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
