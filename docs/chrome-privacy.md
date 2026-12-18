# TARS for Chrome Privacy Policy

**Version:** 0.2.0  
**Effective date:** December 18, 2026

TARS for Chrome connects Chrome to a TARS terminal or desktop session without remote debugging. You choose either legacy sharing of one existing tab or an opt-in session limited to approved HTTPS sites and TARS-created tabs. This policy describes the extension and the connected TARS data flow. A local browser connection does **not** mean all processing or storage stays on your computer.

## What you choose to share

Pairing starts only after you request an extension connection in TARS and enter its one-time code in Chrome. Only enter codes from a TARS session you started. The panel and toolbar badge show when the connection is on. Only top-level pages in non-incognito tabs are accessed; embedded frames are not shared.

### Legacy one-tab sharing remains supported

Leave managed mode off and choose **Share this tab** on the intended HTTP(S) page. Only that active tab and its original origin are shared. Other tabs are excluded. TARS can read bounded visible page text and control descriptions and scroll without a separate panel approval. Clicks, typing and same-origin navigation require **Allow once** for each action.

### Opt-in managed sessions

Select **Manage TARS-created tabs instead of sharing this tab**, enter **1–8 distinct exact HTTPS origins**, one per line, and choose **Connect approved sites**. Use canonical origins such as `https://example.com`, without a trailing slash, path, wildcard, credentials or explicit port. You enter the sites yourself; the extension does not collect sites from your tabs or let the model add them. Chrome's optional site-permission request is made during this action. A compatible connection owner must accept managed mode; an incompatible response does not silently fall back to legacy sharing.

The connection starts with **no tabs**. TARS can open tabs at the approved origins, select its registered tabs and navigate the selected tab within those origins. Only tabs directly created by TARS in that connection's normal Chrome window are registered. Existing ordinary tabs, site-created popups, moved tabs and replacement tabs are excluded. Switching Chrome's active tab does not disconnect managed mode or change TARS's selected tab.

Approved-site opening, navigation, tab selection, reading and scrolling do not require repeated panel approval. Before page access, the extension checks the selected tab, window, permission and stable in-scope URL; the page code also checks its actual origin. An unapproved redirect blocks access to that tab: its URL, title and contents are not returned. TARS may list its handles or open another approved tab. These are page-access limits, **not a network-level redirect block**; a website can still redirect or make requests. A navigation dispatch is not confirmation of the final page outcome.

## Actions, ordinary fills and secrets

In managed mode, **Allow ordinary, labelled text fills without a prompt** is a separate, optional consent. It applies only to a uniquely resolved, visible, labelled, non-private text, search or URL input or textarea that passes the field, form, page and target checks, and only without Enter. It does not allow credential or sensitive fields. Without that consent, typing requires **Allow once**. Every click, Enter request and otherwise permitted unlabelled or uncertain fill still requires **Allow once**; a blocked field cannot be enabled by approval.

Fills set text and emit `input` and `change` events. Website scripts can read that text, **autosave it or trigger site actions even without Enter or submission**. Enable ordinary fills only for trusted sites and non-sensitive tasks. Synthetic Enter is not a guarantee of native form submission. Link and form target checks remain same-origin and disallow download links and new-window targets; they cannot guarantee that website scripts have no other effects.

For actions requiring panel approval, the panel shows the action, origin or managed handle, resolved target and selector where applicable, supplied text, any Enter request and navigation destination where applicable. Approval expires after 25 seconds; page or target changes invalidate prepared actions. Managed opening, navigation and fills still use the connection owner's action authorization. Site consent and fill consent do **not** waive TARS tool approval, operator policy or authorization, and the model cannot expand the connection's site grant through tool arguments.

Snapshots omit existing input, textarea, select and editable-field values. Existing values may be compared locally to detect target changes, but are not included in snapshot results. Password, file, hidden, recognized private and specialized fields are blocked for typing, with additional click/form restrictions. There is no cookie or credential-reading feature, arbitrary-script command or screenshot feature. Do not put secrets in prompts, fill requests or destination URLs, and avoid confidential pages. Filtering is incomplete: sensitive information can remain in visible text, labels, prompts or action arguments. This is **not a general redaction or secrecy guarantee**.

## Data sent to TARS and model providers

Snapshots contain bounded visible text and visible control labels, types and CSS selectors. Scrolling can expose more text for later snapshots. Tab/window identifiers are used locally to enforce scope. Managed inventory exposes only registered handles, approved origins and selection state, or a blocked marker without site data. The extension does not send a browsing-history list. Snapshots do not include the full page URL, but navigation requests and action details can contain full destination URLs, including paths and query strings.

Text supplied by TARS for a fill is sent to the extension, shown when approval is required, and entered into the website if authorized. Action identifiers, arguments, authorization messages, results and errors pass through the local connection and can become TARS session records. The panel accepts a pairing code, not chat prompts; you enter prompts in your TARS client.

The extension connects only to an HTTP loopback bridge at `127.0.0.1` on Chrome's computer. The bridge runs in the local TARS process or desktop editor's extension host. Pairing establishes a temporary authenticated channel. Codes are displayed through the connection owner's private local human UI, not returned in tool results, streamed into chat, saved in TARS history or logged by TARS. Codes expire after two minutes and work once. The extension does not save pairing codes or channel tokens to browser storage; live credentials and connection state are held in memory and cleared on teardown. OS UI, accessibility tools and human screen or terminal recording are outside these guarantees.

Page text and action results go to your TARS session. In desktop use, results are forwarded to the configured TARS backend, which may be remote. TARS can save conversation history, tool arguments and results, summaries, diagnostic records and model-request records. Relevant content can be sent to configured model providers to answer your requests. Backend operators and providers may receive and retain it under their own configurations and policies. You choose the backend and model through TARS, not the Chrome panel. Review their settings and policies; this extension cannot control their retention or use.

## Permissions and Limited Use

The extension uses:

- `activeTab`: temporary access for legacy sharing of the tab you invoke the extension on.
- `scripting`: run bundled snapshot and action code in the selected, permitted top-level page.
- `sidePanel`: show connection status, site consent and action approvals.
- `http://127.0.0.1/*`: communicate with the local bridge.
- Optional `https://*/*` host permission: allow runtime requests for the human-entered HTTPS sites in managed mode. This is **not a mandatory all-sites grant**. Chrome grants host patterns; the connection independently enforces its exact default-port HTTPS origins. Chrome's permission patterns do not express the same port restriction.

The extension does not request cookies, debugger, broad `tabs`, browsing-history or downloads permissions and does not capture screenshots. Execution code is bundled, not downloaded. It has no independent analytics, advertising or data-sale mechanism.

TARS for Chrome's use of data received from Chrome APIs follows the Chrome Web Store User Data Policy, including its [Limited Use requirements](https://developer.chrome.com/docs/webstore/program-policies/limited-use). The extension limits processing and transfers to the reading and scoped action features you request. It does not sell this data or use it for advertising, credit decisions or unrelated purposes, and has no built-in staff access to it. Your configured TARS backend and model providers are separate choices: they may receive and retain shared data as described above. Do not use this extension with backends or providers whose data practices are incompatible with these Limited Use requirements. This statement is not a claim of Chrome Web Store approval.

## Your controls, permission persistence and deletion

Choose **Decline** to refuse a prompted action. Choose **Stop connection**, close the panel, or disable or remove the extension to stop the connection. Connection loss, expiry or an uncertain dispatched action also ends it; idle connections expire after ten minutes, and both terminal and Desktop connections expire after 40 seconds without extension polling. Stopping cannot undo an action already dispatched. After an interrupted action, check the website before requesting another; unknown outcomes are not automatically retried.

In legacy mode, closing, replacing or moving the shared tab, switching tabs in its window, leaving its original origin or removing permission also ends sharing. New tabs and origins are never shared automatically. In managed mode, closing, moving or replacing a registered tab removes its handle, window loss ends the connection, and loss of required site permission ends it. Switching active tabs alone does not end it; an out-of-scope redirect blocks that tab rather than granting access to the new site.

Stopping discards the managed handles, origin scope and fill consent held by the live connection. It **does not close existing tabs or remove Chrome's granted site permissions**. Optional permissions may persist even if pairing fails or the connection ends. Remove them in Chrome's extension settings when desired. A retained Chrome grant never adds a site to a new connection: you must explicitly select sites and consent to managed mode and any ordinary fills again.

Ending the connection does not erase data already sent to TARS, a provider or a website. The desktop may retain a local marker identifying the selected browser connection type, without its pairing credentials. TARS session storage is separate from the extension's transient state and can outlast the connection. There is no single retention period across configured installations and providers.

Use TARS's session deletion control to remove the session data it manages. Do not assume this also removes separate diagnostic transcripts, other stored records, exports, backups, provider copies or website data. Review and remove separately retained records with your backend operator or provider as applicable. Removing the Chrome extension does not delete those copies.

## Non-sensitive support

For public, non-sensitive questions, use [the TARS issue tracker](https://github.com/emrebayramc/tars/issues). Issues are public: do not include page contents, prompts, private URLs, pairing codes, tokens or other sensitive information.
