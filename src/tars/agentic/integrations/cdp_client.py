"""Minimal stdlib RFC 6455 WebSocket and Chrome DevTools Protocol (CDP) client."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import ssl
import struct
import threading
import time
import urllib.parse
from typing import Any

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_MAX_LOG_LINES = 500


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
        if parsed.scheme == "wss":
            ctx = ssl.create_default_context()
            raw = ctx.wrap_socket(raw, server_hostname=parsed.hostname)
        self._sock = raw
        self._sock.settimeout(timeout)
        self._buf = bytearray()

        key = base64.b64encode(os.urandom(16)).decode("ascii")
        host_header = f"{parsed.hostname}:{port}" if parsed.port else parsed.hostname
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
        if not lines or " 101 " not in lines[0]:
            raise CDPError(f"CDP WebSocket handshake rejected: {lines[0] if lines else ''}")
        expected = base64.b64encode(hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()).decode("ascii")
        headers = {
            k.strip().lower(): v.strip()
            for line in lines[1:]
            if ":" in line
            for k, v in [line.split(":", 1)]
        }
        if headers.get("sec-websocket-accept") != expected:
            raise CDPError("CDP WebSocket handshake accept mismatch")

    def _read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise CDPError("CDP WebSocket connection closed")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _send_frame(self, opcode: int, payload: bytes) -> None:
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
        self._sock.sendall(bytes(header) + masked)

    def send_text(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"))

    def recv_text(self, *, timeout: float) -> str:
        self._sock.settimeout(timeout)
        fragments: list[bytes] = []
        while True:
            b1, b2 = self._read_exact(2)
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if masked else b""
            payload = self._read_exact(length) if length else b""
            if masked:
                payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
            if opcode == 0x8:
                raise CDPError("CDP WebSocket closed by browser")
            if opcode == 0x9:
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            if opcode in {0x0, 0x1, 0x2}:
                fragments.append(payload)
                if fin:
                    return b"".join(fragments).decode("utf-8", errors="replace")

    def close(self) -> None:
        try:
            self._send_frame(0x8, b"")
        except OSError:
            pass
        try:
            self._sock.close()
        except OSError:
            pass


def _push_bounded(lines: list[str], line: str) -> None:
    lines.append(line)
    if len(lines) > _MAX_LOG_LINES:
        del lines[: len(lines) - _MAX_LOG_LINES]


class CDPClient:
    """Synchronous JSON-RPC client for a single Chrome DevTools page target."""

    def __init__(self, ws_url: str, *, timeout: float = 15.0) -> None:
        self.ws_url = ws_url
        self._ws = _WebSocket(ws_url, timeout=timeout)
        self._lock = threading.Lock()
        self._next_id = 1
        self._closed = False
        self.console_lines: list[str] = []
        self.network_lines: list[str] = []
        self.observed_urls: set[str] = set()
        self._request_methods: dict[str, str] = {}

    @property
    def closed(self) -> bool:
        return self._closed

    def _record_event(self, method: str, params: dict[str, Any]) -> None:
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
            if req_id:
                self._request_methods[req_id] = req_method
                if len(self._request_methods) > 1000:
                    self._request_methods.pop(next(iter(self._request_methods)))
            url = str(req.get("url") or "")
            if url.startswith(("http://", "https://")):
                self.observed_urls.add(url)
        elif method == "Network.responseReceived":
            req_id = str(params.get("requestId") or "")
            resp = params.get("response") or {}
            status = resp.get("status", "?")
            url = str(resp.get("url") or "")
            req_method = self._request_methods.get(req_id, "GET")
            if url.startswith(("http://", "https://")):
                self.observed_urls.add(url)
            _push_bounded(self.network_lines, f"{ts} {status} {req_method} {url}")
        elif method == "Network.loadingFailed":
            req_id = str(params.get("requestId") or "")
            err = str(params.get("errorText") or "failed")
            req_method = self._request_methods.get(req_id, "GET")
            _push_bounded(self.network_lines, f"{ts} FAILED {req_method} ({err})")

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float = 20.0,
    ) -> dict[str, Any]:
        with self._lock:
            if self._closed:
                raise CDPError("Browser connection is closed; call browser_connect again.")
            msg_id = self._next_id
            self._next_id += 1
            payload = {"id": msg_id, "method": method, "params": params or {}}
            try:
                self._ws.send_text(json.dumps(payload))
            except OSError as exc:
                self._closed = True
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
                    raise CDPError(f"CDP connection lost during '{method}': {exc}") from exc
                try:
                    message = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                if "method" in message and "id" not in message:
                    self._record_event(str(message["method"]), message.get("params") or {})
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
                return
            deadline = time.monotonic() + duration
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return
                try:
                    raw = self._ws.recv_text(timeout=remaining)
                except TimeoutError:
                    return
                except (OSError, CDPError):
                    self._closed = True
                    return
                try:
                    message = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(message, dict) and "method" in message and "id" not in message:
                    self._record_event(str(message["method"]), message.get("params") or {})

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._ws.close()
