"""Browser-related tool definitions extracted from tool_definitions.py."""
from __future__ import annotations

from typing import Any

from tars.agentic.tools.tool_timeout import TIMEOUT_CLASS_PROPERTY, TIMEOUT_SECONDS_PROPERTY


def _browser_tool(
    name: str, description: str, properties: dict[str, Any], required: list[str] | None = None
) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {
                    **properties,
                    "timeout_class": TIMEOUT_CLASS_PROPERTY,
                    "timeout_seconds": TIMEOUT_SECONDS_PROPERTY,
                },
                "required": required or [],
            },
        },
    }


BROWSER_TOOL_DEFINITIONS = [
    _browser_tool(
        "browser_connect",
        "Choose a browser first and wait for the result. For TARS for Chrome use extension: "
        "pair within 2 minutes: an opted-in local Mac Python backend with TARS_CHROME_PAIRING_UI=native "
        "uses the Chrome native host to transfer the private code automatically for this pending session's "
        "all HTTPS websites (default port 443, no credentials) and fill consent. "
        "Otherwise use the private manual display. "
        "Never print, request or retrieve the code. Native mode requires managed pairing, not legacy sharing. "
        "Reuse the authorized connection. Human pairing chooses legacy shared-tab mode or explicit "
        "all HTTPS websites and ordinary-fill consent; model options cannot grant or widen access. "
        "Managed sessions start with no tabs: navigate with tab_id='new' to open/select one. "
        "Managed reads/navigation and consented ordinary fills use initial consent; sensitive/consequential "
        "actions retain confirmation, and secret fields stay blocked. Without ordinary-fill consent, "
        "managed typing requires Allow once; consent only skips prompts for eligible labelled fills without Enter. "
        "Operator approval policies still apply. Legacy click/type/navigation "
        "require confirmation within 25s (29s action deadline). Idle expiry 10 minutes, polling expiry 40s. "
        "Extension supports tabs/select/snapshot/scroll/click/type/navigate, not wait_for_url. "
        "Use exactly one selector or text. Never retry unknown outcomes or switch profiles unasked. "
        "The separate chrome source requires remote debugging. Use workspace for isolation.",
        {
            "source": {
                "type": "string",
                "enum": ["chrome", "cdp", "workspace", "extension"],
                "description": "chrome uses opted-in local Chrome; cdp uses an explicit endpoint; "
                "workspace uses the isolated browser; extension privately pairs human-scoped Chrome sharing.",
            },
            "user_data_dir": {
                "type": "string",
                "description": "Optional Chrome user-data root (not an individual Profile directory) "
                "for source=chrome.",
            },
            "cdp_endpoint": {
                "type": "string",
                "description": "Existing CDP WebSocket or HTTP endpoint for source=cdp.",
            },
        },
        ["source"],
    ),
    _browser_tool(
        "browser_tabs",
        "List open tabs and their IDs for this connection; never changes the selected tab. "
        "If accounts are ambiguous, ask the user which tab to use. Legacy extension exposes only shared; "
        "managed extension lists only session-owned managed-N handles and initially has no tabs.",
        {},
    ),
    _browser_tool(
        "browser_select_tab",
        "Select one tab ID returned by browser_connect or browser_tabs. "
        "Wait for the result before another browser call. Legacy extension accepts shared; "
        "managed extension accepts only a live managed-N inventory handle, not unrelated Chrome tabs.",
        {"tab_id": {"type": "string", "description": "Exact tab handle returned by the current browser inventory."}},
        ["tab_id"],
    ),
    _browser_tool(
        "browser_navigate",
        "Open a URL in the selected browser tab. Choose a browser source first; navigation never selects a profile. "
        "Managed extension accepts all credential-free default-port HTTPS websites: tab_id='new' opens and selects "
        "a session-owned tab; absent tab_id navigates the selected tab. No other tab_id is accepted. "
        "Chrome must authorize before opening/navigating and enforce redirect scope. Legacy extension "
        "requires the exact shared origin and confirmation within 25s. Neither extension mode accepts "
        "a CDP endpoint. tab_id is unsupported on legacy/CDP/workspace paths and fails without navigating.",
        {
            "url": {"type": "string", "description": "URL to visit"},
            "tab_id": {
                "type": "string", "enum": ["new"],
                "description": (
                    "Managed extension only: open a new managed tab and select it. Omit to navigate selected."
                ),
            },
            "cdp_endpoint": {
                "type": "string",
                "description": "Optional existing CDP endpoint. Navigates its only open tab; "
                "otherwise returns a blocked tab list for explicit selection.",
            },
        },
        ["url"],
    ),
    _browser_tool(
        "browser_click",
        "Click by selector or visible text. CDP/workspace returns the URL, page messages or form validation "
        "and a snapshot on URL changes. Extension returns only a dispatch acknowledgment, not a verified "
        "page outcome; snapshot=true requests a best-effort filtered snapshot, never an automatic one. "
        "Use browser_snapshot to observe subsequent changes; do not repeat an uncertain action. "
        "Extension requires exactly one selector or text; "
        "consequential actions retain human confirmation and never bypass operator approval policy.",
        {
            "selector": {"type": "string", "description": "CSS selector to click"},
            "text": {"type": "string", "description": "Visible text to click when selector is unknown"},
            "snapshot": {
                "type": "boolean",
                "description": "Return a full snapshot after clicking, e.g. when opening a menu on the same page",
            },
            "wait_for_url": {
                "type": "string",
                "description": "Expected absolute URL or glob to wait for after a click that navigates asynchronously",
            },
        },
    ),
    _browser_tool(
        "browser_type",
        "Fill an input by selector or label. CDP/workspace returns the URL, page messages or form validation "
        "and a snapshot on URL changes. Extension returns only text/event dispatch acknowledgments, not "
        "verified page outcomes or native submission; snapshot=true requests a best-effort filtered snapshot. "
        "No automatic snapshot on URL changes. Use browser_snapshot for subsequent observations. "
        "Extension requires exactly one selector or text; managed typing without ordinary-fill consent "
        "requires Allow once. Consent skips prompts only for eligible labelled ordinary fills without Enter. "
        "Fills can trigger site autosave/actions. Sensitive or "
        "consequential actions retain confirmation; secret fields remain blocked.",
        {
            "selector": {"type": "string", "description": "CSS selector for the input"},
            "text": {"type": "string", "description": "Label text for the input when selector is unknown"},
            "value": {"type": "string", "description": "Text to enter"},
            "press_enter": {"type": "boolean", "description": "Press Enter after filling the field"},
            "snapshot": {
                "type": "boolean",
                "description": "Return a full snapshot after typing, e.g. when revealing same-page search results",
            },
            "wait_for_url": {
                "type": "string",
                "description": "Expected absolute URL or glob to wait for when typing triggers asynchronous navigation",
            },
        },
        ["value"],
    ),
    _browser_tool(
        "browser_scroll",
        "Scroll the browser tab. CDP/workspace returns an updated snapshot; extension returns only "
        "a scroll acknowledgment. Call browser_snapshot separately to observe the extension page.",
        {"delta_y": {"type": "integer", "description": "Vertical scroll delta; positive scrolls down"}},
    ),
    _browser_tool(
        "browser_snapshot",
        "Return the current rendered page snapshot.",
        {},
    ),
    _browser_tool(
        "browser_screenshot",
        "Capture a screenshot of the current browser page, save it under .tars/browser-screenshots, "
        "and return the path and page snapshot (plus inline image when executed locally).",
        {"full_page": {"type": "boolean", "description": "Capture the full page instead of the viewport"}},
    ),
    _browser_tool(
        "browser_download",
        "Save one browser-observed HTTP(S) resource or one HTTP(S) link to a repository-relative path. "
        "Provide either url or selector/text for a single link. Only the editor supports download buttons; "
        "never use this for bulk downloading.",
        {
            "path": {"type": "string", "description": "Repository-relative destination file path"},
            "url": {
                "type": "string",
                "description": "Single HTTP(S) resource URL observed during the manual browser workflow",
            },
            "selector": {
                "type": "string",
                "description": "CSS selector for a single link or control that triggers a download",
            },
            "text": {
                "type": "string",
                "description": "Visible text for a single link or control that triggers a download",
            },
        },
        ["path"],
    ),
    _browser_tool(
        "browser_console",
        "Return recent browser console messages and page errors for debugging JavaScript-heavy sites.",
        {"lines": {"type": "integer", "description": "Number of recent log lines to return"}},
    ),
    _browser_tool(
        "browser_network",
        "Return recent browser network responses and failed requests "
        "for debugging scraper API calls and blocked resources.",
        {"lines": {"type": "integer", "description": "Number of recent network lines to return"}},
    ),
]

BROWSER_TOOL_NAMES = frozenset(tool["function"]["name"] for tool in BROWSER_TOOL_DEFINITIONS)
