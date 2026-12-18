# TARS for Chrome

Share a single tab with a TARS terminal or desktop session. The extension
does not require remote debugging or permission to browse all sites.

## Install

1. Use a version of TARS that offers `browser_connect(source="extension")`.
   Restart the local backend after updating. For the terminal, run `tars serve`
   and `tars text --stream` **on the same computer as Chrome**. The desktop
   editor runs its bridge on the editor extension host.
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
   tell me which lots need review.* Leave the panel open. Use **Stop sharing**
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

## Boundaries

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

`browser_connect` starts a session-specific loopback listener. Enter the
one-time code in the panel; the ongoing channel token stays in memory.
`browser_tabs` and `browser_select_tab` expose only the handle `shared`.
Use `browser_snapshot`, `browser_scroll`, `browser_navigate`, `browser_click`
or `browser_type`. For click/type, pass exactly one CSS `selector` or exact
label `text`, with optional `snapshot`. Synthetic Enter is not a guarantee
of native form submission. No cross-origin navigation, `wait_for_url`, custom
scripts, network logs, console, screenshots or downloads in this mode.

The icons adapt the TARS mark from `tars-code/overlay/extensions/tars-chat/media/`.
