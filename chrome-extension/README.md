# TARS for Chrome 0.6.0

A minimal chat side panel for the local TARS backend, with resilient, worker-owned
browser automation. No remote debugging, credential access or arbitrary scripts.

## Setup on this Mac

Load `chrome-extension/` unpacked in Chrome 120+ (required for half-minute alarms) (or install the distributed
extension). Install the separate source native host for the extension's actual ID:

```sh
python -B -m tars.chrome_native.install --extension-dir /absolute/path/to/tars/chrome-extension --enable
```

Use the Python environment with TARS installed. Load that exact resolved folder:
moving an unkeyed unpacked folder changes its ID. For a zip, choose the exact
nested folder containing `manifest.json` in both Chrome and the installer. For a store/keyed extension use
`--extension-id <actual-public-extension-id>` instead. Installation is per-user,
without `sudo`; retain the installing interpreter and source checkout.
See [native host setup](../src/tars/chrome_native/README.md).

`--enable` persists native-owner opt-in in `~/.tars/chrome-native/enabled-v1`.
It does not grant device consent. Restart the existing local backend or Desktop
after setup; do not start a competing backend or change your active backend.
Explicit `TARS_CHROME_PAIRING_UI=native` on the backend remains an alternative.
Persistent Python opt-in requires an established loopback-only, single-user Mac
backend; Desktop requires a local Mac extension host. Do not enable on shared servers.

## Chat

The logged-out panel shows only the TARS mark and **Log in**. Click it to grant
HTTPS permission and open a normal browser tab, then click **Authorize** there.
The tab has no JavaScript. Approval is single-use and expires after two minutes;
Cancel returns to Log in. No Mac dialog or manual port configuration is needed.

The running single-user loopback Mac backend publishes its actual listener URL
in private `backend.json` after native-host installation; restart the existing
backend after installing. Discovery does not start a backend or scan ports.
Chrome accepts only `http://127.0.0.1:<port>` (1–65535); an IPv6-only listener is
not covered by its host permissions. Use the existing backend's IPv4 loopback binding.

Chat always opens blank; History alone fetches the recent-session list and a
clicked session. New chat is blank too. The server chooses its default model
unless you explicitly choose one in Settings → Advanced. That drawer also holds
the optional backend URL override (blank restores discovery), panel-only API key,
Auto-run control and manual pairing. Log out removes consent and pending logins.

On macOS, `server_auth.py` admits exactly the installed extension origins from
`~/Library/Application Support/Google/Chrome/NativeMessagingHosts/com.tars.chrome.json`.
The read is bounded to 16KB, rejects symlinks, and requires same-user regular-file
ownership and valid extension IDs. It never creates or repairs files. Host checks
and required API-key authentication remain enforced; arbitrary extension IDs and
cross-site web origins are not admitted. Key-protected backends still need their
configured API key; enter it in Settings (panel memory only, re-enter after closing).
Native browser consent is not API authentication.

## Connect, Auto and Ask

Click **Log in**. That click requests optional `https://*/*` permission directly,
then the browser consent page shows **All HTTPS websites**, the Auto-run choice
and the sensitive-field restriction. New login defaults
to **Auto**: clicks, typing, Enter, navigation and managed tab selection do not
need repeated panel popups. **Ask** shows a compact Allow once / Decline card,
with a 25-second deadline; without an open panel, it declines on timeout.

Auto never bypasses server `/authorize`, operator policy, or `page.js` checks on
prepare and execute. Password/card/OTP/token/file/hidden/private fields stay
blocked. Typing emits input/change events and may autosave or trigger site actions;
Enter is synthetic, not a guarantee of native form submission. Link/form target,
origin and credential-free default-port HTTPS restrictions remain in force.
Downgrading Auto to Ask saves immediately. Upgrading Ask to Auto requires native
Connect confirmation when the remembered grant does not cover it.

The worker—not the panel—owns device polling and the active session. Closing or
switching side panels only detaches UI subscribers: automation continues. A
`tars-poll` alarm every 0.5 minutes wakes polling, alongside sequential in-worker
polling. New panels receive current status and any pending approval. Stop, Forget,
permission loss, window loss, server expiry or transport failure ends the session.
No write with an unknown outcome is replayed.

**Stop** durably disables reconnect and stops the session. **Resume** uses only
saved consent and existing permissions, without prompting. **Forget** stops first,
removes the host grant, then local device settings; on failure it retains the
identity disabled for an explicit retry. Neither closes tabs, undoes actions,
deletes sent data or removes Chrome site permissions. Remove site permissions in
Chrome extension settings separately.

## Managed scope and storage

Each connection starts with zero tabs and controls only tabs directly created by
TARS in a normal, non-incognito window. Existing tabs, popups, moved/replaced tabs
and tabs from old sessions are not reclaimed. Switching Chrome's active tab does
not change the selected managed handle. Out-of-scope redirects block page access,
not network traffic; blocked handles expose no URL, title or contents.

Chrome stores only `{deviceId, scope:'all-https', autoActions, consent:true, enabled}`
in trusted-context local storage, plus chat backend settings. Codes, tokens, tab
IDs and handles stay ephemeral. Old per-site and old fill-consent device records
are strictly recognized and retired; Log in again for 0.6.0. Native v1/v2 grants
never cover v3 consent and require fresh confirmation. The v3 host grant is
`{"version":3,"scope":"all-https","autoActions":true}` (or `false`), stored under
`~/.tars/chrome-native/grant-<sha256(extensionId + NUL + deviceId)>.json` (`0600`).
The local OS user is the trust boundary, not malicious same-user software.

## Wire contract

The worker uses bounded `sendNativeMessage('com.tars.chrome', request)` calls:

- `{action:'status', deviceId, scope:'all-https', autoActions}` returns `{ok:true, authorized, backendUrl}`.
- `{action:'login', deviceId, scope:'all-https', autoActions}` returns `{ok:true, loginUrl, backendUrl}`.
- `{action:'connect', deviceId, scope:'all-https', autoActions}` keeps native consent as an Advanced fallback.
- `{action:'poll', deviceId, scope:'all-https', autoActions}` returns `{ok:true, pairingCode?}`.
- `{action:'forget', deviceId}` removes consent.

Pending owner sockets accept exactly `{scope:'all-https', autoActions}`. Managed
`/pair` accepts exactly `{code, managedScope:'all-https', autoActions}` and requires
`{token, managed:true}`; incompatible replies are revoked, not downgraded.
Commands remain `{id,name,args}`. `/authorize` sends `{token,id}` before every
click/type/navigation/managed-selection action; `/result` sends `{token,id,ok,text}`.
Action IDs are never replayed. Owners retain two-minute pairing expiry, ten-minute
idle expiry and forty-second polling-liveness limits.

## Manual single-tab pairing

Expand Manual single-tab pairing in the menu. Request
`browser_connect(source='extension')` from the same local terminal or Desktop
session, read its one-time code only in the private local UI, and enter it on the
intended HTTP(S) tab. Legacy `/pair` remains exactly `{code,origin}` with `{token}`.
Manual pairing disables managed reconnect without erasing consent. Only that tab
and original origin are shared; click/type/navigation require Allow once. Tab
switching, tab loss/movement, origin change or connection loss ends legacy sharing;
closing the panel does not. Choose Stop explicitly to end it.

Visible page text, prompts and action results can reach TARS/model providers and
remain in session history. Filtering is not a secrecy guarantee. Review the
[privacy policy](../docs/chrome-privacy.md). Execution code is bundled; no cookies,
debugger, downloads, broad tabs or browsing-history permission is requested.

## Delivery limits

No tests, builds, lint or CI checks were run per `AGENTS.md`. Live Chrome, macOS
consent, worker suspension/restart and chat integration remain runtime-unvalidated.
