# Headless Slack TARS client

This client runs TARS without the desktop app and maps Slack threads to durable TARS sessions.
It runs as one process (on a server or in a container) for a single configured repository root.

## Install

```bash
pip install -e '.[slack]'
```

## Required Slack app setup

The client uses Slack Socket Mode, so the host does not need a public inbound URL.
Create a Slack app with:

- Bot token scopes: `app_mentions:read`, `chat:write`, and the message-read scope for the channels you allow, such as `channels:history` or `groups:history`.
- Event subscriptions: `app_mention` and `message.channels` or `message.groups` depending on where the bot runs.
- Socket Mode enabled with an app-level token.
- Interactivity enabled, so the plan and tool approval buttons reach the bot.

## Environment

```bash
SLACK_BOT_TOKEN=xoxb-...
SLACK_APP_TOKEN=xapp-...
TARS_REPO_ROOT=/workspace/repo
TARS_REPO_URL=git@github.com:org/repo.git
TARS_DEFAULT_BRANCH=main
TARS_SLACK_ALLOWED_CHANNELS=C123,C456
TARS_SLACK_ALLOWED_USERS=U123,U456
TARS_GIT_USER_NAME="TARS Slack Bot"
TARS_GIT_USER_EMAIL=tars-bot@example.com
# Optional owner namespace for Slack-managed repositories (default slack:<team>).
TARS_SHARED_WORKSPACE_OWNER_ID=alice
```

When `TARS_SHARED_WORKSPACE_OWNER_ID` is set, Slack-managed repositories belong
to that owner instead of `slack:<team>`; existing `slack:<team>` records are
migrated on first use.

`TARS_SLACK_ALLOWED_CHANNELS` or `TARS_SLACK_ALLOWED_USERS` is required; the
client refuses to start without at least one. With only channels set, any member
of those channels is admitted; with users set, only those users. Scheduled jobs
re-check the allowlist when they come due.

For SSH git credentials, make the key and known-hosts file available to the process and set:

```bash
TARS_GIT_SSH_KEY_PATH=/secrets/id_ed25519
TARS_GIT_SSH_KNOWN_HOSTS=/secrets/known_hosts
```

A GitHub App installation token or other credential mechanism can also be provided before startup, as long as `git fetch origin` works from `TARS_REPO_ROOT`.

## Run

```bash
./scripts/tars-slack.sh
```

or:

```bash
tars-slack
```

Startup behavior:

1. Clone `TARS_REPO_URL` into `TARS_REPO_ROOT` if needed.
2. Verify `git rev-parse --show-toplevel` matches `TARS_REPO_ROOT`.
3. Configure git author identity.
4. Verify git credentials with `git fetch --dry-run origin` when an origin remote exists.
5. Connect to Slack via Socket Mode.

## Slack usage

Mention the bot in a channel to create a TARS session:

```text
@tars what does the billing reconciler do?
```

Replies in that Slack thread continue the same TARS session. Useful thread commands:

```text
mode auto
mode investigate
mode plan
mode execute
status
repo
reset
schedule 09:30 Europe/Istanbul run the nightly report and summarize failures
scheduled
scheduled <job_id>
cancel scheduled <job_id>
```

`schedule HH:MM <IANA-timezone> <task>` queues `<task>` to run in this thread at
the next occurrence of that local time (24-hour clock; the timezone must be an
IANA name such as `UTC` or `America/New_York`). TARS posts the result in the
thread. Only messages that start with `schedule` are commands; other text is an
ordinary request.

Any allowed user may reply in a thread to continue its session; approvals are owner-only. When TARS writes a plan, it posts **Approve plan** and **Reject plan** buttons in the thread; only the session owner (the user who started it) can use them. A tool request that needs approval is shown privately to the session owner with **Approve** and **Cancel** buttons; `review tool request` resends it and `cancel tool request` cancels it. Replies such as "yes" are ordinary messages, not approvals.

## Safety notes

- The client refuses to run if the configured repo root does not match the git top-level.
- A Slack channel or user allowlist is required.
- Code changes use the same TARS agent/tool guardrails as the other clients.
- The client runs as a single process. Running several copies would need the Slack thread lock and session mapping in shared storage, which TARS does not provide.
