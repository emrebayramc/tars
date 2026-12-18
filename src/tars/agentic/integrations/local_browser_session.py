"""Browser discovery, Chromium process lifecycle, and CDP target session management."""
from __future__ import annotations

import atexit
import json
import logging
import os
import re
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

from tars.agentic.integrations.cdp_client import CDPClient, CDPError
from tars.agentic.integrations.chrome_extension import ChromeExtensionBridge

_log = logging.getLogger("tars.agentic.integrations.local_browser_session")

_SESSIONS_LOCK = threading.Lock()
_SESSIONS: dict[str, BrowserSession] = {}
_BROWSER_WS_PATH_RE = re.compile(r"^/devtools/browser(?:/[\w-]+)?$")


def _find_browser_executable() -> str | None:
    explicit = (os.environ.get("TARS_BROWSER_EXECUTABLE") or "").strip()
    if explicit:
        if Path(explicit).is_file():
            return explicit
        raise CDPError(f"TARS_BROWSER_EXECUTABLE does not exist or is not a file: {explicit}")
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
    xdg = os.environ.get("XDG_CONFIG_HOME")
    return (Path(xdg) if xdg else home / ".config") / "google-chrome"


def _http_json(url: str, *, timeout: float = 5.0) -> Any:
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _read_devtools_active_port(base_dir: Path) -> str | None:
    port_file = base_dir / "DevToolsActivePort"
    if not port_file.is_file():
        return None
    lines = port_file.read_text(encoding="utf-8", errors="replace").splitlines()
    if len(lines) < 2:
        return None
    port_str, browser_path = lines[0].strip(), lines[1].strip()
    if not port_str.isdigit():
        return None
    port = int(port_str)
    if not (1 <= port <= 65535) or not _BROWSER_WS_PATH_RE.match(browser_path):
        raise CDPError(f"Invalid Chrome debugging endpoint in {port_file}")
    return f"ws://127.0.0.1:{port}{browser_path}"


def _resolve_cdp_endpoint(endpoint: str) -> tuple[str, bool]:
    """Return (ws_url, is_page_direct) for an HTTP(S) or WS(S) CDP endpoint."""
    raw = endpoint.strip().rstrip("/")
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme in {"ws", "wss"} and parsed.hostname:
        return raw, "/devtools/page/" in parsed.path
    if parsed.scheme in {"http", "https"} and parsed.hostname:
        base = f"{parsed.scheme}://{parsed.netloc}"
        version = _http_json(f"{base}/json/version", timeout=5.0)
        ws_url = str(version.get("webSocketDebuggerUrl") or "") if isinstance(version, dict) else ""
        if ws_url:
            return ws_url, False
        raise CDPError(f"CDP endpoint {base}/json/version returned no webSocketDebuggerUrl.")
    raise CDPError(f"Unsupported CDP endpoint: {endpoint}")


def _list_targets_over_cdp(client: CDPClient, *, page_direct: bool) -> list[dict[str, Any]]:
    if page_direct:
        info = client.call(
            "Runtime.evaluate",
            {"expression": "({title: document.title, url: location.href})", "returnByValue": True},
            timeout=5.0,
            session_id=None,
        )
        val = (info.get("result") or {}).get("value") or {}
        return [{
            "id": "page-direct",
            "title": str(val.get("title") or ""),
            "url": str(val.get("url") or ""),
        }]
    resp = client.call(
        "Target.getTargets", {"filter": [{"type": "page"}]}, timeout=8.0, session_id=None,
    )
    infos = resp.get("targetInfos") or []
    return [
        {
            "id": str(t.get("targetId") or ""),
            "title": str(t.get("title") or ""),
            "url": str(t.get("url") or ""),
        }
        for t in infos
        if (
            isinstance(t, dict)
            and t.get("type") == "page"
            and not t.get("subtype")
            and t.get("targetId")
        )
    ]


def _enable_page_domains(client: CDPClient, *, session_id: str | None, is_workspace: bool) -> None:
    client.call("Page.enable", session_id=session_id)
    client.call("Runtime.enable", session_id=session_id)
    client.call("Log.enable", session_id=session_id)
    client.call("Network.enable", session_id=session_id)
    if is_workspace:
        client.call(
            "Emulation.setDeviceMetricsOverride",
            {"width": 1280, "height": 900, "deviceScaleFactor": 1, "mobile": False},
            session_id=session_id,
        )


def _terminate_process(proc: subprocess.Popen, profile_dir: str | None) -> None:
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
    except OSError as exc:
        _log.debug("Browser process shutdown error: %s", exc)
    finally:
        if profile_dir:
            shutil.rmtree(profile_dir, ignore_errors=True)


@dataclass
class BrowserSession:
    source: str = ""
    endpoint: str = ""
    page_direct: bool = False
    process: subprocess.Popen | None = None
    profile_dir: str | None = None
    active_tab_id: str | None = None
    client: CDPClient | None = None
    extension: ChromeExtensionBridge | None = None
    retired: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)

    def close(self) -> None:
        extension, self.extension = self.extension, None
        if extension is not None:
            extension.close()
        client = self.client
        self.client = None
        self.active_tab_id = None
        if client is not None:
            if client.session_id and not client.closed and not self.page_direct:
                try:
                    client.call(
                        "Target.detachFromTarget",
                        {"sessionId": client.session_id},
                        timeout=2.0,
                        session_id=None,
                    )
                except CDPError as exc:
                    _log.debug("Target detach skipped on close: %s", exc)
            client.close()
        proc, prof = self.process, self.profile_dir
        self.process = None
        self.profile_dir = None
        if proc is not None:
            _terminate_process(proc, prof)
        elif prof:
            shutil.rmtree(prof, ignore_errors=True)
        self.endpoint = ""
        self.source = ""
        self.page_direct = False

    def is_alive(self) -> bool:
        if self.source == "extension":
            return self.extension is not None and not self.extension.ended
        if self.process is not None and self.process.poll() is not None:
            return False
        return self.client is not None and not self.client.closed

    def _seed_current_tab_state(self, fallback_url: str | None = None) -> None:
        if self.client is None:
            return
        if fallback_url and fallback_url.startswith(("http://", "https://")):
            self.client.observed_urls.add(fallback_url)
        try:
            tree = self.client.call("Page.getFrameTree", timeout=5.0)
        except CDPError as exc:
            _log.debug("Page.getFrameTree skipped on attach: %s", exc)
            return
        frame = (tree.get("frameTree") or {}).get("frame")
        if isinstance(frame, dict):
            fid = str(frame.get("id") or "")
            if fid:
                self.client.main_frame_id = fid
            url = str(frame.get("url") or "")
            if url.startswith(("http://", "https://")):
                self.client.observed_urls.add(url)

    def attach_tab(self, target_id: str, *, current_url: str | None = None) -> None:
        if not self.is_alive() or self.client is None:
            raise CDPError("No browser connected. Call browser_connect first.")
        if self.page_direct:
            _enable_page_domains(self.client, session_id=None, is_workspace=False)
            self.active_tab_id = target_id
            self._seed_current_tab_state(current_url)
            return
        if self.active_tab_id == target_id and self.client.session_id:
            return
        old_sid = self.client.session_id
        attached = self.client.call(
            "Target.attachToTarget",
            {"targetId": target_id, "flatten": True},
            timeout=10.0,
            session_id=None,
        )
        new_sid = str(attached.get("sessionId") or "")
        if not new_sid:
            raise CDPError("Browser did not grant a target debugging session.")
        try:
            _enable_page_domains(
                self.client, session_id=new_sid, is_workspace=(self.source == "workspace"),
            )
        except BaseException:
            try:
                self.client.call(
                    "Target.detachFromTarget",
                    {"sessionId": new_sid},
                    timeout=2.0,
                    session_id=None,
                )
            except CDPError as detach_exc:
                _log.debug("Cleanup detach failed: %s", detach_exc)
            raise
        if old_sid:
            try:
                self.client.call(
                    "Target.detachFromTarget",
                    {"sessionId": old_sid},
                    timeout=2.0,
                    session_id=None,
                )
            except CDPError as detach_exc:
                _log.debug("Previous target detach failed: %s", detach_exc)
        self.client.session_id = new_sid
        self.client.clear_tab_state()
        self.active_tab_id = target_id
        self._seed_current_tab_state(current_url)

    def _launch_workspace_browser(
        self,
    ) -> tuple[subprocess.Popen, str, CDPClient, list[dict[str, Any]]]:
        exe = _find_browser_executable()
        if not exe:
            raise CDPError(
                "No Chromium/Chrome executable found. Install Google Chrome or Chromium, "
                "or set TARS_BROWSER_EXECUTABLE to the browser binary path."
            )
        profile_dir = tempfile.mkdtemp(prefix="tars-browser-")
        proc: subprocess.Popen | None = None
        client: CDPClient | None = None
        try:
            proc = subprocess.Popen(
                [
                    exe, "--headless=new", "--remote-debugging-port=0",
                    f"--user-data-dir={profile_dir}", "--no-first-run",
                    "--no-default-browser-check", "--disable-gpu",
                    "--disable-extensions", "--disable-background-networking",
                    "--window-size=1280,900", "about:blank",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            deadline = time.monotonic() + 12.0
            ws_url: str | None = None
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise CDPError(f"Headless browser exited immediately (code {proc.returncode}).")
                ws_url = _read_devtools_active_port(Path(profile_dir))
                if ws_url:
                    break
                time.sleep(0.05)
            if not ws_url:
                raise CDPError("Timed out waiting for headless browser DevToolsActivePort.")
            client = CDPClient(ws_url, timeout=15.0)
            target_deadline = time.monotonic() + 8.0
            targets: list[dict[str, Any]] = []
            while time.monotonic() < target_deadline:
                if proc.poll() is not None:
                    raise CDPError(
                        f"Headless browser exited during startup (code {proc.returncode})."
                    )
                targets = _list_targets_over_cdp(client, page_direct=False)
                if targets:
                    break
                time.sleep(0.05)
            if not targets:
                raise CDPError("Headless browser started but exposed no page tab.")
            return proc, profile_dir, client, targets
        except BaseException:
            if client is not None:
                client.close()
            if proc is not None:
                _terminate_process(proc, profile_dir)
            else:
                shutil.rmtree(profile_dir, ignore_errors=True)
            raise

    def connect(
        self,
        *,
        source: str,
        user_data_dir: str | None = None,
        cdp_endpoint: str | None = None,
    ) -> list[dict[str, Any]]:
        if source == "extension":
            if user_data_dir or cdp_endpoint:
                raise CDPError("source='extension' accepts no profile or CDP endpoint.")
            if self.source == "extension" and self.extension is not None:
                self.extension.status()
                if not self.extension.ended:
                    return []
            self.close()
            self.extension = ChromeExtensionBridge()
            self.source = "extension"
            return []
        if self.source == "extension" and source in {"workspace", "chrome", "cdp"}:
            self.close()
        if source == "workspace":
            if self.source == "workspace" and self.is_alive() and self.client is not None:
                targets = _list_targets_over_cdp(self.client, page_direct=False)
                if targets:
                    if not self.client.session_id:
                        self.attach_tab(targets[0]["id"], current_url=targets[0].get("url"))
                    return targets
            proc, profile_dir, client, targets = self._launch_workspace_browser()
            try:
                attached = client.call(
                    "Target.attachToTarget",
                    {"targetId": targets[0]["id"], "flatten": True},
                    timeout=10.0,
                    session_id=None,
                )
                sid = str(attached.get("sessionId") or "")
                if not sid:
                    raise CDPError("Headless browser did not grant a target debugging session.")
                _enable_page_domains(client, session_id=sid, is_workspace=True)
                client.session_id = sid
            except BaseException:
                client.close()
                _terminate_process(proc, profile_dir)
                raise
            self.close()
            self.source = "workspace"
            self.endpoint = client.ws_url
            self.page_direct = False
            self.process = proc
            self.profile_dir = profile_dir
            self.client = client
            self.active_tab_id = targets[0]["id"]
            self._seed_current_tab_state(targets[0].get("url"))
            return targets

        if source == "cdp":
            if not cdp_endpoint or not cdp_endpoint.strip():
                raise CDPError("source='cdp' requires cdp_endpoint.")
            ws_url, page_direct = _resolve_cdp_endpoint(cdp_endpoint)
            new_client = CDPClient(ws_url, timeout=15.0)
            try:
                targets = _list_targets_over_cdp(new_client, page_direct=page_direct)
            except BaseException:
                new_client.close()
                raise
            self.close()
            self.source = "cdp"
            self.endpoint = cdp_endpoint.strip()
            self.page_direct = page_direct
            self.client = new_client
            if len(targets) == 1:
                self.attach_tab(targets[0]["id"], current_url=targets[0].get("url"))
            return targets

        if source == "chrome":
            explicit_dir = bool(user_data_dir and user_data_dir.strip())
            base_dir = (
                Path(user_data_dir).expanduser()
                if explicit_dir
                else _default_chrome_user_data_dir()
            )
            ws_url = _read_devtools_active_port(base_dir) if base_dir else None
            if not ws_url and not explicit_dir:
                try:
                    ws_url, _ = _resolve_cdp_endpoint("http://127.0.0.1:9222")
                except (CDPError, OSError, urllib.error.URLError, ValueError) as exc:
                    raise CDPError(
                        "Chrome remote debugging is not available. Enable it at "
                        "chrome://inspect/#remote-debugging, or call "
                        "browser_connect(source='workspace') to launch a headless browser."
                    ) from exc
            if not ws_url:
                raise CDPError(
                    f"Chrome remote debugging is not available in {base_dir}. Enable remote "
                    "debugging at chrome://inspect/#remote-debugging for that profile, then retry."
                )
            new_client = CDPClient(ws_url, timeout=15.0)
            try:
                targets = _list_targets_over_cdp(new_client, page_direct=False)
            except BaseException:
                new_client.close()
                raise
            self.close()
            self.source = "chrome"
            self.endpoint = ws_url
            self.page_direct = False
            self.client = new_client
            if len(targets) == 1:
                self.attach_tab(targets[0]["id"], current_url=targets[0].get("url"))
            return targets

        raise CDPError(f"Unknown browser source: {source!r}")

    def list_targets(self) -> list[dict[str, Any]]:
        if not self.is_alive() or self.client is None:
            raise CDPError("No browser connected. Call browser_connect(source='workspace') first.")
        return _list_targets_over_cdp(self.client, page_direct=self.page_direct)

    def require_tab_client(self) -> CDPClient:
        if (
            not self.is_alive()
            or self.client is None
            or (not self.page_direct and not self.client.session_id)
        ):
            raise CDPError(
                "No active browser tab. Call browser_connect(source='workspace') to start an "
                "isolated headless browser (or source='chrome'/'cdp'), then select a tab if needed."
            )
        return self.client

    def eval_js(self, expression: str, *, timeout: float = 15.0) -> Any:
        client = self.require_tab_client()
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


def revoke_extension_share(session_id: str) -> None:
    # The dispatcher holds the session lock while waiting for Chrome.
    with _SESSIONS_LOCK:
        session = _SESSIONS.get(session_id)
        bridge = session.extension if session is not None else None
    if bridge is not None:
        bridge.end("The TARS turn was cancelled.")


def close_browser_session(session_id: str) -> None:
    if not session_id:
        return
    with _SESSIONS_LOCK:
        sess = _SESSIONS.pop(session_id, None)
        if sess is not None:
            sess.retired = True
    if sess is not None:
        # Wake an in-flight extension action before waiting for serial dispatch.
        if sess.extension is not None:
            sess.extension.close()
        with sess.lock:
            sess.close()


def close_all_browser_sessions() -> None:
    with _SESSIONS_LOCK:
        sessions = list(_SESSIONS.values())
        for sess in sessions:
            sess.retired = True
        _SESSIONS.clear()
    for sess in sessions:
        if sess.extension is not None:
            sess.extension.close()
        with sess.lock:
            sess.close()


atexit.register(close_all_browser_sessions)


def session_for_state(state: dict[str, Any] | None) -> BrowserSession:
    key = str((state or {}).get("session_id") or (state or {}).get("id") or "default")
    with _SESSIONS_LOCK:
        if isinstance(state, dict) and state.get("_session_deleted"):
            raise CDPError("Session was deleted; browser tools cannot start.")
        sess = _SESSIONS.get(key)
        if sess is None or sess.retired:
            sess = BrowserSession()
            _SESSIONS[key] = sess
        return sess
