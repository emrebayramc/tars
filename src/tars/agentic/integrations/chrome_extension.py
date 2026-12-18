"""Ephemeral loopback bridge for legacy sharing or human-granted managed tabs.

Chrome owns tab inventory/selection, redirect scope and secret-field filtering.
Managed reads/navigation and opted-in ordinary fills use initial consent; sensitive
or consequential actions retain confirmation. Legacy writes/navigation confirm.
No CDP, arbitrary scripts, unrelated tabs, downloads or persisted credentials.
"""
from __future__ import annotations

import json
import re
import secrets
import select
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from tars.agentic.integrations.cdp_client import CDPError
from tars.agentic.integrations.chrome_pairing_ui import display_pairing, pairing_ui_mode
from tars.agentic.integrations.chrome_native_pairing import NativePairingListener
from tars.agentic.integrations.chrome_extension_scope import managed_grant, web_origin as _web_origin

_EXTENSION_ORIGIN = re.compile(r"chrome-extension://[a-p]{32}\Z")
_PAIR_CODE = re.compile(r"[0-9a-f]{32}\Z")
_MAX_BODY = 131072
_MAX_TEXT = 32000
_ACTION_SECONDS = 29.0  # Include transport time around the 25-second approval window.
_FIELDS: dict[str, dict[str, type]] = {
    "browser_tabs": {},
    "browser_select_tab": {"tab_id": str},
    "browser_snapshot": {},
    "browser_scroll": {"delta_y": int},
    "browser_click": {"selector": str, "text": str, "snapshot": bool},
    "browser_type": {
        "selector": str, "text": str, "value": str, "press_enter": bool,
        "snapshot": bool,
    },
    "browser_navigate": {"url": str, "tab_id": str},
}


class _ProtocolError(Exception):
    def __init__(self, status: int, message: str) -> None:
        self.status = status
        self.message = message
        super().__init__(message)


class _BridgeServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    allow_reuse_address = False

    def __init__(self, bridge: ChromeExtensionBridge) -> None:
        self.bridge = bridge
        self.slots = threading.BoundedSemaphore(8)
        super().__init__(("127.0.0.1", 0), _BridgeHandler)

    def get_request(self) -> tuple[socket.socket, Any]:
        connection, address = super().get_request()
        connection.settimeout(3.0)
        return connection, address

    def process_request(self, request: socket.socket, client_address: Any) -> None:
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request: socket.socket, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class _BridgeHandler(BaseHTTPRequestHandler):
    server: _BridgeServer
    protocol_version = "HTTP/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        # Request logging is deliberately disabled: pairing/auth are ephemeral.
        return

    def handle(self) -> None:
        self.authenticated = False
        # A total connection deadline also bounds slow headers/body reads.
        deadline = threading.Timer(20.0, self._abort_connection)
        deadline.daemon = True
        deadline.start()
        try:
            super().handle()
        finally:
            deadline.cancel()

    def _abort_connection(self) -> None:
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            # A completed connection needs no further cleanup.
            self.connection.close()

    def _validate_headers(self) -> str:
        bridge = self.server.bridge
        if self.headers.get_all("Host", []) != [bridge.host]:
            raise _ProtocolError(403, "Invalid Host.")
        origins = self.headers.get_all("Origin", [])
        if len(origins) != 1 or not _EXTENSION_ORIGIN.fullmatch(origins[0]):
            raise _ProtocolError(403, "Chrome extension Origin required.")
        origin = origins[0]
        with bridge.condition:
            if bridge.extension_origin and origin != bridge.extension_origin:
                raise _ProtocolError(403, "Different extension Origin.")
        return origin

    def _reply(self, status: int, data: dict[str, Any]) -> None:
        encoded = json.dumps(data, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(encoded)
        self.wfile.flush()
        self.close_connection = True

    def _body(self) -> dict[str, Any]:
        if (self.headers.get_all("Transfer-Encoding") is not None
                or len(self.headers.get_all("Content-Type", [])) != 1
                or self.headers.get_content_type() != "application/json"
                or self.headers.get_content_charset("utf-8").lower() != "utf-8"):
            raise _ProtocolError(415, "A bounded UTF-8 JSON body is required.")
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit():
            raise _ProtocolError(400, "Content-Length required.")
        if len(lengths[0]) > 6:
            raise _ProtocolError(413, "Body too large.")
        length = int(lengths[0])
        if not 0 < length <= _MAX_BODY:
            raise _ProtocolError(413, "Body too large or empty.")
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise _ProtocolError(400, "Incomplete body.")
        try:
            body = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeError, RecursionError) as exc:
            raise _ProtocolError(400, "Invalid JSON.") from exc
        if not isinstance(body, dict):
            raise _ProtocolError(400, "JSON object required.")
        return body

    def _disconnected(self) -> bool:
        readable, _, _ = select.select([self.connection], [], [], 0)
        return bool(readable) and self.connection.recv(1, socket.MSG_PEEK) == b""

    def do_POST(self) -> None:
        bridge = self.server.bridge
        try:
            try:
                origin = self._validate_headers()
                if self.path not in {"/pair", "/next", "/authorize", "/result", "/stop"}:
                    raise _ProtocolError(404, "Unknown endpoint.")
                body = self._body()
                if self.path == "/pair":
                    response = bridge.pair(body, origin)
                    self.authenticated = True
                else:
                    bridge.authenticate(body, origin)
                    self.authenticated = True
                    if self.path == "/next":
                        response = bridge.next_action(body, self._disconnected)
                    elif self.path == "/authorize":
                        response = bridge.authorize(body)
                    elif self.path == "/result":
                        response = bridge.result(body)
                    else:
                        if set(body) != {"token"}:
                            raise _ProtocolError(400, "Unexpected stop fields.")
                        bridge.end("The user stopped sharing the tab.")
                        response = {}
                self._reply(200, response)
            except _ProtocolError as exc:
                self._reply(exc.status, {"error": exc.message})
        except (OSError, TimeoutError) as exc:
            if self.authenticated:
                bridge.end("The extension disconnected; the action outcome may be unknown.")
            else:
                self.close_connection = True
            # The connection cannot carry an error response; state records the failure.
            if not isinstance(exc, (ConnectionError, TimeoutError)):
                raise


class ChromeExtensionBridge:
    def __init__(self) -> None:
        ui_mode = pairing_ui_mode()
        self.native_mode = ui_mode == "native"
        self.native: NativePairingListener | None = None
        self.native_grant: tuple[tuple[str, ...], bool] | None = None
        self.condition = threading.Condition()
        self.release_lock = threading.Lock()
        self.released = False
        self.ended = ""
        self.code = secrets.token_hex(16)
        self.token = ""
        self.extension_origin = ""
        self.shared_origin = ""
        self.managed_origins: tuple[str, ...] = ()
        self.allow_fills = False
        self.created = self.last_use = time.monotonic()
        self.last_poll = self.created
        self.polling = False
        self.action: dict[str, Any] | None = None
        self.action_deadline = 0.0
        self.delivered = False
        self.authorized = False
        self.answer: tuple[bool, str] | None = None
        self.server = _BridgeServer(self)
        self.host = f"127.0.0.1:{self.server.server_port}"
        if self.native_mode:
            try:
                self.native = NativePairingListener(self._native_grant)
            except CDPError:
                self.server.server_close()
                self.code = ""
                raise
        self.serving = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.serving.start()
        self.monitor = threading.Thread(target=self._monitor, daemon=True)
        self.monitor.start()
        if not self.native_mode:
            self.ui = threading.Thread(target=self._display_pairing, args=(ui_mode,), daemon=True)
            self.ui.start()

    def _native_grant(self, origins: tuple[str, ...], fills: bool) -> dict[str, str]:
        with self.condition:
            self._expire_locked()
            if self.ended or self.extension_origin:
                return {"error": "Pairing is no longer pending."}
            grant = (origins, fills)
            if self.native_grant is not None and self.native_grant != grant:
                return {"error": "Pairing is already bound to another managed grant."}
            self.native_grant = grant
            return {"pairingCode": f"{self.server.server_port}.{self.code}"}

    def _pairing_pending(self) -> bool:
        with self.condition:
            self._expire_locked()
            return not self.ended and not self.extension_origin

    def _display_pairing(self, mode: str) -> None:
        with self.condition:
            if self.ended or self.extension_origin:
                return
            code = f"{self.server.server_port}.{self.code}"
        try:
            display_pairing(mode, code, self._pairing_pending)
        except CDPError as exc:
            with self.condition:
                if not self.ended and not self.extension_origin:
                    self._end_locked(str(exc))

    def _end_locked(self, reason: str) -> None:
        if not self.ended:
            self.ended = reason
            self.code = self.token = ""
            if self.native is not None:
                self.native.close()
            self.native_grant = None
            self.managed_origins = ()
            self.allow_fills = False
            # A result accepted before /stop belongs to the waiting dispatch.
            self.action = None
            self.condition.notify_all()

    def end(self, reason: str) -> None:
        with self.condition:
            self._end_locked(reason)

    def _expire_locked(self) -> None:
        now = time.monotonic()
        if not self.extension_origin and now - self.created >= 120:
            self._end_locked("Pairing expired.")
        elif self.action is not None and self.answer is None and now >= self.action_deadline:
            self._end_locked("The action timed out; its outcome may be unknown.")
        elif now - self.last_use >= 600:
            self._end_locked("The shared tab was idle for 10 minutes.")
        elif self.extension_origin and now - self.last_poll >= 40:
            self._end_locked("The extension polling connection timed out.")

    def _monitor(self) -> None:
        with self.condition:
            while not self.ended:
                self._expire_locked()
                if not self.ended:
                    self.condition.wait(0.5)
        self._release()

    def _release(self) -> None:
        with self.release_lock:
            if not self.released:
                self.server.shutdown()
                self.server.server_close()
                self.released = True

    def close(self) -> None:
        self.end("The browser session was released.")
        self._release()

    def status(self) -> str:
        with self.condition:
            self._expire_locked()
            if self.ended:
                return self._ended_message()
            self.last_use = time.monotonic()
            if self.extension_origin:
                if self.managed_origins:
                    fills = (
                        "Eligible ordinary fills may skip panel confirmation."
                        if self.allow_fills else "Ordinary fills require Allow once in Chrome."
                    )
                    return (
                        "Connected to a managed Chrome session. No tabs are created by pairing. "
                        "Use browser_tabs for inventory; browser_navigate(url=..., tab_id='new') "
                        "opens and selects a managed tab, or omit tab_id to navigate the selected tab. "
                        "Select only handles returned by browser_tabs. Permitted origins: "
                        + ", ".join(self.managed_origins) + ". " + fills
                        + " Reads/navigation use initial consent. Sensitive/consequential actions retain "
                        "confirmation; secret fields remain blocked. Operator approval policies still apply. "
                        "Confirmation window is 25 seconds; action deadline is 29 seconds. "
                        "Sharing expires after 10 minutes idle or 40 seconds without extension polling."
                    )
                return (
                    "Connected to the Chrome extension. Only tab ID 'shared' is available "
                    f"at origin {self.shared_origin}. Click/type/navigate require user confirmation "
                    "within 25 seconds; action deadline is 29 seconds. Sharing expires after "
                    "10 minutes idle or 40 seconds without extension polling."
                )
            remaining = max(0, int(120 - (time.monotonic() - self.created)))
            if self.native_mode:
                return (
                    "Pending native Chrome pairing for this session. Connect from TARS for Chrome "
                    "on this Mac and approve exact managed HTTPS origins and optional ordinary fills. "
                    "The native host transfers the private code automatically; never request or print it. "
                    "Managed pairing starts with no tabs. "
                    f"Expires in {remaining} seconds. No browser actions are available until paired."
                )
            return (
                "Pending Chrome extension pairing. Use the backend's private local display "
                "to enter the code in TARS for Chrome, then consent to legacy tab sharing or "
                "explicit managed origins and optional ordinary fills. Never print the code or ask "
                "the user to send it to chat. Managed pairing starts with no tabs. "
                f"Expires in {remaining} seconds. No browser actions are available until paired."
            )

    def _ended_message(self) -> str:
        return (
            f"ERROR: Chrome extension sharing ended: {self.ended} "
            "Call browser_connect(source='extension') explicitly to start a new pairing; "
            "do not retry an action with an unknown outcome."
        )

    def pair(self, body: dict[str, Any], origin: str) -> dict[str, Any]:
        with self.condition:
            self._expire_locked()
            if self.ended or self.extension_origin:
                raise _ProtocolError(409, "Pairing is no longer available.")
            code = body.get("code")
            shared = body.get("origin")
            if (not {"code", "origin"} <= set(body)
                    or set(body) - {"code", "origin", "managedOrigins", "allowFills"}
                    or not isinstance(code, str)
                    or not _PAIR_CODE.fullmatch(code) or not secrets.compare_digest(code, self.code)
                    or not isinstance(shared, str)):
                raise _ProtocolError(403, "Invalid pairing request.")
            try:
                canonical = _web_origin(shared)
                managed_origins, allow_fills = managed_grant(body)
            except ValueError as exc:
                raise _ProtocolError(400, "Invalid shared origin or managed grant.") from exc
            if shared != canonical:
                raise _ProtocolError(400, "Shared origin must be a canonical HTTP(S) origin.")
            if self.native_mode and (
                set(body) != {"code", "origin", "managedOrigins", "allowFills"}
                or not managed_origins
                or self.native_grant != (managed_origins, allow_fills)
            ):
                raise _ProtocolError(403, "Pairing must exactly match the native managed grant.")
            self.shared_origin = canonical
            self.managed_origins = managed_origins
            self.allow_fills = allow_fills
            self.extension_origin = origin
            self.token = secrets.token_hex(32)
            self.code = ""
            if self.native is not None:
                self.native.close()
            self.native_grant = None
            self.last_use = self.last_poll = time.monotonic()
            self.condition.notify_all()
            # The ongoing token is returned only on the authenticated pairing channel.
            return {"token": self.token, "managed": True} if managed_origins else {"token": self.token}

    def authenticate(self, body: dict[str, Any], origin: str) -> None:
        with self.condition:
            self._expire_locked()
            token = body.get("token")
            if (self.ended or not self.token or origin != self.extension_origin
                    or not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{64}", token)
                    or not secrets.compare_digest(token, self.token)):
                raise _ProtocolError(403, "Invalid session authentication.")

    def next_action(self, body: dict[str, Any], disconnected: Any) -> dict[str, Any]:
        with self.condition:
            if set(body) != {"token"}:
                raise _ProtocolError(400, "Unexpected polling fields.")
            if self.polling:
                raise _ProtocolError(409, "Only one poll may be active.")
            self.polling = True
            self.last_poll = time.monotonic()
            deadline = self.last_poll + 12
            try:
                while not self.ended:
                    if disconnected():
                        self._end_locked("The extension disconnected during polling.")
                        raise _ProtocolError(410, "Sharing ended.")
                    if self.action is not None and not self.delivered:
                        self.delivered = True  # Never requeue, even if writing the reply fails.
                        return dict(self.action)
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return {}
                    self.condition.wait(min(remaining, 0.25))
                raise _ProtocolError(410, "Sharing ended.")
            finally:
                self.polling = False
                self.last_poll = time.monotonic()

    def authorize(self, body: dict[str, Any]) -> dict[str, Any]:
        with self.condition:
            self._expire_locked()
            if (self.ended or not self.delivered or not self.action or self.authorized
                    or self.answer is not None or set(body) != {"token", "id"}
                    or body["id"] != self.action["id"]
                    or not self._needs_authorization(self.action["name"])):
                raise _ProtocolError(409, "Action is no longer pending.")
            # Recheck admission immediately before Chrome performs a write/open/navigation.
            self._arguments(self.action["name"], self.action["args"])
            self.authorized = True
            return {}

    def result(self, body: dict[str, Any]) -> dict[str, Any]:
        with self.condition:
            self._expire_locked()
            if (set(body) != {"token", "id", "ok", "text"}
                    or not isinstance(body.get("id"), str)
                    or type(body.get("ok")) is not bool or not isinstance(body.get("text"), str)):
                raise _ProtocolError(400, "Invalid result fields.")
            if (self.ended or self.action is None or not self.delivered
                    or body["id"] != self.action["id"] or self.answer is not None):
                raise _ProtocolError(409, "No matching delivered action.")
            if (body["ok"] and not self.authorized
                    and self._needs_authorization(self.action["name"])):
                raise _ProtocolError(409, "No action authorization.")
            text = body["text"]
            # Do not expose an ongoing token even if the extension reflects it in text.
            text = text.replace(self.token, "[redacted]")[:_MAX_TEXT]
            self.answer = (body["ok"], text)
            self.last_use = time.monotonic()
            self.condition.notify_all()
            return {}

    def _needs_authorization(self, name: str) -> bool:
        return name in {"browser_click", "browser_type", "browser_navigate"} or (
            bool(self.managed_origins) and name == "browser_select_tab"
        )

    def _arguments(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        fields = _FIELDS.get(name)
        if fields is None:
            raise CDPError(f"{name} is not supported by the Chrome extension shared-tab bridge.")
        if set(args) - fields.keys() - {"timeout_class", "timeout_seconds"}:
            raise CDPError("Unsupported extension options. No action was dispatched.")
        limits = {"selector": 1000, "text": 1000, "url": 4096, "value": 4000}
        clean: dict[str, Any] = {}
        for key, expected in fields.items():
            if key in args:
                value = args[key]
                if type(value) is not expected or (isinstance(value, str) and len(value) > limits.get(key, 1000)):
                    raise CDPError(f"Invalid extension argument: {key}.")
                clean[key] = value
        if name == "browser_select_tab":
            tab_id = clean.get("tab_id", "")
            if self.managed_origins:
                if not re.fullmatch(r"managed-[1-9][0-9]*", tab_id):
                    raise CDPError("Select a managed tab handle returned by browser_tabs.")
                # Chrome checks membership in the live managed inventory, not just syntax.
            elif tab_id != "shared":
                raise CDPError("Only the explicitly shared tab ID 'shared' may be selected.")
        if name == "browser_type":
            if "value" not in clean:
                raise CDPError("browser_type requires value.")
        if name in {"browser_click", "browser_type"}:
            targets = [clean[key] for key in ("selector", "text") if key in clean]
            if len(targets) != 1 or not targets[0].strip():
                raise CDPError("Provide exactly one selector or visible text for the shared tab.")
        if name == "browser_scroll":
            clean.setdefault("delta_y", 600)
            if abs(clean["delta_y"]) > 10000:
                raise CDPError("Scroll delta exceeds the shared-tab limit.")
        if name == "browser_navigate":
            if "tab_id" in clean and (not self.managed_origins or clean["tab_id"] != "new"):
                raise CDPError("Navigation accepts only tab_id='new' in managed mode; otherwise omit it.")
            try:
                destination = _web_origin(clean.get("url", ""))
            except ValueError as exc:
                raise CDPError("Navigation requires an absolute HTTP(S) URL without credentials.") from exc
            permitted = self.managed_origins or (self.shared_origin,)
            if destination not in permitted:
                raise CDPError("Extension navigation must stay within the human-granted origins.")
        return clean

    def dispatch(self, name: str, args: dict[str, Any]) -> str:
        with self.condition:
            self._expire_locked()
            if self.ended:
                return self._ended_message()
            if name not in _FIELDS:
                raise CDPError(f"{name} is not supported by the Chrome extension shared-tab bridge.")
            if not self.extension_origin:
                return self.status()
            clean = self._arguments(name, args)
            if self.action is not None:
                raise CDPError("An extension action is already in progress.")
            self.last_use = time.monotonic()
            self.action = {"id": secrets.token_hex(16), "name": name, "args": clean}
            self.delivered = False
            self.authorized = False
            self.answer = None
            deadline = self.action_deadline = self.last_use + _ACTION_SECONDS
            self.condition.notify_all()
            while not self.ended and self.answer is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._end_locked("The action timed out; its outcome may be unknown.")
                    break
                self.condition.wait(remaining)
            if self.answer is None:
                return self._ended_message()
            ok, text = self.answer
            self.action = self.answer = None
            return text if ok else f"ERROR: {text}"
