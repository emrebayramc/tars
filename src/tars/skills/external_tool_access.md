---
name: external_tool_access
description: Retrieve external service data through a verified API, MCP, CLI, or browser; resolve access failures.
---

# External Tool Access

1. Honor the user's selected interface and inspect the configured capabilities.
   Choose API, CLI, MCP, or browser access for the evidence the task needs.
   A preference for one interface does not prohibit another authorized interface.
   Check workspace skills and saved access notes before discovering an interface.
   For an undocumented service, inspect its published schema or the actual
   client request and response before trying endpoint or parameter variations.
   A 200 response without the required typed records is not a successful read.
2. Reuse configured authentication without printing secrets. Read only the
   credential configuration needed for the selected interface; do not scan
   unrelated environment files. A token-only credential is not refreshable.
   For an operation that may outlive it, use the configured refreshable
   credential flow or obtain a fresh token for each bounded observation of the
   existing operation. Never resubmit a job to recover authentication.
3. For structured issue data, a configured API or CLI can avoid browser overhead.
   An authenticated browser session remains appropriate for UI-only workflows.
   For browser UI actions, including authenticated sites, use the browser tools
   to select and act on a known tab. Shell-driven desktop automation is not
   bound to that tab: Chrome's `window 1` may be a different signed-out
   profile or even disappear. Do not use window order as browser identity.
   Choose a source before navigating. For account-specific work, connect to
   `source=chrome` first, list its tabs, then `browser_select_tab` with the intended
   ID. Use `source=workspace` for isolated browsing. If Chrome has not enabled remote debugging, ask the
   user to enable it at
   `chrome://inspect/#remote-debugging` in the desired profile. If tabs are
   ambiguous, ask which to use; do not silently switch profiles. Existing
   tabs may belong to different accounts.
   If Chrome attachment fails, keep that profile selected. Do not navigate
   until it attaches or request the isolated browser unless the user wants
   to switch.
4. For Figma, configured MCP tools can expose design structure and assets.
   Browser inspection is also valid when requested or useful. Do not assume a
   particular local port or switch transports without evidence.
5. A connection failure establishes only that invocation's failure. Preserve the
   error and available alternatives; do not infer lack of access or repeatedly
   execute an uncertain side effect.
6. Group related read-only observations into one bounded collector when they
   share an interface and scope. Keep raw responses, request shape, observation
   date, pagination coverage and errors in workspace artifacts. Save the verified
   access method in a focused workspace skill so later turns do not rediscover it.
