# TARS for Chrome Privacy Policy

**Version:** 0.4.0  
**Effective date:** December 18, 2026

TARS for Chrome connects Chrome to a TARS terminal backend or Desktop extension host without remote debugging. Version 0.4.0 offers one-click remembered native Mac connection for all standard HTTPS websites (default port 443, no credentials) and only session-created TARS tabs, with manual sharing of one existing tab as a secondary option. This policy covers the extension, separately installed Mac native helper and connected TARS data flow. A local browser connection does **not** mean all processing or storage stays on your computer.

## What you choose to share

Each TARS session must explicitly request an authorized extension connection. For native Mac pairing, click Connect to request optional all-HTTPS access in Chrome and confirm the device/scope in the local Mac dialog; the open panel then transfers a pending session's one-time code privately without asking you to enter it. Manual pairing instead uses a code from the owner's private local UI. Only connect to sessions you started. The panel and toolbar badge show when the connection is on. Only top-level pages in non-incognito tabs are accessed; embedded frames are not shared.

### Native Mac opt-in and local trust

The separate source installer registers `com.tars.chrome` for exactly the extension's actual ID, not a wildcard. It writes a per-user launcher under `~/.tars/chrome-native/` and a Chrome manifest under `~/Library/Application Support/Google/Chrome/NativeMessagingHosts/`. It requires the installing Python interpreter and source paths to remain available; it is not a signed app/PKG distribution. The installer's `--enable` flag creates explicit persistent opt-in after successful host installation via `~/.tars/chrome-native/enabled-v1` (`0600`, exactly seven bytes: `native` followed by a newline). An existing marker must have safe ownership, permissions and exact contents; it is not overwritten or repaired. Omitting the flag does not create opt-in or remove an existing marker. Explicit process launch with `TARS_CHROME_PAIRING_UI=native` remains an alternative. Owner opt-in does not grant device or site consent.

The marker alone enables Python native pairing only for an established loopback-only, single-user Mac backend. Set process overrides on the backend, not a streaming terminal client; explicit settings take precedence, including manual UI modes. Use native mode only for a trusted local single-user owner. Desktop requires a local Mac Desktop extension host; remote/web hosts and workspace settings cannot grant native opt-in. No opt-in switches the configured backend/browser source or substitutes for a session's tool authorization.

The helper runs for one native message and exits. It does not start or discover backends, scan ports, open the panel or perform browser actions. Polling needs a remembered grant covering the all-HTTPS scope and fill consent and exactly one private pending owner socket. The helper checks same-user ownership, socket identity and Darwin peer identity; missing, multiple, stale or unsafe sockets fail closed rather than auto-selecting a session. Resolve multiple pending sessions in the local app. The trust boundary is the local OS user, **not protection against malicious code already running with that user's privileges**.

### Legacy one-tab sharing remains supported

Open **Manual single-tab pairing (secondary option)**, enter the private code and choose **Share this tab** on the intended HTTP(S) page. Only that active tab and its original origin are shared. Other tabs are excluded. TARS can read bounded visible page text and control descriptions and scroll without a separate panel approval. Clicks, typing and same-origin navigation require **Allow once** for each action.

### Opt-in managed sessions

Choose **Connect to TARS on this Mac**. There is no origin allowlist. The click directly requests Chrome's optional `https://*/*` access for all HTTPS websites. The native confirmation displays the extension ID, **All HTTPS websites (default port 443, no credentials)** and fill scope, with Cancel as default. A remembered version-2 grant covering the request needs no new dialog; enabling previously unapproved fills requires confirmation and replaces the grant with the displayed scope. Old per-site Chrome records are removed with a reconnect message; version-1 native grants require fresh confirmation and never silently widen consent. A compatible connection owner must accept managed mode; an incompatible response does not silently fall back to legacy sharing.

The connection starts with **no tabs**. TARS can open tabs on standard HTTPS websites, select its registered tabs and navigate the selected tab to credential-free default-port HTTPS URLs. Only tabs directly created by TARS in that connection's normal Chrome window are registered. Existing ordinary tabs, site-created popups, moved tabs and replacement tabs are excluded. Switching Chrome's active tab does not disconnect managed mode or change TARS's selected tab.

HTTPS opening, navigation, tab selection, reading and scrolling do not require repeated panel approval. Before page access, the extension checks the selected tab, window, permission and stable in-scope URL; the page code also checks its actual origin. A non-HTTPS, non-default-port or credential-bearing redirect blocks access to that tab: its URL, title and contents are not returned. TARS may list its handles or open another HTTPS tab. These are page-access limits, **not a network-level redirect block**; a website can still redirect or make requests. A navigation dispatch is not confirmation of the final page outcome.

### Saved device data and open-panel polling

Chrome saves a random per-profile 64-character lowercase hexadecimal device ID, `scope: "all-https"`, ordinary-fill consent, consent flag and reconnect-enabled preference in `chrome.storage.local`. Access is restricted to trusted extension contexts before reading/writing. It does not save codes, channel tokens, tab IDs or handles. The device ID is a local random identifier, not a hardware serial number or website credential.

The helper stores `grant-<sha256(extensionId + NUL + deviceId)>.json` (`0600`) containing `{"version":2,"scope":"all-https","allowFills":false}` (or `true`), plus an empty `consent.lock` (`0600`), in the private same-user `~/.tars/chrome-native/` directory (`0700`). It does not persist the raw device ID, pairing code or channel token. Connection owners create randomly named `pending-*.sock` sockets only while pairing is pending; filenames contain no pairing code. Existing ownership, permissions and symlinks are checked, not silently repaired. Native confirmation metadata is supplied on stdin, not through process arguments.

Only one TARS panel per Chrome profile owns enrollment/polling at a time. While the panel is open and reconnect is enabled, it polls sequentially, normally every three seconds, backing off to thirty seconds after errors and skipping an existing live session. It checks saved all-HTTPS permission before every native poll and again before pairing. Missing permissions never trigger an automatic grant request. Resume uses only saved consent and existing grants; restore permissions through explicit Connect. Late replies after Stop, Forget or panel closure cannot pair. No polling or panel auto-opening occurs while the panel is closed. Reopening it, including after Chrome restart, resumes polling if enabled. Each new connection starts with zero tabs; old tabs become ordinary tabs and are never reclaimed.

## Actions, ordinary fills and secrets

In managed mode, **Allow ordinary, labelled text fills without a prompt** is a separate, optional consent. It applies only to a uniquely resolved, visible, labelled, non-private text, search or URL input or textarea that passes the field, form, page and target checks, and only without Enter. It does not allow credential or sensitive fields. Without that consent, typing requires **Allow once**. Every click, Enter request and otherwise permitted unlabelled or uncertain fill still requires **Allow once**; a blocked field cannot be enabled by approval.

Fills set text and emit `input` and `change` events. Website scripts can read that text, **autosave it or trigger site actions even without Enter or submission**. Enable ordinary fills only for trusted sites and non-sensitive tasks. Synthetic Enter is not a guarantee of native form submission. Link and form target checks remain same-origin and disallow download links and new-window targets; they cannot guarantee that website scripts have no other effects.

For actions requiring panel approval, the panel shows the action, origin or managed handle, resolved target and selector where applicable, supplied text, any Enter request and navigation destination where applicable. Approval expires after 25 seconds; page or target changes invalidate prepared actions. Managed opening, navigation and fills still use the connection owner's action authorization. Site consent and fill consent do **not** waive TARS tool approval, operator policy or authorization, and the model cannot change the connection's scope through tool arguments.

Snapshots omit existing input, textarea, select and editable-field values. Existing values may be compared locally to detect target changes, but are not included in snapshot results. Password, file, hidden, recognized private and specialized fields are blocked for typing, with additional click/form restrictions. There is no cookie or credential-reading feature, arbitrary-script command or screenshot feature. Do not put secrets in prompts, fill requests or destination URLs, and avoid confidential pages. Filtering is incomplete: sensitive information can remain in visible text, labels, prompts or action arguments. This is **not a general redaction or secrecy guarantee**.

## Data sent to TARS and model providers

Snapshots contain bounded visible text and visible control labels, types and CSS selectors. Scrolling can expose more text for later snapshots. Tab/window identifiers are used locally to enforce scope. Managed inventory exposes only registered handles, HTTPS origins and selection state, or a blocked marker without site data. The extension does not send a browsing-history list. Snapshots do not include the full page URL, but navigation requests and action details can contain full destination URLs, including paths and query strings.

Text supplied by TARS for a fill is sent to the extension, shown when approval is required, and entered into the website if authorized. Action identifiers, arguments, authorization messages, results and errors pass through the local connection and can become TARS session records. The panel accepts a pairing code, not chat prompts; you enter prompts in your TARS client.

The extension connects only to an HTTP loopback bridge at `127.0.0.1` on Chrome's computer. The bridge runs in the local TARS process or desktop editor's extension host. Pairing establishes a temporary authenticated channel. In native mode, codes pass only through the private owner socket and native messaging reply into extension memory for the existing managed handshake. In manual mode they are displayed through the owner's private local human UI. Neither path returns codes in tool results, streams them into chat, saves them in TARS history or logs them through TARS. Codes expire after two minutes and work once. The extension does not save pairing codes or channel tokens to browser storage; live credentials and connection state are held in memory and cleared on teardown. OS UI, accessibility tools and human screen or terminal recording are outside these guarantees.

Page text and action results go to your TARS session. In desktop use, results are forwarded to the configured TARS backend, which may be remote. TARS can save conversation history, tool arguments and results, summaries, diagnostic records and model-request records. Relevant content can be sent to configured model providers to answer your requests. Backend operators and providers may receive and retain it under their own configurations and policies. You choose the backend and model through TARS, not the Chrome panel. Review their settings and policies; this extension cannot control their retention or use.

## Permissions and Limited Use

The extension uses:

- `activeTab`: temporary access for legacy sharing of the tab you invoke the extension on.
- `scripting`: run bundled snapshot and action code in the selected, permitted top-level page.
- `sidePanel`: show connection status, HTTPS consent and action approvals.
- `storage`: retain the local device identity, all-HTTPS scope, fill consent and reconnect preference described above.
- `nativeMessaging`: call the separately installed `com.tars.chrome` Mac helper for scoped consent, private pending pairing and grant removal; not website credential access.
- `http://127.0.0.1/*`: communicate with the local bridge.
- Optional `https://*/*` host permission: requested directly on Connect for all standard HTTPS websites in managed mode, not on install, Resume or background polling. The connection independently enforces canonical credential-free default-port HTTPS URLs; Chrome's host patterns do not express the same port restriction.

The extension does not request cookies, debugger, broad `tabs`, browsing-history or downloads permissions and does not capture screenshots. Execution code is bundled, not downloaded. It has no independent analytics, advertising or data-sale mechanism.

TARS for Chrome's use of data received from Chrome APIs follows the Chrome Web Store User Data Policy, including its [Limited Use requirements](https://developer.chrome.com/docs/webstore/program-policies/limited-use). The extension limits processing and transfers to the reading and scoped action features you request. It does not sell this data or use it for advertising, credit decisions or unrelated purposes, and has no built-in staff access to it. Your configured TARS backend and model providers are separate choices: they may receive and retain shared data as described above. Do not use this extension with backends or providers whose data practices are incompatible with these Limited Use requirements. This statement is not a claim of Chrome Web Store approval.

## Your controls, permission persistence and deletion

Choose **Decline** to refuse a prompted action. Closing the panel ends the live connection but **does not disable saved reconnect**; reopening resumes polling if enabled. Choose **Stop connection and reconnect** to end the live session and durably disable reconnect until **Resume** or explicit Connect. Stop persists that choice without waiting for an in-flight native call. Disabling or removing the extension also stops its connection.

**Forget device** first disables reconnect and stops the live session, waits behind any already-dispatched native Connect, asks the helper to remove this identity's grant, then removes Chrome's local device record. If it fails, the identity remains with reconnect disabled so you can explicitly retry Forget. Forget does not remove Chrome site permissions or the owner opt-in marker. Manual **Share this tab** disables automatic managed reconnect, without erasing remembered grants.

Connection loss, expiry or an uncertain dispatched action also ends the live session; idle connections expire after ten minutes, and both terminal and Desktop connections expire after 40 seconds without extension polling. Ending a session does not necessarily disable saved reconnect. Stopping cannot undo an action already dispatched. After an interrupted action, check the website before requesting another; unknown write outcomes are never replayed, even when a fresh session connects.

In legacy mode, closing, replacing or moving the shared tab, switching tabs in its window, leaving its original origin or removing permission also ends sharing. New tabs and origins are never shared automatically. In managed mode, closing, moving or replacing a registered tab removes its handle, window loss ends the connection, and loss of required site permission ends it. Switching active tabs alone does not end it; an out-of-scope redirect blocks that tab rather than granting access to the new site.

Stopping discards the managed handles, HTTPS scope and fill consent held by the live connection, not the saved device consent. It **does not close existing tabs or remove Chrome's granted site permissions**. Optional permissions may persist even if pairing fails or the connection ends. Remove them in Chrome's extension settings when desired. Native reconnect uses only saved `all-https` scope and fill consent. Missing permission requires explicit Connect; enabling previously unapproved fills requires native confirmation. Legacy per-site consent cannot authorize all-HTTPS access.

The owner marker, helper grant, Chrome device preferences and Chrome site grants are separate controls. Removing `enabled-v1` prevents future marker-based native activation, not an already-running connection or an explicit `TARS_CHROME_PAIRING_UI=native` override. Remove/change the process override as well if set, and stop the live connection. Uninstalling the extension does not itself erase helper grants or the marker. If the helper is unavailable, Stop disables reconnect but does not prove the native grant was deleted.

Ending the connection does not erase data already sent to TARS, a provider or a website. The desktop may retain a local marker identifying the selected browser connection type, without its pairing credentials. TARS session storage is separate from the extension's live state and saved local device preferences and can outlast the connection. There is no single retention period across configured installations and providers.

Use TARS's session deletion control to remove the session data it manages. Do not assume this also removes separate diagnostic transcripts, other stored records, exports, backups, provider copies or website data. Review and remove separately retained records with your backend operator or provider as applicable. Removing the Chrome extension does not delete those copies.

## Non-sensitive support

For public, non-sensitive questions, use [the TARS issue tracker](https://github.com/emrebayramc/tars/issues). Issues are public: do not include page contents, prompts, private URLs, pairing codes, tokens or other sensitive information.
