"""Minimal stdlib RFC 6455 WebSocket and Chrome DevTools Protocol (CDP) client."""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import socket
import ssl
import struct
import threading
import time
import urllib.parse
from typing import Any

_log = logging.getLogger("tars.agentic.integrations.cdp_client")

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_MAX_LOG_LINES = 500
_MAX_FRAME_BYTES = 128 * 1024 * 1024
_UNSET = object()


class CDPError(RuntimeError):
    """Raised on WebSocket or Chrome DevTools Protocol failures."""


class _WebSocket:
    """Synchronous RFC 6455 client over stdlib sockets (for local/explicit CDP)."""

    def __init__(self, url: str, *, timeout: float = 15.0) -> None:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in {"ws", "wss"} or not parsed.hostname:
            raise CDPError(f"Invalid WebSocket URL: {url}")
        port = parsed.port or (443 if parsed.scheme == "wss" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        raw = socket.create_connection((parsed.hostname, port), timeout=timeout)
        try:
            if parsed.scheme == "wss":
                ctx = ssl.create_default_context()
                ctx.minimum_version = ssl.TLSVersion.TLSv1_2
                raw = ctx.wrap_socket(raw, server_hostname=parsed.hostname)
            self._sock = raw
            self._sock.settimeout(timeout)
            self._buf = bytearray()
            self._fragments: list[bytes] = []
            self._closed = False

            key = base64.b64encode(os.urandom(16)).decode("ascii")
            host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
            host_header = f"{host}:{port}" if parsed.port else host
            request = (
                f"GET {path} HTTP/1.1\r\n"
                f"Host: {host_header}\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\n"
                "Sec-WebSocket-Version: 13\r\n\r\n"
            ).encode("ascii")
            self._sock.sendall(request)

            header_end = -1
            while header_end < 0:
                chunk = self._sock.recv(4096)
                if not chunk:
                    raise CDPError("CDP WebSocket closed during handshake")
                self._buf.extend(chunk)
                header_end = self._buf.find(b"\r\n\r\n")
                if len(self._buf) > 65536 and header_end < 0:
                    raise CDPError("CDP WebSocket handshake header too large")

            header_bytes = bytes(self._buf[:header_end])
            del self._buf[: header_end + 4]
            lines = header_bytes.decode("latin1").split("\r\n")
            status_parts = lines[0].split(" ", 2) if lines else []
            if (
                len(status_parts) < 2
                or not status_parts[0].startswith("HTTP/")
                or status_parts[1] != "101"
            ):
                raise CDPError(f"CDP WebSocket handshake rejected: {lines[0] if lines else ''}")
            expected = base64.b64encode(
                hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()
            ).decode("ascii")
            headers = {
                k.strip().lower(): v.strip()
                for line in lines[1:]
                if ":" in line
                for k, v in [line.split(":", 1)]
            }
            if headers.get("sec-websocket-accept") != expected:
                raise CDPError("CDP WebSocket handshake accept mismatch")
        except BaseException:
            raw.close()
            raise

    def _fill_buffer(self, min_bytes: int, deadline: float) -> None:
        while len(self._buf) < min_bytes:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("CDP WebSocket read timed out")
            self._sock.settimeout(remaining)
            chunk = self._sock.recv(max(4096, min_bytes - len(self._buf)))
            if not chunk:
                raise CDPError("CDP WebSocket connection closed")
            self._buf.extend(chunk)

    def _read_frame(self, deadline: float) -> tuple[bool, int, bytes]:
        """Parse one complete frame without consuming `_buf` until all bytes arrive."""
        self._fill_buffer(2, deadline)
        b1, b2 = self._buf[0], self._buf[1]
        pos = 2
        fin = bool(b1 & 0x80)
        opcode = b1 & 0x0F
        masked = bool(b2 & 0x80)
        length = b2 & 0x7F
        if length == 126:
            self._fill_buffer(pos + 2, deadline)
            length = struct.unpack("!H", self._buf[pos : pos + 2])[0]
            pos += 2
        elif length == 127:
            self._fill_buffer(pos + 8, deadline)
            length = struct.unpack("!Q", self._buf[pos : pos + 8])[0]
            pos += 8
        if length > _MAX_FRAME_BYTES:
            raise CDPError(f"CDP WebSocket frame exceeds size limit ({length} bytes)")
        mask = b""
        if masked:
            self._fill_buffer(pos + 4, deadline)
            mask = bytes(self._buf[pos : pos + 4])
            pos += 4
        if length:
            self._fill_buffer(pos + length, deadline)
            payload = bytes(self._buf[pos : pos + length])
            pos += length
        else:
            payload = b""
        del self._buf[:pos]
        if masked:
            payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        return fin, opcode, payload

    def _send_frame(self, opcode: int, payload: bytes, *, timeout: float = 15.0) -> None:
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray([0x80 | (opcode & 0x0F)])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self._sock.settimeout(max(0.05, timeout))
        self._sock.sendall(bytes(header) + masked)

    def send_text(self, text: str, *, timeout: float = 15.0) -> None:
        self._send_frame(0x1, text.encode("utf-8"), timeout=timeout)

    def recv_text(self, *, timeout: float) -> str:
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            fin, opcode, payload = self._read_frame(deadline)
            if opcode == 0x8:
                raise CDPError("CDP WebSocket closed by browser")
            if opcode == 0x9:
                pong_timeout = max(0.05, min(5.0, deadline - time.monotonic()))
                try:
                    self._send_frame(0xA, payload, timeout=pong_timeout)
                except OSError as exc:
                    raise CDPError(f"CDP WebSocket pong send failed: {exc}") from exc
                continue
            if opcode == 0xA:
                continue
            if opcode in {0x0, 0x1, 0x2}:
                self._fragments.append(payload)
                if fin:
                    text = b"".join(self._fragments).decode("utf-8", errors="replace")
                    self._fragments.clear()
                    return text

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self._sock.fileno() != -1:
                try:
                    self._send_frame(0x8, b"", timeout=1.0)
                except OSError as exc:
                    _log.debug("CDP WebSocket close frame skipped: %s", exc)
        finally:
            self._sock.close()


def _push_bounded(lines: list[str], line: str) -> None:
    lines.append(line)
    if len(lines) > _MAX_LOG_LINES:
        del lines[: len(lines) - _MAX_LOG_LINES]


class CDPClient:
    """Synchronous JSON-RPC client for a Chrome DevTools browser or page target."""

    def __init__(self, ws_url: str, *, timeout: float = 15.0) -> None:
        self.ws_url = ws_url
        self._ws = _WebSocket(ws_url, timeout=timeout)
        self._lock = threading.Lock()
        self._next_id = 1
        self._closed = False
        self.session_id: str | None = None
        self.main_frame_id: str | None = None
        self.current_loader_id: str | None = None
        self.finished_loader_ids: set[str] = set()
        self.nav_started_events = 0
        self.load_events = 0
        self.console_lines: list[str] = []
        self.network_lines: list[str] = []
        self.observed_urls: set[str] = set()
        self._request_info: dict[str, tuple[str, str]] = {}

    @property
    def closed(self) -> bool:
        return self._closed

    def clear_tab_state(self) -> None:
        self.main_frame_id = None
        self.current_loader_id = None
        self.finished_loader_ids.clear()
        self.nav_started_events = 0
        self.load_events = 0
        self.console_lines.clear()
        self.network_lines.clear()
        self.observed_urls.clear()
        self._request_info.clear()

    def _mark_loader_finished(self) -> None:
        self.load_events += 1
        if self.current_loader_id:
            if len(self.finished_loader_ids) >= 64:
                self.finished_loader_ids.clear()
            self.finished_loader_ids.add(self.current_loader_id)

    def _record_event(self, method: str, params: dict[str, Any], event_session: str | None) -> None:
        if method == "Target.detachedFromTarget":
            if self.session_id and params.get("sessionId") == self.session_id:
                self.session_id = None
            return
        if self.session_id is not None and event_session != self.session_id:
            return
        if method == "Page.frameNavigated":
            frame = params.get("frame")
            if isinstance(frame, dict) and not frame.get("parentId"):
                fid = str(frame.get("id") or "")
                if fid:
                    self.main_frame_id = fid
                lid = str(frame.get("loaderId") or "")
                if lid:
                    self.current_loader_id = lid
                url = str(frame.get("url") or "")
                if url.startswith(("http://", "https://")):
                    self.observed_urls.add(url)
            return
        if method == "Page.frameStartedLoading":
            fid = str(params.get("frameId") or "")
            if not self.main_frame_id or fid == self.main_frame_id:
                self.nav_started_events += 1
            return
        if method == "Page.loadEventFired":
            self._mark_loader_finished()
            return
        if method == "Page.frameStoppedLoading":
            fid = str(params.get("frameId") or "")
            if self.main_frame_id and fid == self.main_frame_id:
                self._mark_loader_finished()
            return
        ts = time.strftime("%H:%M:%S")
        if method == "Runtime.consoleAPICalled":
            kind = str(params.get("type") or "log")
            args = params.get("args") or []
            parts = []
            for arg in args:
                if not isinstance(arg, dict):
                    continue
                if "value" in arg:
                    parts.append(str(arg["value"]))
                elif arg.get("description"):
                    parts.append(str(arg["description"]))
                elif arg.get("type"):
                    parts.append(f"[{arg['type']}]")
            _push_bounded(self.console_lines, f"{ts} [{kind}] {' '.join(parts)}".strip())
        elif method == "Runtime.exceptionThrown":
            details = params.get("exceptionDetails") or {}
            exc = details.get("exception") or {}
            text = str(exc.get("description") or details.get("text") or "Uncaught exception")
            _push_bounded(self.console_lines, f"{ts} [pageerror] {text.splitlines()[0]}")
        elif method == "Log.entryAdded":
            entry = params.get("entry") or {}
            level = str(entry.get("level") or "info")
            text = str(entry.get("text") or "")
            if text:
                _push_bounded(self.console_lines, f"{ts} [{level}] {text}")
        elif method == "Network.requestWillBeSent":
            req_id = str(params.get("requestId") or "")
            req = params.get("request") or {}
            req_method = str(req.get("method") or "GET")
            url = str(req.get("url") or "")
            if req_id:
                self._request_info[req_id] = (req_method, url)
                if len(self._request_info) > 1000:
                    self._request_info.pop(next(iter(self._request_info)))
            if url.startswith(("http://", "https://")):
                self.observed_urls.add(url)
        elif method == "Network.responseReceived":
            req_id = str(params.get("requestId") or "")
            resp = params.get("response") or {}
            status = resp.get("status", "?")
            url = str(resp.get("url") or "")
            req_method, req_url = self._request_info.get(req_id, ("GET", url))
            display_url = url or req_url
            if display_url.startswith(("http://", "https://")):
                self.observed_urls.add(display_url)
            _push_bounded(self.network_lines, f"{ts} {status} {req_method} {display_url}")
        elif method == "Network.loadingFailed":
            req_id = str(params.get("requestId") or "")
            err = str(params.get("errorText") or "failed")
            req_method, req_url = self._request_info.get(req_id, ("GET", ""))
            suffix = f" {req_url}" if req_url else ""
            _push_bounded(self.network_lines, f"{ts} FAILED {req_method}{suffix} ({err})")

    def _parse_message(self, raw: str) -> dict[str, Any]:
        try:
            message = json.loads(raw)
        except ValueError as exc:
            self._closed = True
            self._ws.close()
            raise CDPError(f"CDP received invalid JSON frame: {exc}") from exc
        if not isinstance(message, dict):
            self._closed = True
            self._ws.close()
            raise CDPError("CDP received non-object JSON frame")
        return message

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float = 20.0,
        session_id: Any = _UNSET,
    ) -> dict[str, Any]:
        with self._lock:
            if self._closed:
                raise CDPError("Browser connection is closed; call browser_connect again.")
            msg_id = self._next_id
            self._next_id += 1
            payload: dict[str, Any] = {"id": msg_id, "method": method, "params": params or {}}
            effective_sid = self.session_id if session_id is _UNSET else session_id
            if effective_sid:
                payload["sessionId"] = effective_sid
            try:
                self._ws.send_text(json.dumps(payload), timeout=timeout)
            except OSError as exc:
                self._closed = True
                self._ws.close()
                raise CDPError(f"CDP send failed: {exc}") from exc

            deadline = time.monotonic() + timeout
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise CDPError(f"CDP call '{method}' timed out after {timeout:.1f}s")
                try:
                    raw = self._ws.recv_text(timeout=remaining)
                except TimeoutError as exc:
                    raise CDPError(f"CDP call '{method}' timed out after {timeout:.1f}s") from exc
                except (OSError, CDPError) as exc:
                    self._closed = True
                    self._ws.close()
                    raise CDPError(f"CDP connection lost during '{method}': {exc}") from exc
                message = self._parse_message(raw)
                if "method" in message and "id" not in message:
                    event_method = str(message["method"])
                    event_params = message.get("params") or {}
                    self._record_event(event_method, event_params, message.get("sessionId"))
                    if (
                        effective_sid
                        and event_method == "Target.detachedFromTarget"
                        and event_params.get("sessionId") == effective_sid
                    ):
                        raise CDPError(
                            f"Browser tab detached during '{method}'; "
                            "reconnect or select another tab."
                        )
                    continue
                if message.get("id") == msg_id:
                    if "error" in message:
                        err = message["error"]
                        detail = err.get("message") if isinstance(err, dict) else str(err)
                        raise CDPError(f"CDP {method} failed: {detail}")
                    result = message.get("result")
                    return result if isinstance(result, dict) else {}

    def drain_events(self, *, duration: float = 0.08) -> None:
        with self._lock:
            if self._closed:
                raise CDPError("Browser connection is closed; call browser_connect again.")
            deadline = time.monotonic() + duration
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return
                try:
                    raw = self._ws.recv_text(timeout=remaining)
                except TimeoutError:
                    return
                except (OSError, CDPError) as exc:
                    self._closed = True
                    self._ws.close()
                    raise CDPError(f"CDP connection lost while reading events: {exc}") from exc
                message = self._parse_message(raw)
                if "method" in message and "id" not in message:
                    self._record_event(
                        str(message["method"]),
                        message.get("params") or {},
                        message.get("sessionId"),
                    )

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self.session_id = None
            self._ws.close()
