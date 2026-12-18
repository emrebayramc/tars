# TARS for Chrome

Share a single tab, or opt in to scoped TARS-created tabs, with a TARS terminal
or desktop session. No remote debugging, credential access or arbitrary script
commands. Managed mode requests optional site permissions only for human-entered
HTTPS origins; legacy sharing keeps using `activeTab`.

## Install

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
   tell me which lots need review.* Leave the panel open. Use **Stop connection**
   to end the connection.

## Private pairing UI

For **TARS Desktop**, use a local desktop extension host on Chrome's computer.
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

Use a connection owner (Python or Desktop) supporting the managed pairing contract
below. In the panel select **Manage TARS-created tabs**, type 1–8 distinct canonical
HTTPS origins, one per line (for example `https://example.com`, with no trailing
slash, path, wildcard, credentials or explicit port). Click **Connect approved
sites** to grant Chrome optional permissions during that gesture. There are no
suggested or automatically collected sites. The ongoing panel displays the exact
approved sites and **Stop connection**. Site grants may persist in Chrome settings;
stopping always discards the connection's handles and consent, not existing tabs.

The session initially has **zero tabs**. TARS can open and select only its own
directly created tabs. Ordinary tabs, site popups, moved and replacement tabs are
excluded. Changing the browser's active tab does not disconnect or change TARS's
selected handle. Only a normal, non-incognito session window is supported.

Approved-origin open/navigation, read and scroll do not need repeated panel approval.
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
reading anything. Unapproved redirects block that tab without returning its URL,
title or contents; list handles or open another approved tab to continue. Redirects
are not prevented at the network layer. Navigation outcomes are not asserted.
Closing the panel, Stop, permission loss, window loss, connection expiry or an
uncertain dispatched action ends the connection. Snapshot failures during navigation
remain command-local while the window and site permissions are valid; no page data
is returned from a failed scope check. Unknown write outcomes are never retried.
Stopping cannot undo an already dispatched action. TARS operator policy remains
binding; panel consent is not a waiver of server/tool authorization.

Chrome's optional host patterns are broader than exact web origins (and do not
express port restrictions). The session independently enforces default-port HTTPS
origins; an existing Chrome grant never adds a site to a connection. The manifest
contains `optional_host_permissions: ["https://*/*"]` to permit site-specific runtime
requests, not a mandatory all-sites grant. No cookies, debugger or broad `tabs`
permission is added. Store listing and privacy disclosures must describe scoped
automation, optional permissions and page data sent to TARS/model providers; Store
approval is not guaranteed. All execution code is bundled, not downloaded.

## Legacy boundaries

The session can read visible text and control labels, scroll, and request
clicks, typing or navigation on the shared origin. The panel shows the
resolved action for **Allow once** or **Decline**. Approval expires after
25 seconds. Page or target changes invalidate a pending approval. Dynamic
pages can reject an action even if they look unchanged. A website can still
redirect or open a new window; no new tab or origin is shared automatically.

The extension uses `activeTab`, `scripting`, `sidePanel` and a loopback host
permission. It does not request cookies, debugger, downloads, screenshots or
access to every site. Passwords and other sensitive fields are not supported.
Filtering is not a guarantee of privacy: visible text can reach your model
provider and be saved in TARS history. Do not share confidential pages.

Closing the panel, switching tabs in that window, moving the tab, changing
origin, declining an action or losing the connection ends sharing. Switching
apps to talk to TARS is fine. Idle shares expire after ten minutes. Stopping
cannot undo an action that was already dispatched. After a lost connection,
check the page before requesting another action.

## Integration

The existing commands and version protocol are unchanged. Pairing uses the existing
`{code, origin}` body; managed mode additionally sends `managedOrigins` (1–8 exact
canonical default-port HTTPS origins, with `origin` equal to the first) and a boolean
`allowFills`. Managed mode requires a reply `{token, managed: true}` before polling
or creating tabs; an incompatible response is revoked, never downgraded to legacy.
Legacy pairing still sends `{code, origin}` and accepts `{token}` only.

Managed commands:

- `browser_navigate({url, tab_id: "new"})` opens a new tab and selects it. Handles
  increase monotonically (`managed-1`, `managed-2`, …) within that connection.
- `browser_navigate({url})` navigates the selected managed tab to an approved origin.
  Any other navigation `tab_id` is rejected; select first instead.
- `browser_select_tab({tab_id: "managed-1"})` selects/activates a registered in-scope
  tab. `browser_tabs({})` lists only registered handles, approved origins and selected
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
