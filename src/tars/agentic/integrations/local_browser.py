"""Turnkey local headless Chromium/CDP browser tool execution for backend & CLI turns."""
from __future__ import annotations

import base64
import fnmatch
import os
import secrets
import time
import urllib.error
import urllib.parse
from pathlib import Path
from typing import Any

import httpx

from tars.agentic.integrations.cdp_client import CDPClient, CDPError
from tars.agentic.integrations.local_browser_scripts import (
    SNAPSHOT_JS,
    click_js,
    find_link_href_js,
    format_snapshot,
    format_tabs,
    sanitize_tab_url,
    type_js,
)
from tars.agentic.integrations.local_browser_session import (
    BrowserSession,
    close_all_browser_sessions,
    close_browser_session,
    session_for_state,
)
from tars.agentic.tools.tool_image_input import image_receipt

_MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024
_MAX_REDIRECTS = 10
_TRANSIENT_NAV_ERRORS = ("Execution context was destroyed", "Cannot find context")

__all__ = [
    "close_all_browser_sessions",
    "close_browser_session",
    "execute_local_browser_tool",
]


def _is_transient_nav_error(exc: CDPError) -> bool:
    text = str(exc)
    return any(marker in text for marker in _TRANSIENT_NAV_ERRORS)


def _wait_for_navigation(
    session: BrowserSession,
    *,
    before_loads: int,
    expect_load_event: bool = True,
    timeout: float = 10.0,
) -> None:
    client = session.require_tab_client()
    deadline = time.monotonic() + timeout
    if expect_load_event:
        while time.monotonic() < deadline:
            client.drain_events(duration=0.1)
            if client.load_events > before_loads:
                break
    while time.monotonic() < deadline:
        try:
            ready = session.eval_js("document.readyState", timeout=3.0)
            if ready in {"interactive", "complete"}:
                break
        except CDPError as exc:
            if client.closed or not _is_transient_nav_error(exc):
                raise
        time.sleep(0.08)
    client.drain_events(duration=0.15)


def _wait_for_url_match(
    session: BrowserSession, pattern: str, *, timeout: float = 8.0,
) -> tuple[bool, str]:
    client = session.require_tab_client()
    deadline = time.monotonic() + timeout
    current = ""
    while time.monotonic() < deadline:
        try:
            current = str(session.eval_js("window.location.href", timeout=3.0) or "")
            if current == pattern or fnmatch.fnmatch(current, pattern):
                return True, current
        except CDPError as exc:
            if client.closed or not _is_transient_nav_error(exc):
                raise
        time.sleep(0.1)
    return False, current


def _repo_download_path(raw_path: str, cwd: str) -> Path:
    if not raw_path or not raw_path.strip():
        raise CDPError("browser_download requires a repository-relative path.")
    candidate = Path(raw_path.strip())
    if candidate.is_absolute():
        raise CDPError("browser_download path must be repository-relative, not absolute.")
    repo_root = Path(cwd).resolve()
    target = (repo_root / candidate).resolve()
    if not target.is_relative_to(repo_root) or target == repo_root:
        raise CDPError("browser_download path must stay inside the repository directory.")
    if target.exists() or target.is_symlink():
        raise CDPError(f"browser_download destination already exists: {raw_path}")
    return target


def _cookie_header_for_url(client: CDPClient, url: str) -> str:
    res = client.call("Network.getCookies", {"urls": [url]}, timeout=5.0)
    cookies = res.get("cookies") or []
    pairs = [
        f"{c['name']}={c['value']}"
        for c in cookies
        if isinstance(c, dict) and c.get("name")
    ]
    return "; ".join(pairs)


def _download_to_repo(
    session: BrowserSession, args: dict[str, Any], cwd: str,
) -> str:
    client = session.require_tab_client()
    raw_dest = str(args.get("path") or "")
    target = _repo_download_path(raw_dest, cwd)
    raw_url = str(args.get("url") or "").strip()
    selector = str(args.get("selector") or "").strip()
    text = str(args.get("text") or "").strip()
    if raw_url and (selector or text):
        raise CDPError("Provide either url or selector/text to browser_download, not both.")
    if not raw_url and not selector and not text:
        raise CDPError("browser_download requires url, selector, or text.")
    if raw_url:
        url = raw_url
        if not url.startswith(("http://", "https://")):
            raise CDPError("browser_download url must start with http:// or https://.")
        if url not in client.observed_urls:
            raise CDPError(f"URL was not observed in the current browser session: {url}")
    else:
        url = str(
            session.eval_js(find_link_href_js(selector or None, text or None)) or ""
        ).strip()
        if not url.startswith(("http://", "https://")):
            raise CDPError("No matching http(s) download link found for selector/text.")

    current_url = url
    total_bytes = 0
    with httpx.Client(timeout=30.0, follow_redirects=False) as http_client:
        for _ in range(_MAX_REDIRECTS + 1):
            headers = {}
            cookie_hdr = _cookie_header_for_url(client, current_url)
            if cookie_hdr:
                headers["Cookie"] = cookie_hdr
            with http_client.stream("GET", current_url, headers=headers) as resp:
                if resp.status_code in {301, 302, 303, 307, 308}:
                    location = resp.headers.get("location")
                    if not location:
                        raise CDPError(
                            f"Redirect response ({resp.status_code}) missing Location header."
                        )
                    next_url = urllib.parse.urljoin(current_url, location)
                    if not next_url.startswith(("http://", "https://")):
                        raise CDPError(f"Blocked redirect to non-HTTP(S) URL: {next_url}")
                    if current_url.startswith("https://") and next_url.startswith("http://"):
                        raise CDPError(f"Blocked insecure HTTPS-to-HTTP redirect: {next_url}")
                    current_url = next_url
                    continue
                resp.raise_for_status()
                target.parent.mkdir(parents=True, exist_ok=True)
                staged_path = target.parent / f".tars_dl_{secrets.token_hex(8)}.tmp"
                fd = os.open(staged_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
                try:
                    with os.fdopen(fd, "wb") as out:
                        for chunk in resp.iter_bytes(chunk_size=65536):
                            total_bytes += len(chunk)
                            if total_bytes > _MAX_DOWNLOAD_BYTES:
                                limit_mib = _MAX_DOWNLOAD_BYTES // (1024 * 1024)
                                raise CDPError(f"Download exceeded {limit_mib} MiB limit.")
                            out.write(chunk)
                    try:
                        os.link(staged_path, target)
                    except FileExistsError as exc:
                        raise CDPError(
                            f"browser_download destination already exists: {raw_dest}"
                        ) from exc
                finally:
                    staged_path.unlink(missing_ok=True)
                return f"Downloaded {total_bytes} bytes from {current_url} to {target}"
    raise CDPError(f"Too many redirects (>{_MAX_REDIRECTS}) while downloading {url}")


def _bounded_lines(args: dict[str, Any], default: int = 100) -> int:
    raw = args.get("lines")
    if raw is None:
        return default
    return max(1, min(500, int(raw)))


def execute_local_browser_tool(
    name: str,
    args: dict[str, Any],
    cwd: str,
    state: dict[str, Any] | None,
    call_id: str,
) -> str:
    """Execute a browser_* tool locally via headless Chromium/CDP."""
    session = session_for_state(state)
    with session.lock:
        try:
            if name == "browser_connect":
                source = str(args.get("source") or "workspace").strip().lower()
                targets = session.connect(
                    source=source,
                    user_data_dir=args.get("user_data_dir"),
                    cdp_endpoint=args.get("cdp_endpoint"),
                )
                return (
                    f"Connected to {source} browser.\n"
                    f"{format_tabs(targets, session.active_tab_id)}"
                )

            if name == "browser_tabs":
                targets = session.list_targets()
                return format_tabs(targets, session.active_tab_id)

            if name == "browser_select_tab":
                tab_id = str(args.get("tab_id") or "").strip()
                targets = session.list_targets()
                match = next((t for t in targets if t["id"] == tab_id), None)
                if match is None:
                    raise CDPError(
                        f"Tab '{tab_id}' not found.\n{format_tabs(targets, session.active_tab_id)}"
                    )
                session.attach_tab(match["id"])
                title = match.get("title") or "(untitled)"
                safe_url = sanitize_tab_url(str(match.get("url") or ""))
                return f"Selected tab {tab_id}: {title} — {safe_url}"

            if name == "browser_navigate":
                req_ep = str(args.get("cdp_endpoint") or "").strip()
                if req_ep and (not session.is_alive() or session.endpoint != req_ep):
                    targets = session.connect(source="cdp", cdp_endpoint=req_ep)
                    if len(targets) == 0:
                        return "No open browser tabs found at that CDP endpoint."
                    if len(targets) > 1:
                        return (
                            "Multiple tabs found; select one with browser_select_tab.\n"
                            + format_tabs(targets, session.active_tab_id)
                        )
                url = str(args.get("url") or "").strip()
                if not url.startswith(("http://", "https://", "about:")):
                    raise CDPError(f"URL must start with http:// or https://: {url}")
                client = session.require_tab_client()
                before_loads = client.load_events
                nav = client.call("Page.navigate", {"url": url}, timeout=20.0)
                if nav.get("errorText"):
                    raise CDPError(f"Navigation failed: {nav['errorText']}")
                _wait_for_navigation(
                    session,
                    before_loads=before_loads,
                    expect_load_event=bool(nav.get("loaderId")),
                    timeout=12.0,
                )
                return format_snapshot(session.eval_js(SNAPSHOT_JS))

            if name == "browser_snapshot":
                session.require_tab_client().drain_events(duration=0.05)
                return format_snapshot(session.eval_js(SNAPSHOT_JS))

            if name == "browser_click":
                client = session.require_tab_client()
                before_url = str(session.eval_js("window.location.href") or "")
                before_loads = client.load_events
                res = session.eval_js(click_js(args.get("selector"), args.get("text")))
                if not isinstance(res, dict) or not res.get("ok"):
                    return f"ERROR: {(res or {}).get('error') or 'Click failed.'}"
                wait_for_url = str(args.get("wait_for_url") or "").strip()
                url_note = ""
                if wait_for_url:
                    matched, cur = _wait_for_url_match(session, wait_for_url)
                    if not matched:
                        url_note = (
                            f"\nNote: URL did not match '{wait_for_url}' before timeout "
                            f"(still {cur})."
                        )
                client.drain_events(duration=0.15)
                if client.load_events > before_loads or wait_for_url:
                    _wait_for_navigation(
                        session, before_loads=before_loads, expect_load_event=False, timeout=5.0,
                    )
                snap = session.eval_js(SNAPSHOT_JS)
                after_url = str(snap.get("url") or "")
                if args.get("snapshot") or after_url != before_url:
                    return format_snapshot(snap) + url_note
                alerts = snap.get("alerts") or []
                msg = f"Clicked {res.get('tag')} {res.get('label')!r}. URL: {after_url}{url_note}"
                if alerts:
                    msg += "\nMessages: " + " | ".join(alerts)
                return msg

            if name == "browser_type":
                client = session.require_tab_client()
                before_url = str(session.eval_js("window.location.href") or "")
                res = session.eval_js(
                    type_js(
                        args.get("selector"), args.get("text"),
                        str(args.get("value") or ""), bool(args.get("press_enter")),
                    )
                )
                if not isinstance(res, dict) or not res.get("ok"):
                    return f"ERROR: {(res or {}).get('error') or 'Type failed.'}"
                wait_for_url = str(args.get("wait_for_url") or "").strip()
                url_note = ""
                if wait_for_url:
                    matched, cur = _wait_for_url_match(session, wait_for_url)
                    if not matched:
                        url_note = (
                            f"\nNote: URL did not match '{wait_for_url}' before timeout "
                            f"(still {cur})."
                        )
                client.drain_events(duration=0.2)
                snap = session.eval_js(SNAPSHOT_JS)
                after_url = str(snap.get("url") or "")
                if args.get("snapshot") or after_url != before_url:
                    return format_snapshot(snap) + url_note
                parts = [f"Updated {res.get('tag')}. URL: {after_url}{url_note}"]
                if res.get("validationMessage"):
                    parts.append(f"Validation: {res['validationMessage']}")
                if snap.get("alerts"):
                    parts.append("Messages: " + " | ".join(snap["alerts"]))
                return "\n".join(parts)

            if name == "browser_scroll":
                raw_delta = args.get("delta_y")
                delta_y = 600 if raw_delta is None else int(raw_delta)
                session.eval_js(f"window.scrollBy(0, {delta_y})")
                session.require_tab_client().drain_events(duration=0.1)
                return format_snapshot(session.eval_js(SNAPSHOT_JS))

            if name == "browser_screenshot":
                client = session.require_tab_client()
                client.drain_events(duration=0.15)
                params: dict[str, Any] = {"format": "png"}
                if args.get("full_page"):
                    params["captureBeyondViewport"] = True
                shot = client.call("Page.captureScreenshot", params, timeout=20.0)
                encoded = str(shot.get("data") or "")
                if not encoded:
                    raise CDPError("Browser returned an empty screenshot.")
                raw = base64.b64decode(encoded)
                out_dir = Path(cwd) / ".tars" / "browser-screenshots"
                out_dir.mkdir(parents=True, exist_ok=True)
                stamp = f"shot-{int(time.time() * 1000)}-{secrets.token_hex(4)}.png"
                out_path = (out_dir / stamp).resolve()
                out_path.write_bytes(raw)
                data_url = f"data:image/png;base64,{encoded}"
                snap = session.eval_js(SNAPSHOT_JS)
                try:
                    receipt = image_receipt(data_url, str(out_path))
                except ValueError as exc:
                    return (
                        f"Saved screenshot to {out_path} "
                        f"(inline preview omitted: {exc})\n\n{format_snapshot(snap)}"
                    )
                if state is not None and call_id:
                    state.setdefault("_turn_viewed_images", {})[call_id] = data_url
                return f"Saved screenshot to {out_path}\n{receipt}\n\n{format_snapshot(snap)}"

            if name == "browser_console":
                client = session.require_tab_client()
                client.drain_events(duration=0.1)
                limit = _bounded_lines(args)
                if not client.console_lines:
                    return "No console messages or page errors recorded."
                return "\n".join(client.console_lines[-limit:])

            if name == "browser_network":
                client = session.require_tab_client()
                client.drain_events(duration=0.1)
                limit = _bounded_lines(args)
                if not client.network_lines:
                    return "No network requests recorded."
                return "\n".join(client.network_lines[-limit:])

            if name == "browser_download":
                return _download_to_repo(session, args, cwd)

            raise CDPError(f"Unsupported browser tool: {name}")
        except (CDPError, OSError, urllib.error.URLError, httpx.HTTPError, ValueError) as exc:
            return f"ERROR: {exc}"
