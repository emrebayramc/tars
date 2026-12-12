# Security Policy

## Supported versions

Only the `main` branch is supported. Fixes land there.

## Trust model

The backend runs agent tools, including shell commands, as its own OS user.

- Without `TARS_API_KEY` or `TARS_USER_KEYS` it accepts unauthenticated
  requests and is meant for one person on one machine. It answers only
  loopback Host names (plus `TARS_ALLOWED_HOSTS`) and refuses cross-site
  browser requests.
- `TARS_USER_KEYS` separates sessions between users. It is not a filesystem
  or process boundary: any key holder can run commands as the backend user
  and point a session at any directory that user can read. Only users in
  `TARS_ADMIN_USERS` can change server settings and the shared user rules.

Reports that require a key holder to be untrusted on the host are out of
scope; reports of bypassing these boundaries are in scope.

## Reporting a vulnerability

Do not open a public issue. Report privately through GitHub private
vulnerability reporting:

https://github.com/emrebayramc/tars/security/advisories/new

Include:

- What the issue is and what an attacker could do with it.
- Steps to reproduce.
- Any proof of concept, logs or traces, with secrets removed.

## Workspace content

Treat a repository opened in TARS as untrusted input. Python plugins in a
workspace's `.tars/plugins/` run only when `TARS_ALLOW_WORKSPACE_PLUGINS=1` is
set; plugins in `~/.tars/plugins/` always load. TARS also loads `.env` from the
directory it is started in, so start it only from directories you trust.

## What to expect

TARS is maintained on a best-effort basis, so there is no guaranteed response
time. Reports are read and handled as time allows, with priority given to
severe issues. We prefer coordinated disclosure and will credit reporters who
want it.
