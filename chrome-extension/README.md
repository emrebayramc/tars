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
3. Pin **TARS for Chrome**. In TARS, ask: *Connect to my tab using the Chrome
   extension and give me the pairing code. Wait for me to share it.*
4. On the intended HTTP(S) page, click the extension's toolbar icon. Paste the
   code and choose **Share this tab**. A code works once and expires after
   two minutes. Only enter codes from a TARS session you started.
5. Return to that session and ask, for example, *Read the shared tab and
   tell me which lots need review.* Leave the panel open. Use **Stop sharing**
   to end the connection.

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
