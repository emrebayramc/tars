# TARS for Chrome Privacy Policy

**Version:** 0.1.0  
**Effective date:** December 18, 2026

TARS for Chrome lets you explicitly share one Chrome tab with a TARS terminal or desktop session. This policy describes the extension and the connected TARS data flow. A local browser connection does **not** mean all processing or storage stays on your computer.

## What you choose to share

Sharing starts only when you enter a one-time code from your TARS session and choose **Share this tab** on the intended page. Only the active, non-incognito HTTP(S) tab is shared, and only its top-level page is accessed. Other tabs and embedded frames are not shared. The panel and toolbar badge show when sharing is on.

While sharing, TARS can request bounded snapshots of visible page text and visible control labels, types and CSS selectors, and can scroll without a separate approval. Scrolling can expose more text for later snapshots. The extension also uses the tab and window identifiers locally to check that the intended tab remains active. It shares the site's **origin** (scheme, hostname and port), not a browsing-history list. Snapshots do not include the page's full URL, but navigation requests and action details can contain full destination URLs, including paths and query strings.

## Actions, entered text and prompts

Clicks, typing and navigation require **Allow once** in Chrome for each action. The panel displays the action, origin, resolved target and selector where applicable, text to type, any synthetic Enter request, and navigation destination. Approval expires after 25 seconds; page or target changes invalidate it. Requests are restricted to the shared origin. Action identifiers, arguments, authorization messages, results and errors pass through the local connection; action requests and results can become TARS session records.

Snapshots omit existing input, textarea, select and editable-field values. Existing input values may be compared locally to detect changes while approval is pending, but are not included in snapshot results. Text supplied by TARS for a typing action is different: it is sent to the extension, displayed for approval and, if allowed, entered into the website. That text and its originating prompt can be retained in TARS. Websites can read entered text through their own scripts or form handling; entering text is not private from the website, even without submission.

The extension panel accepts a pairing code, not chat prompts. You enter prompts in your TARS client; the connected backend and configured model process them. Do not put secrets in prompts, typing requests or destination URLs.

## Local connection and recipients

The extension connects only to an HTTP loopback bridge at `127.0.0.1` on your computer. The bridge runs in the local TARS process or the desktop editor's extension host. Pairing establishes a temporary authenticated channel. The extension does not save pairing codes or channel tokens to browser storage; live pairing and channel state are held in memory and cleared when sharing ends. A pairing code displayed by TARS may still appear in its session records, but it expires and works only once.

Page text and action results go to your TARS session. In desktop use, results are forwarded to the configured TARS backend, which may be remote. TARS can save conversation history, tool arguments and results, summaries, diagnostic records and model-request records. Relevant content can be sent to configured model providers to answer your requests. Backend operators and providers may receive and retain it under their own configurations and policies. Review those settings and policies; this extension cannot control their retention or use.

## Filtering, permissions and Limited Use

The extension limits snapshots to visible text and controls, bounds their size, excludes field values and marked or recognizable sensitive content, and redacts certain email, token, identifier, number and URL patterns. It blocks password, file, hidden and recognized private fields for actions and applies additional form and navigation restrictions. These filters are incomplete: sensitive information can remain in visible text, labels, prompts or action arguments. They do not provide a general redaction guarantee. Avoid confidential pages.

Permissions are limited to:

- `activeTab`: temporary access to the tab you invoke the extension on.
- `scripting`: run the snapshot and approved-action code in that tab.
- `sidePanel`: show sharing status and action approvals.
- `http://127.0.0.1/*`: communicate with the local bridge.

The extension does not request all-sites, cookies, debugger, browsing-history or downloads permissions, and does not capture screenshots. It has no independent analytics, advertising, or data-sale mechanism.

TARS for Chrome's use of data received from Chrome APIs follows the Chrome Web Store User Data Policy, including its [Limited Use requirements](https://developer.chrome.com/docs/webstore/program-policies/limited-use). The shipped extension limits processing and transfers to providing the one-tab reading and action features you request. It does not sell this data or use it for advertising, credit decisions or unrelated purposes, and has no built-in staff access to it. Your configured TARS backend and model providers are separate choices: they may receive and retain shared data as described above. Do not use this extension with backends or providers whose data practices are incompatible with these Limited Use requirements.

## Your controls, retention and deletion

Choose **Decline** or **Stop sharing**, close the panel, or disable or remove the extension to stop sharing. Closing, replacing or moving the tab, switching tabs in that window, changing origin, removing permission, or losing the connection also ends sharing. Idle shares expire after ten minutes. New tabs or origins are not shared automatically, even if a website opens or redirects to them. Stopping cannot undo an action already dispatched; after an interrupted action, check the website before requesting another.

Ending sharing clears the live extension connection, but does not erase data already sent to TARS, a provider or a website. The desktop may retain a local marker identifying the selected browser connection type, without its pairing credentials. TARS session storage is separate from the extension's transient state and can outlast sharing. There is no single retention period across configured installations and providers.

Use TARS's session deletion control to remove the session data it manages. Do not assume this also removes separate diagnostic transcripts, other stored records, exports, backups, provider copies or website data. Review and remove separately retained records with your backend operator or provider as applicable. Removing the Chrome extension does not delete those copies.

## Non-sensitive support

For public, non-sensitive questions, use [the TARS issue tracker](https://github.com/emrebayramc/tars/issues). Issues are public: do not include page contents, prompts, private URLs, pairing codes, tokens or other sensitive information.
