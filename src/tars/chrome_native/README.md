# macOS Chrome native bootstrap (Chrome 0.4.0)

Source-only native host named **`com.tars.chrome`**. This package does not modify
Chrome, start a backend, switch the active backend, grant website permissions,
create owner sockets, or execute browser actions. Bridges and extension wiring
are separate work. No installation occurs on import.

## Explicit source installation (not run as part of implementation)

One-command setup for the current checkout and its existing `.venv`, from any
working directory (not executed here). Load **the same resolved folder** in Chrome:

```sh
PYTHONPATH=/Users/emrebayram/a-project/tars/src /Users/emrebayram/a-project/tars/.venv/bin/python -B -m tars.chrome_native.install --extension-dir /Users/emrebayram/a-project/tars/chrome-extension --enable
```

This requires the existing `.venv` interpreter; it does not create an environment
or install dependencies. `PYTHONPATH` selects this checkout for the installer.
For a store extension or a manifest containing a public `key`, replace
`--extension-dir ...` with the actual public 32-character lowercase `a`–`p` ID:

```sh
PYTHONPATH=/Users/emrebayram/a-project/tars/src /Users/emrebayram/a-project/tars/.venv/bin/python -B -m tars.chrome_native.install --extension-id "$PUBLIC_CHROME_EXTENSION_ID" --enable
```

`--extension-id` and `--extension-dir` are mutually exclusive. Omit `--enable`
for installation without creating persistent opt-in; an existing opt-in is not
removed by reinstallation without that flag.

The macOS unpacked ID is the first 16 bytes of SHA-256 of the resolved POSIX
filesystem path, with hexadecimal digits mapped from `0`–`f` to `a`–`p`, matching
[Chromium GenerateIdForPath](https://chromium.googlesource.com/chromium/src/+/refs/heads/main/components/crx_file/id_util.cc).
Moving the folder changes its ID. No Chrome profile or credential files are read.

The installer writes its own launcher and native-host manifest, and only with
explicit `--enable`, the persistent opt-in marker:

- `~/.tars/chrome-native/native-host` (`0700`), pointing to the installing Python
  interpreter and TARS source. Retain both paths. The launcher uses isolated
  Python (`-I -B`), ignores Python environment injection and suppresses stderr.
  Both interpreter and source paths are absolute; no `cd` or current working
  directory is needed. Each invocation runs only `tars.chrome_native`: its package
  initializer is empty and `tars/__init__.py` only configures an integer limit
  and defines the build constant. The helper imports standard-library modules
  and its own small modules, not the TARS application/server. A three-second
  extension poll therefore does not initialize the heavy application.
- `~/Library/Application Support/Google/Chrome/NativeMessagingHosts/com.tars.chrome.json`
  (`0600`): `name: "com.tars.chrome"`, `type: "stdio"`, an absolute launcher path,
  and exactly one `allowed_origins: ["chrome-extension://<extension-id>/"]`.

- `~/.tars/chrome-native/enabled-v1` (`0600`, regular single-link file owned by
  the current user): exactly seven bytes: ASCII `native` followed by LF.
  Created exclusively **after** launcher and manifest writes succeed, only with
  `--enable`. The parent is same-user exact `0700`; directory traversal and file
  reads reject symlinks. An existing marker is accepted only with exact contents,
  ownership and permissions; it is never overwritten, repaired or normalized.
  Failed installation does not create new opt-in; failure during marker writing
  can leave an invalid marker that must not be treated as enabled.

There are no wildcard extension grants. Existing directories are checked for
ownership, unsafe permissions and symlinks, not chmodded. Unrelated files are
not replaced; reinstallation recognizes this installer's marked launcher and
manifest. An error can leave an already-written owned launcher in place.
This is a source installer, not a signed app/PKG distributor.

## Disable persistent automatic bootstrap

Remove your opt-in marker (command provided, not run):

```sh
rm -- "$HOME/.tars/chrome-native/enabled-v1"
```

The local app must check this exact protected marker before publishing pending
owner sockets, including subsequent sessions. Marker removal prevents future
bootstrap publication; it does not revoke an already-paired bridge, uninstall the
host, or erase device consent. Disconnect in the extension/local app to stop a
live connection; use extension Forget to erase the remembered device grant.
Marker consumption and live socket shutdown belong to the separate bridge
integration. Re-enable with the explicit installer command above. The marker is
app bootstrap opt-in, not extension/device consent or a per-site grant: first-use
native confirmation and all existing scope/tool checks remain required.

## Extension request contract

Use `chrome.runtime.sendNativeMessage("com.tars.chrome", request)`, not a
long-lived native port. Chrome supplies the exact extension origin in argv.
The host processes one bounded message and exits; there is no background daemon.
The extension must have Chrome's `nativeMessaging` permission separately.

Every request is a strict JSON object, with no additional or duplicate fields:

- `{action:"connect", deviceId, scope:"all-https", allowFills}`: remember first consent
  using a native Mac confirmation. The confirmation shows the exact extension
  ID, **All HTTPS websites (default port 443, no credentials)** and the
  ordinary-fill scope; Cancel is the default.
  The device is a random per-profile **64 lowercase hexadecimal** ID generated
  and retained by the extension. Requests within the remembered scope need no
  new dialog. Enabling previously unapproved fills requires another confirmation,
  which replaces the grant with exactly the displayed scope; declining leaves
  the existing grant unchanged. This action never returns a pairing code.
- `{action:"poll", deviceId, scope:"all-https", allowFills}`: requires existing consent for
  this exact extension/device identity and the requested scope. No consent UI,
  owner startup, backend discovery or fallback. Returns a pairing code only
  from one currently pending, private same-user owner socket.
- `{action:"forget", deviceId}`: idempotently removes this identity's remembered
  grant. It does not stop an already-paired bridge or remove Chrome permissions;
  the extension must independently disconnect/revoke its live connection.

`scope` must be exactly `"all-https"`; `allowFills` must be a JSON boolean.
The extension requests Chrome's optional `https://*/*` permission directly on
Connect and independently enforces canonical credential-free default-port HTTPS
URLs. There is no origin allowlist. Connection trust does **not** waive Chrome
permissions, URL checks, sensitive-field restrictions, per-action
confirmation or TARS server/executor authorization. It does not share existing
tabs or select a different browser source.

Replies are exclusively `{ok:true}`, `{ok:true,pairingCode:"<port>.<32lowerhex>"}`
(on poll only), or `{ok:false,error:"fixed nonsecret message"}`. No pending owner
returns `{ok:true}` without a code. Multiple matching sockets, stale sockets,
unsafe files, unavailable UI, malformed messages or missing consent fail closed.
Chrome framing is one native-endian 32-bit byte length plus UTF-8 JSON;
requests are limited to 16 KiB and a five-second read deadline. Extra messages
are never processed. Pairing codes and raw device IDs are not logged, placed in
argv, persisted, or returned through TARS tools/API. The only code egress is the
private owner socket and native messaging response to Chrome.

## Pending owner contract (for the bridge implementers)

The OS account's home comes from the user database, not `HOME`. Both helper and
owners use `~/.tars/chrome-native` with **same-user ownership and exact `0700`**.
Owners explicitly opting into this bootstrap create only while pairing is
pending:

```text
~/.tars/chrome-native/pending-<32lowerhex>.sock
```

Use an AF_UNIX stream socket, owned by the same user, with no group/other
permission bits (e.g. `0600`). Remove the socket when pairing succeeds, expires
or is cancelled. Stale sockets are not deleted or silently skipped by the helper.
Never publish a global, persistent pairing endpoint. With multiple pending
sessions the helper refuses to auto-pick; resolve the ambiguity in the local app.

After checking the directory, socket identity and Darwin `getpeereid`, the helper
sends exactly one bounded newline-delimited UTF-8 JSON request:

```json
{"scope":"all-https","allowFills":false}
```

The owner reads one bounded line, checks that **its own** session is still pending
and explicitly authorized for this exact scope, then sends one bounded line:

```text
{"pairingCode":"<port>.<32lowerhex>"}\n
```

or `{ "error": "nonsecret message" }` followed by a newline. The helper does not
forward owner error text. The exchange has a three-second total deadline and a
16 KiB response limit (including newline). Codes retain the bridge's existing
one-time/expiry checks; only the owner can establish freshness. The helper does
not redeem the code. Keep it inside extension memory, then use the existing
loopback pairing protocol; do not print it or pass it into model-visible state.

Consent metadata consists only of `grant-<sha256(extensionId + NUL + deviceId)>.json`
(`0600`) containing `{"version":2,"scope":"all-https","allowFills":false}`
(or `true`), protected by an empty `0600` lock file. Version-1 records with
`origins` and `allowFills` are recognized but never cover v2 access: explicit
Connect requires fresh native confirmation. Legacy Chrome device records are
removed with a reconnect message rather than silently widened. Neither the raw device ID nor any pairing/session token
is stored. Atomic writes and a bounded consent lock coordinate native invocations.
The trust boundary is the local OS user, not protection against malicious code
already running with that user's privileges.

## Delivery limits

No browser, installation, tests, lint, compilation, build or CI checks were run.
The native dialog and end-to-end pairing still need explicitly authorized runtime
validation after the separate extension/owner integrations are available.
