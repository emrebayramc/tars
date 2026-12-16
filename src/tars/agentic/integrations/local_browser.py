"""Turnkey local headless Chromium/CDP browser automation for backend & CLI turns."""
from __future__ import annotations

import atexit
import base64
import fnmatch
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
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
    type_js,
)
from tars.agentic.tools.tool_image_input import image_receipt
from tars.agentic.workspace.file_safety import _resolve_path

_SESSIONS_LOCK = threading.Lock()
_SESSIONS: dict[str, _BrowserSession] = {}


def _find_browser_executable() -> str | None:
    explicit = (os.environ.get("TARS_BROWSER_EXECUTABLE") or "").strip()
    if explicit and Path(explicit).is_file():
        return explicit
    candidates: list[str] = []
    if sys.platform == "darwin":
        candidates.extend([
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        ])
    elif os.name == "nt":
        for root in (
            os.environ.get("PROGRAMFILES", ""),
            os.environ.get("PROGRAMFILES(X86)", ""),
            os.environ.get("LOCALAPPDATA", ""),
        ):
            if root:
                candidates.extend([
                    os.path.join(root, "Google", "Chrome", "Application", "chrome.exe"),
                    os.path.join(root, "Microsoft", "Edge", "Application", "msedge.exe"),
                ])
    for binary in (
        "google-chrome", "google-chrome-stable", "chromium",
        "chromium-browser", "microsoft-edge", "brave-browser",
    ):
        found = shutil.which(binary)
        if found:
            candidates.append(found)
    for path in candidates:
        if path and Path(path).is_file():
            return path
    return None


def _default_chrome_user_data_dir() -> Path | None:
    home = Path.home()
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "Google" / "Chrome"
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA")
        return Path(local) / "Google" / "Chrome" / "User Data" if local else None
    return home / ".config" / "google-chrome"


def _http_json(url: str, *, method: str = "GET", timeout: float = 5.0) -> Any:
    req = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _cdp_http_base(endpoint: str) -> str:
    raw = endpoint.strip().rstrip("/")
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme in {"http", "https"}:
        return f"{parsed.scheme}://{parsed.netloc}"
    if parsed.scheme in {"ws", "wss"}:
        http_scheme = "https" if parsed.scheme == "wss" else "http"
        return f"{http_scheme}://{parsed.netloc}"
    raise CDPError(f"Unsupported CDP endpoint: {endpoint}")


def _list_page_targets(http_base: str) -> list[dict[str, Any]]:
    targets = _http_json(f"{http_base}/json/list", timeout=5.0)
    if not isinstance(targets, list):
        return []
    return [
        t for t in targets
        if isinstance(t, dict) and t.get("type") == "page" and t.get("webSocketDebuggerUrl")
    ]


@dataclass
class _BrowserSession:
    source: str = ""
    http_base: str = ""
    process: subprocess.Popen | None = None
    profile_dir: str | None = None
    active_tab_id: str | None = None
    client: CDPClient | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)

    def close(self) -> None:
        if self.client is not None:
            self.client.close()
            self.client = None
        self.active_tab_id = None
        if self.process is not None:
            try:
                self.process.terminate()
                self.process.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    self.process.kill()
                except OSError:
                    pass
            self.process = None
        if self.profile_dir:
            shutil.rmtree(self.profile_dir, ignore_errors=True)
            self.profile_dir = None
        self.http_base = ""
        self.source = ""

    def _is_alive(self) -> bool:
        if self.process is not None and self.process.poll() is not None:
            return False
        return bool(self.http_base)

    def _attach_tab(self, target: dict[str, Any]) -> None:
        ws_url = str(target.get("webSocketDebuggerUrl") or "")
        tab_id = str(target.get("id") or "")
        if not ws_url or not tab_id:
            raise CDPError("Selected tab has no DevTools WebSocket URL.")
        if self.client is not None and self.active_tab_id == tab_id and not self.client.closed:
            return
        if self.client is not None:
            self.client.close()
        client = CDPClient(ws_url, timeout=15.0)
        client.call("Page.enable")
        client.call("Runtime.enable")
        client.call("Log.enable")
        client.call("Network.enable")
        if self.source == "workspace":
            client.call(
                "Emulation.setDeviceMetricsOverride",
                {"width": 1280, "height": 900, "deviceScaleFactor": 1, "mobile": False},
            )
        self.client = client
        self.active_tab_id = tab_id

    def connect(
        self, *, source: str, user_data_dir: str | None = None, cdp_endpoint: str | None = None,
    ) -> list[dict[str, Any]]:
        if source == "workspace":
            if self.source == "workspace" and self._is_alive():
                targets = _list_page_targets(self.http_base)
                if targets:
                    if not self.client or self.client.closed:
                        self._attach_tab(targets[0])
                    return targets
            self.close()
            exe = _find_browser_executable()
            if not exe:
                raise CDPError(
                    "No Chromium/Chrome executable found. Install Google Chrome or Chromium, "
                    "or set TARS_BROWSER_EXECUTABLE to the browser binary path."
                )
            profile_dir = tempfile.mkdtemp(prefix="tars-browser-")
            proc = subprocess.Popen(
                [
                    exe,
                    "--headless=new",
                    "--remote-debugging-port=0",
                    f"--user-data-dir={profile_dir}",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--disable-gpu",
                    "--disable-extensions",
                    "--disable-background-networking",
                    "--window-size=1280,900",
                    "about:blank",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self.process = proc
            self.profile_dir = profile_dir
            self.source = "workspace"
            port_file = Path(profile_dir) / "DevToolsActivePort"
            deadline = time.monotonic() + 12.0
            port_str = ""
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    self.close()
                    raise CDPError(f"Headless browser exited immediately (code {proc.returncode}).")
                if port_file.is_file():
                    lines = port_file.read_text(encoding="utf-8", errors="replace").splitlines()
                    if lines and lines[0].strip().isdigit():
                        port_str = lines[0].strip()
                        break
                time.sleep(0.05)
            if not port_str:
                self.close()
                raise CDPError("Timed out waiting for headless browser DevToolsActivePort.")
            self.http_base = f"http://127.0.0.1:{port_str}"
            targets = self._wait_for_page_target()
            self._attach_tab(targets[0])
            return targets

        if source == "cdp":
            if not cdp_endpoint or not cdp_endpoint.strip():
                raise CDPError("source='cdp' requires cdp_endpoint.")
            self.close()
            self.source = "cdp"
            self.http_base = _cdp_http_base(cdp_endpoint)
            targets = _list_page_targets(self.http_base)
            if len(targets) == 1:
                self._attach_tab(targets[0])
            return targets

        if source == "chrome":
            base_dir = Path(user_data_dir).expanduser() if user_data_dir else _default_chrome_user_data_dir()
            http_base = ""
            if base_dir and (base_dir / "DevToolsActivePort").is_file():
                lines = (base_dir / "DevToolsActivePort").read_text(encoding="utf-8", errors="replace").splitlines()
                if lines and lines[0].strip().isdigit():
                    http_base = f"http://127.0.0.1:{lines[0].strip()}"
            if not http_base:
                try:
                    _http_json("http://127.0.0.1:9222/json/version", timeout=1.0)
                    http_base = "http://127.0.0.1:9222"
                except (OSError, urllib.error.URLError, ValueError) as exc:
                    raise CDPError(
                        "Chrome remote debugging is not available. Enable it at "
                        "chrome://inspect/#remote-debugging, or call browser_connect(source='workspace') "
                        "to launch an isolated headless browser."
                    ) from exc
            self.close()
            self.source = "chrome"
            self.http_base = http_base
            targets = _list_page_targets(self.http_base)
            if len(targets) == 1:
                self._attach_tab(targets[0])
            return targets

        raise CDPError(f"Unknown browser source: {source!r}")

    def _wait_for_page_target(self) -> list[dict[str, Any]]:
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            try:
                targets = _list_page_targets(self.http_base)
                if targets:
                    return targets
            except (OSError, urllib.error.URLError, ValueError):
                pass
            time.sleep(0.05)
        raise CDPError("Headless browser started but exposed no page tab.")

    def require_client(self) -> CDPClient:
        if not self._is_alive() or self.client is None or self.client.closed:
            raise CDPError(
                "No active browser tab. Call browser_connect(source='workspace') to start an "
                "isolated headless browser (or source='chrome'/'cdp'), then select a tab if multiple exist."
            )
        return self.client

    def eval_js(self, expression: str, *, timeout: float = 15.0) -> Any:
        client = self.require_client()
        result = client.call(
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True, "awaitPromise": True},
            timeout=timeout,
        )
        if "exceptionDetails" in result:
            details = result["exceptionDetails"]
            exc = details.get("exception") if isinstance(details, dict) else None
            msg = (exc.get("description") if isinstance(exc, dict) else None) or str(details)
            raise CDPError(f"Page script error: {msg}")
        remote = result.get("result") or {}
        return remote.get("value")


def _cleanup_all_sessions() -> None:
    with _SESSIONS_LOCK:
        sessions = list(_SESSIONS.values())
        _SESSIONS.clear()
    for sess in sessions:
        sess.close()


atexit.register(_cleanup_all_sessions)


def _session_for_state(state: dict[str, Any] | None) -> _BrowserSession:
    key = str((state or {}).get("session_id") or (state or {}).get("id") or "default")
    with _SESSIONS_LOCK:
        sess = _SESSIONS.get(key)
        if sess is None:
            sess = _BrowserSession()
            _SESSIONS[key] = sess
        return sess


def _wait_for_ready(session: _BrowserSession, *, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            ready = session.eval_js("document.readyState", timeout=3.0)
            if ready in {"interactive", "complete"}:
                break
        except CDPError:
            pass
        time.sleep(0.08)
    if session.client:
        session.client.drain_events(duration=0.25)


def _wait_for_url_match(session: _BrowserSession, pattern: str, *, timeout: float = 8.0) -> str:
    deadline = time.monotonic() + timeout
    current = ""
    while time.monotonic() < deadline:
        current = str(session.eval_js("window.location.href", timeout=3.0) or "")
        if current == pattern or fnmatch.fnmatch(current, pattern):
            return current
        time.sleep(0.1)
    return current


def execute_local_browser_tool(
    name: str,
    args: dict[str, Any],
    cwd: str,
    state: dict[str, Any] | None,
    call_id: str,
) -> str:
    """Execute a browser_* tool locally via headless Chromium/CDP."""
    session = _session_for_state(state)
    with session.lock:
        try:
            if name == "browser_connect":
                source = str(args.get("source") or "workspace").strip().lower()
                targets = session.connect(
                    source=source,
                    user_data_dir=args.get("user_data_dir"),
                    cdp_endpoint=args.get("cdp_endpoint"),
                )
                return f"Connected to {source} browser.\n{format_tabs(targets, session.active_tab_id)}"

            if name == "browser_tabs":
                if not session.http_base:
                    raise CDPError("No browser connected. Call browser_connect(source='workspace') first.")
                targets = _list_page_targets(session.http_base)
                return format_tabs(targets, session.active_tab_id)

            if name == "browser_select_tab":
                tab_id = str(args.get("tab_id") or "").strip()
                if not session.http_base:
                    raise CDPError("No browser connected. Call browser_connect first.")
                targets = _list_page_targets(session.http_base)
                match = next((t for t in targets if str(t.get("id") or "") == tab_id), None)
                if match is None:
                    raise CDPError(f"Tab '{tab_id}' not found.\n{format_tabs(targets, session.active_tab_id)}")
                session._attach_tab(match)
                return f"Selected tab {tab_id}: {match.get('title') or '(untitled)'} — {match.get('url') or ''}"

            if name == "browser_navigate":
                if args.get("cdp_endpoint") and not session.client:
                    targets = session.connect(source="cdp", cdp_endpoint=str(args["cdp_endpoint"]))
                    if len(targets) != 1:
                        return "Multiple tabs found; select one with browser_select_tab.\n" + format_tabs(
                            targets, session.active_tab_id
                        )
                url = str(args.get("url") or "").strip()
                if not url.startswith(("http://", "https://", "about:")):
                    raise CDPError(f"URL must start with http:// or https://: {url}")
                client = session.require_client()
                nav = client.call("Page.navigate", {"url": url}, timeout=20.0)
                if nav.get("errorText"):
                    raise CDPError(f"Navigation failed: {nav['errorText']}")
                _wait_for_ready(session, timeout=12.0)
                return format_snapshot(session.eval_js(SNAPSHOT_JS))

            if name == "browser_snapshot":
                session.require_client().drain_events(duration=0.05)
                return format_snapshot(session.eval_js(SNAPSHOT_JS))

            if name == "browser_click":
                before_url = str(session.eval_js("window.location.href") or "")
                res = session.eval_js(click_js(args.get("selector"), args.get("text")))
                if not isinstance(res, dict) or not res.get("ok"):
                    return f"ERROR: {(res or {}).get('error') or 'Click failed.'}"
                wait_for_url = str(args.get("wait_for_url") or "").strip()
                if wait_for_url:
                    _wait_for_url_match(session, wait_for_url)
                _wait_for_ready(session, timeout=5.0)
                snap = session.eval_js(SNAPSHOT_JS)
                after_url = str(snap.get("url") or "")
                if args.get("snapshot") or after_url != before_url:
                    return format_snapshot(snap)
                alerts = snap.get("alerts") or []
                msg = f"Clicked {res.get('tag')} {res.get('label')!r}. URL: {after_url}"
                if alerts:
                    msg += "\nMessages: " + " | ".join(alerts)
                return msg

            if name == "browser_type":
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
                if wait_for_url:
                    _wait_for_url_match(session, wait_for_url)
                if session.client:
                    session.client.drain_events(duration=0.2)
                snap = session.eval_js(SNAPSHOT_JS)
                after_url = str(snap.get("url") or "")
                if args.get("snapshot") or after_url != before_url:
                    return format_snapshot(snap)
                parts = [f"Updated {res.get('tag')}. URL: {after_url}"]
                if res.get("validationMessage"):
                    parts.append(f"Validation: {res['validationMessage']}")
                if snap.get("alerts"):
                    parts.append("Messages: " + " | ".join(snap["alerts"]))
                return "\n".join(parts)

            if name == "browser_scroll":
                delta_y = int(args.get("delta_y") or 600)
                session.eval_js(f"window.scrollBy(0, {delta_y})")
                if session.client:
                    session.client.drain_events(duration=0.1)
                return format_snapshot(session.eval_js(SNAPSHOT_JS))

            if name == "browser_screenshot":
                client = session.require_client()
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
                out_path = (out_dir / f"shot-{int(time.time() * 1000)}.png").resolve()
                out_path.write_bytes(raw)
                data_url = f"data:image/png;base64,{encoded}"
                receipt = image_receipt(data_url, str(out_path))
                if state is not None and call_id:
                    state.setdefault("_turn_viewed_images", {})[call_id] = data_url
                snap = session.eval_js(SNAPSHOT_JS)
                return f"Saved screenshot to {out_path}\n{receipt}\n\n{format_snapshot(snap)}"

            if name == "browser_console":
                client = session.require_client()
                client.drain_events(duration=0.1)
                return "\n".join(client.console_lines[-100:]) if client.console_lines else "No console messages or page errors recorded."

            if name == "browser_network":
                client = session.require_client()
                client.drain_events(duration=0.1)
                return "\n".join(client.network_lines[-100:]) if client.network_lines else "No network requests recorded."

            if name == "browser_download":
                client = session.require_client()
                target_path = Path(_resolve_path(str(args["path"]), cwd)).resolve()
                url = str(args.get("url") or "").strip()
                if not url:
                    url = str(session.eval_js(find_link_href_js(args.get("selector"), args.get("text"))) or "").strip()
                if not url.startswith(("http://", "https://")):
                    raise CDPError("browser_download requires an observed http(s) URL or a link selector/text.")
                if url not in client.observed_urls and not args.get("selector") and not args.get("text"):
                    raise CDPError(f"URL was not observed in the current browser session: {url}")
                with httpx.Client(timeout=30.0, follow_redirects=True) as http_client:
                    resp = http_client.get(url)
                    resp.raise_for_status()
                    target_path.parent.mkdir(parents=True, exist_ok=True)
                    target_path.write_bytes(resp.content)
                return f"Downloaded {len(resp.content)} bytes from {url} to {target_path}"

            raise CDPError(f"Unsupported browser tool: {name}")
        except (CDPError, OSError, urllib.error.URLError, httpx.HTTPError, ValueError) as exc:
            return f"ERROR: {exc}"
