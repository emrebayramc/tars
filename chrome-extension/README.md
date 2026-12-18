# TARS for Chrome

Connect to TARS on this Mac once, then let new TARS terminal or Desktop sessions
connect privately to scoped TARS-created tabs. Manual single-tab pairing remains
available as a secondary option. No remote debugging, credential access or arbitrary
script commands. Optional all-HTTPS access is requested only on the Connect click.

## One-click Mac connection (0.4.0)

Install the extension in Chrome 116+ (load `chrome-extension/` unpacked from
`chrome://extensions`, or use the distributed extension) and install the separate
TARS Mac native messaging host **`com.tars.chrome`**. Its Chrome native-host manifest
must allow this extension’s actual ID. The host lives in `src/tars/chrome_native/`;
this extension folder does not install it. Use the Python environment with this TARS
source installed, and load the same resolved unpacked folder in Chrome:

```sh
python -B -m tars.chrome_native.install --extension-dir /absolute/path/to/tars/chrome-extension --enable
```

For a store/keyed extension, use `--extension-id <actual-public-extension-id>` instead.
Moving an unkeyed unpacked folder changes its ID. Installation is per-user, without
`sudo`: it writes `~/.tars/chrome-native/native-host` (`0700`) and
`~/Library/Application Support/Google/Chrome/NativeMessagingHosts/com.tars.chrome.json`
(`0600`) allowing exactly that extension ID. Retain the installing Python interpreter
and source paths. This is a source installer, not a signed app/PKG distribution.

**`--enable`** explicitly persists native pairing opt-in after successful host
installation as `~/.tars/chrome-native/enabled-v1` (`0600`, exactly seven bytes:
`native` followed by a newline). Existing markers must already have safe ownership,
permissions and exact contents; they are not overwritten or repaired. Omit the flag
to install without creating opt-in; this does not remove an existing marker.
Installation and owner opt-in are separate from device/site pairing consent.
Restart the local backend or Desktop after setup. Explicit process launch with
`TARS_CHROME_PAIRING_UI=native` remains an alternative to the marker.
For terminal streaming, set this on the backend, not the streaming client:

```sh
TARS_CHROME_PAIRING_UI=native tars serve
# In another terminal, using that same backend:
tars text --stream
```

Restart the existing backend with the setting; preserve its configured port, URL
and session rather than starting a competing backend. Persistent opt-in is admitted
by Python only for an established loopback-only, single-user Mac backend; it does
not activate on shared/multi-user or publicly bound servers or an unbound in-process
client. Explicit process settings override the marker, including manual UI modes.
Use explicit native mode only for a trusted local single-user owner. Desktop reads
local process state or the private marker only on a local Mac Desktop extension host,
not remote/web hosts or workspace settings. Launch/restart Desktop with the environment
setting if using that alternative. No path switches the active backend/browser source.
Without the host, Connect shows an actionable error; there is no code-printing fallback.

1. Open the TARS side panel. Optionally consent to ordinary labelled fills;
   the warning explains autosave risks. There is no origin allowlist.
2. Click **Connect to TARS on this Mac**. The click requests Chrome's optional
   `https://*/*` permission, then the native Mac dialog shows the extension ID,
   **All HTTPS websites (default port 443, no credentials)** and fill consent.
   Cancel is the default; no user-entered pairing code is needed. A remembered
   version-2 grant covering the fill choice needs no new dialog. Enabling fills
   requires fresh confirmation. Old per-site Chrome records are removed with a
   reconnect message; version-1 native grants require fresh confirmation, never
   silent expansion.
3. Request an extension browser connection from a TARS session on this Mac. While
   the panel is open, it polls for a pending session and performs managed `/pair`
   privately. Routine operations use the existing scoped managed contract below.
4. Leave the panel open for automation. Closing it ends the live connection, not
   the saved reconnect preference. Reopening, including after Chrome restart,
   resumes polling if enabled. Nothing runs or opens the panel while it is closed.

**Stop connection and reconnect** disables reconnect durably and aborts the live
session. **Resume** reuses only saved HTTPS/fill consent and never grants permissions or
requests native confirmation. To change fill consent or restore permissions,
Stop and explicitly Connect again. **Forget device** disables reconnect, stops the
session, asks the host to remove the grant, then removes local device settings.
If Forget fails, the identity remains with reconnect disabled so you can retry.
Chrome site permissions remain until removed in extension settings.

Only a random 64-character lowercase hexadecimal device ID, `scope: "all-https"`, fill
consent, consent flag and enabled preference are saved in `chrome.storage.local`;
access is restricted to trusted extension contexts before reading/writing. No codes,
tokens, tab IDs or handles are saved. Every new connection starts with zero tabs;
previously created tabs become ordinary tabs and are never reclaimed. Site permissions
are checked before every pending-session poll and again before pairing. Permission
loss never causes a grant request. Native polling is sequential, normally every
3 seconds, backing off to 30 seconds after errors; it skips existing live sessions.
Permission loss ends a live managed session and prevents pairing without prompting;
restore grants only through explicit Connect, not Resume or background polling.
Late replies after Stop/Forget/panel closure cannot pair. Forget waits behind any
already-dispatched native Connect; Stop persists without waiting for that native call.
Unknown browser write outcomes remain unreplayed even when a fresh session connects.
Only one TARS side panel per profile owns device enrollment/polling at a time; close
that panel before opening a connection in another window.

### Local trust and helper storage

The helper processes one bounded native message and exits; it is not a daemon. It
never starts/discovers a backend, scans ports, opens the panel, grants site permissions
or executes browser actions. It accepts scoped Poll only under a remembered grant,
then checks the private same-user pending socket and Darwin peer identity. No pending
session means no code; multiple pending sockets or stale/unsafe sockets fail closed
rather than selecting a session. Resolve competing pending requests in the local app.
Each TARS session still needs an explicit authorized extension connection request.

Under `~/.tars/chrome-native/` (`0700`), the helper stores
`grant-<sha256(extensionId + NUL + deviceId)>.json` (`0600`) containing
`{"version":2,"scope":"all-https","allowFills":false}` (or `true`), plus an empty `consent.lock` (`0600`). It does not store raw device
IDs, pairing codes or channel tokens. Owners publish random `pending-*.sock` sockets
only while pairing is pending; the socket name contains no code. Existing ownership,
permissions and symlinks are checked, not silently repaired. Trust is the local OS
user: this is not isolation from malicious software already running as that user.
Native confirmation metadata travels on stdin, not in process arguments.

The marker, remembered device grant and Chrome site permissions are separate controls.
Removing `enabled-v1` prevents future marker-based owner activation, not an already
running connection or explicit `TARS_CHROME_PAIRING_UI=native` override. Stop/Forget
in Chrome handles the live session/reconnect preference; remove Chrome site grants
separately. Uninstalling the extension does not itself erase helper grant files or
TARS/provider records.

### Native host contract

The trusted panel calls `chrome.runtime.sendNativeMessage("com.tars.chrome", request)`:

- `{action:"connect", deviceId, scope:"all-https", allowFills}` enrolls or explicitly confirms.
- `{action:"poll", deviceId, scope:"all-https", allowFills}` returns `{ok:true, pairingCode?}`;
  the host supplies a code only for a pending session covered by the device grant.
- `{action:"forget", deviceId}` removes the grant.

Connect/Forget return `{ok:true}`; failures return `{ok:false,error:string}`.
The host must enforce grants and make Poll noninteractive; automatic paths never
call Connect. Raw host replies/errors are not shown or logged. `pairingCode` stays
only in memory, is parsed with the existing version protocol and used for the existing
managed handshake requiring `managed:true`; it is never printed, logged or persisted.
No new browser command or HTTP endpoint is introduced.

## Manual single-tab install and pairing (secondary)

1. Use a version of TARS that offers `browser_connect(source="extension")`.
   Restart the local backend after updating. For the terminal, run `tars serve`
   and `tars text --stream` **on the same computer as Chrome**. The desktop
   editor runs its bridge on the editor extension host; restart Desktop after updating
   it, and reload the unpacked Chrome extension after updating extension files.
2. Extract the extension ZIP, or use `chrome-extension/` from this checkout.
   In Chrome 116 or later, open `chrome://extensions`, enable **Developer mode**,
   choose **Load unpacked** and select the folder containing `manifest.json`.
3. Pin **TARS for Chrome**. Configure private local display as below. In TARS,
   ask: *Connect to my tab using the Chrome extension. Wait for me to share it.*
   Approve the TARS tool request if prompted; UI opt-in is not tool approval.
4. Read the one-time code only in the local human UI, never in chat. On the
   intended HTTP(S) page, click the extension's toolbar icon, enter the code
   and choose **Share this tab**. A code works once and expires two minutes
   after the pairing request. Only enter codes from a TARS session you started.
5. Return to that session and ask, for example, *Read the shared tab and
   tell me which lots need review.* Leave the panel open. Use **Stop connection and reconnect**
   to end the connection and disable reconnect. Manual pairing itself disables
   automatic managed reconnect; it does not erase remembered grants or site permissions.

## Private pairing UI

For **manual TARS Desktop pairing**, use a local desktop extension host on Chrome's
computer and a non-native launch setting (for example `TARS_CHROME_PAIRING_UI=mac-dialog`)
to override persistent native opt-in.
The authorized connection request opens a host-native **TARS private Chrome
pairing** modal, outside chat. After entering the code in Chrome, click **Done**;
**Cancel pairing** (or dismissing the modal before pairing) stops the listener.
An expired modal may remain visible until dismissed, but its code no longer works.
Remote extension hosts and web editor hosts fail closed. Desktop owns this live
connection: resuming the conversation from `tars text` does not transfer pairing.

For **streaming terminal on Mac**, explicitly opt in on the **backend process**:

```sh
TARS_CHROME_PAIRING_UI=mac-dialog tars serve
# In another terminal, using that backend:
tars text --stream
```

Keep your existing server port/URL and session selection. For example, if the
backend is already configured for port 8791, launch the client with
`TARS_SERVER_URL=http://127.0.0.1:8791 tars text --stream --session <session-id>`.
Do not launch a second backend on an occupied port; restart the existing backend
with the environment setting. No new client flags or streaming protocol are needed.
The backend must run under the local Mac human's graphical login on Chrome's
computer. The native dialog receives the code through stdin, not process arguments,
files or clipboard. This works even when the streaming client has no interactive
console. **Done** dismisses the display without stopping pending pairing; cancellation
or display failure ends pairing. The dialog closes when pairing ends or succeeds.

For an **interactive backend terminal**, opt in with
`TARS_CHROME_PAIRING_UI=terminal tars serve`. Both backend stdin and stdout must be
terminals. The code appears only on `/dev/tty` in an alternate screen, cleared when
pairing succeeds or ends. Use only an unrecorded, private terminal: terminal recording
or screen capture is outside TARS's control. Do not use this mode on a shared backend.
Without a supported opt-in/local UI, pairing fails closed with non-secret instructions;
it never falls back to printing the code. These settings authorize local display,
not browser actions. Normal TARS tool approval and Chrome panel approval still apply.

Codes and ongoing tokens remain transient in the connection owner; codes are not
returned in tools, streamed to the client, saved in TARS history, or logged by TARS.
OS UI, accessibility tools and human screen recording are outside this guarantee.
The extension uses a temporary loopback port embedded in the code, not backend
ports 8787 or 8791. Keep browser work in the same client/session that paired it.

## Managed mode

Use a native-enabled connection owner (Python or Desktop) supporting the managed
pairing contract below. Connect grants all standard HTTPS websites: canonical,
credential-free URLs on default port 443. The panel requests
`chrome.permissions.request({origins:["https://*/*"]})` directly on the Connect
click, using `optional_host_permissions: ["https://*/*"]`. The panel displays
**All HTTPS websites** and Stop. Stopping discards live handles, not tabs;
consent persists only for explicit Resume or enabled reconnect.

The session initially has **zero tabs**. TARS can open and select only its own
directly created tabs. Ordinary tabs, site popups, moved and replacement tabs are
excluded. Changing the browser's active tab does not disconnect or change TARS's
selected handle. Only a normal, non-incognito session window is supported.

HTTPS open/navigation, read and scroll do not need repeated panel approval.
Optionally enable **Allow ordinary, labelled text fills without a prompt**: this
applies only after the existing visible-target, field and page checks succeed.
Leave it unchecked to require **Allow once** for every otherwise permitted fill;
unchecked does not disable ordinary typing or permit silent fills.
Fills emit input/change events and can autosave or cause site actions; opt in only
for trusted sites. Unlabelled/uncertain fills, Enter and every click still require
**Allow once**. Sensitive, hidden, specialized and credential fields remain blocked.
Link/form target checks remain same-origin and disallow new windows/downloads.

Before every page operation, the selected tab's current and pending URL must be
in scope and stable. The isolated page function checks its actual origin before
reading anything. Non-HTTPS, non-default-port or credential-bearing redirects
block that tab without returning its URL, title or contents; list handles or open
another HTTPS tab to continue. Redirects
are not prevented at the network layer. Navigation outcomes are not asserted.
Closing the panel, Stop, permission loss, window loss, connection expiry or an
uncertain dispatched action ends the connection. Snapshot failures during navigation
remain command-local while the window and site permissions are valid; no page data
is returned from a failed scope check. Unknown write outcomes are never retried.
Stopping cannot undo an already dispatched action. TARS operator policy remains
binding; panel consent is not a waiver of server/tool authorization.

Chrome's host patterns do not express port restrictions. The session independently
enforces credential-free default-port HTTPS URLs. The manifest keeps
`optional_host_permissions: ["https://*/*"]`; all-HTTPS access is optional at install
and requested only on Connect, not automatically on load or Resume. No cookies, debugger or broad `tabs`
permission is added. Store listing and privacy disclosures must describe scoped
automation, optional permissions and page data sent to TARS/model providers; Store
approval is not guaranteed. The listing/privacy policy must also disclose locally
stored device consent and the separately installed Mac native host, justify `storage`
and `nativeMessaging`, and explain Stop versus closing the panel. All execution code
is bundled, not downloaded.

## Legacy boundaries

The session can read visible text and control labels, scroll, and request
clicks, typing or navigation on the shared origin. The panel shows the
resolved action for **Allow once** or **Decline**. Approval expires after
25 seconds. Page or target changes invalidate a pending approval. Dynamic
pages can reject an action even if they look unchanged. A website can still
redirect or open a new window; no new tab or origin is shared automatically.

The extension uses `activeTab`, `scripting`, `sidePanel`, `storage`, `nativeMessaging`
and a loopback host permission. Storage/native messaging support the local device
connection, not website credential access. It does not request cookies, debugger, downloads, screenshots or
additional site access for manual sharing. All-HTTPS access is requested only
for managed Connect. Passwords and other sensitive fields are not supported.
Filtering is not a guarantee of privacy: visible text can reach your model
provider and be saved in TARS history. Do not share confidential pages.

Closing the panel, switching tabs in that window, moving the tab, changing
origin, declining an action or losing the connection ends sharing. Switching
apps to talk to TARS is fine. Idle shares expire after ten minutes. Stopping
cannot undo an action that was already dispatched. After a lost connection,
check the page before requesting another action.

## Integration

The existing commands and version protocol are unchanged. Managed pairing sends
exactly `{code, managedScope:"all-https", allowFills}` with boolean fill consent
and no fake origin. Managed mode requires a reply `{token, managed: true}` before polling
or creating tabs; an incompatible response is revoked, never downgraded to legacy.
Legacy pairing still sends `{code, origin}` and accepts `{token}` only.

Managed commands:

- `browser_navigate({url, tab_id: "new"})` opens a new tab and selects it. Handles
  increase monotonically (`managed-1`, `managed-2`, …) within that connection.
- `browser_navigate({url})` navigates the selected managed tab to a standard HTTPS URL.
  Any other navigation `tab_id` is rejected; select first instead.
- `browser_select_tab({tab_id: "managed-1"})` selects/activates a registered in-scope
  tab. `browser_tabs({})` lists only registered handles, HTTPS origins and selected
  state (`active`); inaccessible/redirected handles have `blocked: true`, no site data.
- `browser_snapshot`, `browser_scroll`, `browser_click` and `browser_type` act only
  on the selected managed tab and retain existing argument and field restrictions.

Commands remain `{id, name, args}`. Existing `/authorize` sends `{token, id}` and
expects `{}`. It runs before managed open/navigation/selection and after target
preparation before any click/fill execution, including opted-in fills. The final
bound tab/target checks run again after authorization. `/result` remains
`{token, id, ok, text}` with an empty reply. IDs are never replayed; expiry, polling,
response limits and stop protocol are retained. Both connection owners expire after
40 seconds without polling (measured from pairing or the latest accepted poll's
start/completion), independently of the ten-minute activity deadline. A disconnected
outstanding poll ends the connection. No new wire command is introduced.

Extension click/type results acknowledge dispatch, not page messages, validation or
final navigation. Only `snapshot: true` requests a best-effort follow-up snapshot;
URL changes do not trigger one automatically. Scroll returns only an acknowledgment.
Use `browser_snapshot` separately for later page observations, never replay a write
to obtain a missing snapshot.

### Legacy integration

`browser_connect` starts a session-specific loopback listener. Enter the
one-time code in the panel; the ongoing channel token stays in memory.
`browser_tabs` and `browser_select_tab` expose only the handle `shared`.
Use `browser_snapshot`, `browser_scroll`, `browser_navigate`, `browser_click`
or `browser_type`. For click/type, pass exactly one CSS `selector` or exact
label `text`, with optional `snapshot`. Synthetic Enter is not a guarantee
of native form submission. No cross-origin navigation, `wait_for_url`, custom
scripts, network logs, console, screenshots or downloads in this mode.

The icons adapt the TARS mark from `tars-code/overlay/extensions/tars-chat/media/`.
