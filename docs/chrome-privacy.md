# Mini-TARS for Chrome Privacy Policy

**Version:** 0.6.0  
**Effective date:** December 18, 2026

Mini-TARS connects Chrome to a local TARS backend or Desktop bridge without remote
debugging. The side panel now supports chat, session history and model selection.
Local browser connectivity does **not** mean all processing stays on your Mac.

## What you choose to share

Each TARS session must explicitly request an authorized extension connection.
**Log in** requests optional `https://*/*` permission directly on your click.
The separately installed Mac host discovers the running local backend and opens
an ordinary browser tab to confirm **All HTTPS websites**, Auto-run choice and
sensitive-field restrictions. The pure-HTML form has no JavaScript; closing it
without Authorize cancels. Approval is single-use with a two-minute deadline.
The native dialog remains only an Advanced fallback. Only connect to sessions you started.

Managed sessions start with zero tabs and control only tabs directly created by
TARS in a normal non-incognito window. Existing tabs, popups and moved/replaced
tabs are excluded. Active-tab switching does not change TARS's selected handle.
Out-of-scope redirects block access to that handle without exposing its URL,
title or contents; this does not prevent network redirects or website requests.
Only top-level pages are accessed; embedded frames are not shared.

Manual single-tab pairing remains available in the menu. Enter a private code
from the same local TARS session on the intended HTTP(S) page, never in chat.
Only that tab and original origin are shared; click/type/navigation use Allow once.
Tab switching, movement, origin change or loss ends legacy sharing.

## Auto, Ask and sensitive fields

New Connect defaults to **Auto**. Eligible clicks, typing, Enter, navigation and
managed tab selection run without per-action panel prompts. **Ask** displays a
compact action/target/site approval with Allow once and Decline. It expires after
25 seconds; without a panel it declines on timeout. Switching Auto to Ask saves
immediately. Switching Ask to Auto requires native confirmation when the existing
grant does not cover it. Approval never makes a blocked field eligible.

Every applicable action still requires the owner's `/authorize` and normal TARS
tool/operator policy. Page checks run both before and during execution. Password,
card, OTP, token, file, hidden and private fields remain blocked. Origin, HTTPS,
visible-target and link/form restrictions remain in force. Snapshots omit existing
input/editable-field values, but visible text can still contain secrets.

Typing emits input/change events. Websites may autosave, read typed text or trigger
actions even without Enter. Synthetic Enter does not guarantee native submission.
Stop cannot undo a dispatched action. Unknown write outcomes are never replayed;
check the website before requesting another action after interruption. Filtering
is **not** a general redaction or secrecy guarantee; avoid confidential pages and
secrets in prompts, action arguments or destination URLs.

## Worker-owned connection and controls

The extension worker owns device polling and live sessions. Closing or switching
side panels only detaches the UI; it does not stop automation. Reconnect polling
uses sequential timers and a `tars-poll` alarm every 0.5 minutes. New panels receive
current state and pending Ask approvals. Stop, Forget, permission loss, window loss,
server expiry or transport failure ends the live connection. Idle sessions expire
after ten minutes; owners expire after forty seconds without polling.

**Stop** disables saved reconnect immediately and stops the session. **Resume**
uses only saved consent and existing permissions; it never requests new permission.
**Forget** disables reconnect, stops the session, waits behind dispatched native
Connect, removes the host grant, then clears local device settings. If it fails,
the identity remains disabled for an explicit retry. Manual pairing disables
managed reconnect but does not erase consent. These controls do not close tabs,
undo actions, erase sent data or remove Chrome website permissions; remove website
permissions in extension settings separately. Disabling/removing the extension
also stops its connection.

## Local storage and installed-origin trust

Chrome stores a random per-profile 64-character hexadecimal device ID,
`scope:'all-https'`, `autoActions`, consent flag and enabled preference in trusted
extension-context storage. It also stores the selected loopback backend URL.
The panel opens a fresh blank chat; it requests previous sessions only when you
open History. Optional model selection and backend URL overrides are in Advanced.
An optional backend API key stays in this panel's memory, is sent only to the
configured loopback backend, and must be re-entered after closing the panel.
Codes, tokens, tab IDs and handles are not persisted. Chat history belongs to the
backend; live panel UI is discarded on close.

The helper stores `{"version":3,"scope":"all-https","autoActions":true}` (or
`false`) in `~/.tars/chrome-native/grant-<sha256(extensionId + NUL + deviceId)>.json`
(`0600`) with a bounded consent lock in a same-user `0700` directory. No raw device
ID, pairing code or channel token is stored. Strictly validated old v1/v2 grants
require fresh v3 confirmation; old Chrome per-site/fill records are retired rather
than silently widened. Pending sockets exist only while pairing and have random
names without codes. The helper checks same-user socket identity and Darwin peer
identity; missing, multiple, stale or unsafe sockets fail closed.

The source installer registers `com.tars.chrome` for the actual extension ID, not
a wildcard, in `~/Library/Application Support/Google/Chrome/NativeMessagingHosts/com.tars.chrome.json`.
On macOS the backend admits only exact installed extension origins read from that
manifest (same-user regular file, no symlinks, maximum 16KB, valid extension IDs).
It neither creates nor repairs the file. Host restrictions and required API keys
remain enforced; arbitrary Chrome IDs and cross-site web origins are not admitted.
The chat URL is restricted to `http://127.0.0.1:<port>` (1–65535). Native consent
is not API-key authentication; key-protected backends still require their key.

Installer `--enable` separately saves owner opt-in in `~/.tars/chrome-native/enabled-v1`.
Removing it prevents future marker-based activation, not a running connection or
explicit `TARS_CHROME_PAIRING_UI=native` override. The helper runs for one message.
The trusted single-user loopback Mac backend publishes private `backend.json`
with its listener URL and PID; the helper reads that record, never scans ports
or starts a backend. Private login challenges contain only version, hashed grant
filename, scope, Auto-run boolean and expiry, never a raw device ID. Nonces are
not logged; metadata reads reject symlinks and unsafe ownership/permissions.
Shutdown removes only that process's unchanged backend record. The helper does
not perform browser actions. The
trust boundary is your OS user, not malicious software running as that user.

## Data sent to TARS and providers

Chat prompts, selected models, history requests, bounded visible page text,
control labels/selectors, supplied action arguments, results and errors reach the
local TARS backend. Backend records and configured model providers may receive
and retain them. Destination URLs can contain full paths/query strings. Managed
inventory contains only registered handles and allowed origins or blocked markers;
the extension does not send a browsing-history list. Desktop bridge results can
be forwarded to its configured backend, including a remote backend.

Pairing codes and tokens stay in live memory, never chat/history/logs. Manual codes
appear only in the owner's private human UI; native codes pass through the private
socket and native response. OS UI, accessibility tools and human screen/terminal
recording are outside these guarantees. Pairing codes expire after two minutes
and work once. No arbitrary script, cookie/credential-reading or screenshot feature
is provided.

Review backend/provider settings and retention policies. Ending a connection or
uninstalling does not delete data already sent to TARS, providers or websites,
native grants or owner markers. Use TARS session deletion for records it manages;
exports, diagnostic transcripts, backups and provider/website copies require
separate deletion. There is no single retention period across installations.

## Permissions and Limited Use

- `activeTab`: temporary legacy access to the invoked tab.
- `scripting`: bundled top-level snapshot/action code.
- `sidePanel`: chat, settings, status and Ask approvals.
- `storage`: local device consent/reconnect and backend settings.
- `nativeMessaging`: separate Mac consent/pending pairing/Forget host.
- `alarms`: resume worker-owned polling without an open panel.
- `http://127.0.0.1/*`: local chat/backend and bridge communication.
- Optional `https://*/*`: requested only on Connect, not install/Resume/polling;
  the session independently enforces credential-free default-port HTTPS.

No cookies, debugger, broad tabs, browsing-history or downloads permission is
requested. Execution code is bundled, not downloaded. No independent analytics,
advertising or data-sale mechanism is built in.

Use follows the Chrome Web Store User Data Policy and its
[Limited Use requirements](https://developer.chrome.com/docs/webstore/program-policies/limited-use).
Data is used for requested chat, reading and scoped action features, not advertising,
credit decisions or unrelated purposes; no built-in staff access or sale is provided.
Backends/providers are separate choices. Do not use incompatible data practices.
This policy is not a claim of Chrome Web Store approval.

For public non-sensitive support, use [the issue tracker](https://github.com/emrebayramc/tars/issues).
Never include page contents, private URLs, prompts, pairing codes or tokens.
