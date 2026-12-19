# macOS Chrome native bootstrap (TARS 0.6.0)

Source-only host **`com.tars.chrome`** confirms device consent and transfers private
pending pairing codes. It discovers only the private running-backend record;
it does not modify Chrome, start a backend, scan ports, switch
your active backend, grant website permissions or execute browser actions. No
installation occurs on import. The extension worker owns polling and live sessions,
so closing/switching its chat side panel only detaches UI.

## Explicit installation

Use the existing TARS Python environment and load the same resolved extension
folder in Chrome (commands provided, not executed during implementation):

```sh
PYTHONPATH=/Users/emrebayram/a-project/tars/src /Users/emrebayram/a-project/tars/.venv/bin/python -B -m tars.chrome_native.install --extension-dir /Users/emrebayram/a-project/tars/chrome-extension --enable
```

For a store/keyed extension, use `--extension-id <actual-public-extension-id>`
instead. IDs have 32 lowercase `a`–`p` characters. Moving an unkeyed unpacked folder
changes its ID: Chromium derives it from the resolved filesystem path. Installation
is per-user, without `sudo`; retain the interpreter and checkout. It does not
create an environment or install dependencies, and is not a signed app/PKG.

The installer writes:

- `~/.tars/chrome-native/native-host` (`0700`), with absolute interpreter/source
  paths. It launches isolated Python (`-I -B`), not the heavy TARS server.
- `~/Library/Application Support/Google/Chrome/NativeMessagingHosts/com.tars.chrome.json`
  (`0600`), with `name:'com.tars.chrome'`, `type:'stdio'`, launcher path and the exact
  allowed extension origin (no wildcard).
- Only with `--enable`, `~/.tars/chrome-native/enabled-v1` (`0600`, same-user regular
  file) containing exactly `native` plus LF. It is created only after installation
  succeeds. Existing markers must already be safe and exact; no repairs occur.

Existing directories/files reject unsafe ownership, permissions and symlinks;
unrelated files are not overwritten. Omit `--enable` to install without creating
opt-in; it does not remove existing opt-in. Owner opt-in and device consent are
separate. Restart the existing backend/Desktop after installation, not a competing
backend. Explicit `TARS_CHROME_PAIRING_UI=native` on the backend remains an alternative.
Persistent Python opt-in requires an established loopback-only single-user Mac
backend; Desktop requires a local Mac extension host, never remote/web/workspace
configuration. Do not enable native pairing for shared backends.

Remove `~/.tars/chrome-native/enabled-v1` to prevent future marker activation. This
neither stops an existing connection nor overrides explicit native process settings.
Stop/Forget in Chrome controls the live session/device grant; Chrome permissions
are removed separately. Uninstallation does not erase helper grants or TARS data.

## Consent and strict v3 wire contract

The worker uses bounded `chrome.runtime.sendNativeMessage('com.tars.chrome', request)`;
Chrome supplies its actual extension origin. Each invocation reads one message and
exits. Requests reject extra/duplicate fields:

- `{action:'status', deviceId, scope:'all-https', autoActions}` returns `{ok:true,authorized,backendUrl}`.
- `{action:'login', deviceId, scope:'all-https', autoActions}` returns `{ok:true,loginUrl,backendUrl}`.
- `{action:'connect', deviceId, scope:'all-https', autoActions}` retains the Mac dialog fallback.
- `{action:'poll', deviceId, scope:'all-https', autoActions}` requires a covering
  saved grant, never prompts, and returns a private code only for a pending owner.
- `{action:'forget', deviceId}` removes that identity's consent idempotently.

`deviceId` is 64 lowercase hexadecimal characters, `scope` exactly `all-https`,
`autoActions` a boolean. **Log in** normally opens a browser tab with a pure-HTML
Authorize form, not a Mac dialog. `login-<sha256(state)>.json` stores exactly
`{version:1,grantName,scope,autoActions,expiresAt}` (`0600`), never a raw device ID.
The native host computes `grantName` using the authenticated Chrome caller plus
NUL plus device ID. The server strictly validates the grant filename, scope,
boolean and expiry, consumes the nonce under the consent lock, and writes v3.
GET never consumes a challenge; POST requires local Host and same-origin browser
headers, rejects cross-site/iframe requests, and sends no-store/no-referrer,
frame-denial and restrictive CSP headers. States expire after two minutes; Forget
removes that grant's outstanding logins. Expired challenges are cleaned on login.
No nonce is written to backend access logs.

The fallback Mac dialog shows the extension ID,
**All HTTPS websites (default port 443, no credentials)**, and **Auto-run clicks,
typing, Enter and navigation without prompts: ALLOW / DO NOT ALLOW**. Sensitive
fields remain blocked; Forget removes consent. Cancel is the default.

Auto skips panel prompts for eligible actions, not `/authorize`, operator policy
or page checks. Ask requests Allow once with a 25-second deadline. New Connect
selects Auto. Downgrading to Ask saves immediately; upgrading to Auto calls native
Connect and confirms if the old grant does not cover it. A covering v3 grant needs
no repeated dialog. Declining leaves the existing grant unchanged.

The remembered file is `grant-<sha256(extensionId + NUL + deviceId)>.json` (`0600`)
in `~/.tars/chrome-native/` (`0700`):

```json
{"version":3,"scope":"all-https","autoActions":true}
```

`false` records Ask consent. Strictly validated v1 per-site and v2 fill-consent
records return no usable grant: fresh v3 confirmation is required, never silent
expansion. Chrome retires old device records and asks Log in again for 0.6.0.
No raw device ID, code or token is stored. Atomic writes and a bounded empty `0600`
consent lock coordinate invocations. The local OS user is the trust boundary, not
malicious software already running with that user's privileges.

Alongside Status/Login replies above, replies are `{ok:true}`,
`{ok:true,pairingCode:'<port>.<32lowerhex>'}` on Poll,
or `{ok:false,error:'fixed nonsecret message'}`. Framing is a native-endian 32-bit
length and UTF-8 JSON, maximum 16KB and five-second read deadline. Extra messages
are not processed. Codes/IDs are not logged, placed in argv or returned via tools.
The extension classifies known native errors without displaying raw private replies;
a forbidden extension error includes its actual ID and install command.

## Pending owner socket

The account home comes from the OS user database, not `HOME`. Owners publish only
while an explicit authorized pairing is pending:
`~/.tars/chrome-native/pending-<32lowerhex>.sock`, same-user private AF_UNIX socket.
The helper checks directory/socket identity and Darwin `getpeereid`; missing,
multiple, stale or unsafe sockets fail closed, without choosing/deleting sockets.

The helper sends exactly one bounded newline-delimited JSON line:

```json
{"scope":"all-https","autoActions":true}
```

The owner verifies its own pending session and exact scope/boolean, then returns
`{"pairingCode":"<port>.<32lowerhex>"}` or a nonsecret error, followed by LF.
The exchange has a three-second deadline and 16KB response limit. Native consent
is pinned to the pending code. Managed `/pair` accepts exactly
`{code,managedScope:'all-https',autoActions}`; legacy pairing remains `{code,origin}`.
Pairing conflict/authentication/shape failures preserve 409-before-403-before-400
ordering. Codes expire after two minutes and work once. Tokens remain ephemeral.

## Chat backend origin admission

TARS chat discovers `backend.json` (`0600`, `{version:1,url,pid}`) written during
lifespan by the trusted single-user Mac backend using its actual bound listener.
Missing installation directories are never created by server startup; unsafe
metadata is never repaired. Shutdown removes only its own unchanged record.
Status/Login check a live PID and exact `http://127.0.0.1:<port>` (1–65535), matching
Chrome host permissions. IPv6 listeners are formatted correctly in the record,
but Chrome does not support IPv6-only discovery. No stale fixed-port default is used. On macOS `server_auth.py` admits exact
installed extension origins from the native-host manifest above. It requires
same-user regular-file ownership, no symlinks, at most 16KB, correct host name and
valid `chrome-extension://[a-p]{32}/` entries. It does not create/modify files. Host
checks and API-key requirements remain in force; arbitrary extension IDs and
cross-site web origins stay blocked. Device consent is not API authentication.

## Delivery limits

No tests, lint, compilation, builds or CI checks were run per `AGENTS.md`.
Live macOS consent, Chrome worker lifecycle and end-to-end chat/pairing remain
runtime-unvalidated. See [extension setup](../../../chrome-extension/README.md)
and [privacy](../../../docs/chrome-privacy.md).
