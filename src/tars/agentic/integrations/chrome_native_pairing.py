"""Private, ephemeral native-host rendezvous for one pending Python bridge."""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import socket
import stat
import threading
import time
from collections.abc import Callable
from typing import Any

from tars.agentic.integrations.cdp_client import CDPError
from tars.agentic.integrations.chrome_extension_scope import managed_grant
from tars.agentic.integrations.chrome_pairing_config import native_pairing_directory

_MAX_REQUEST = 8192
_REQUEST_SECONDS = 2.0


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate fields.")
        result[key] = value
    return result


class NativePairingListener:
    """No credentials on disk: the socket name is independent of the pairing code."""

    def __init__(self, grant: Callable[[tuple[str, ...], bool], dict[str, str]]) -> None:
        self.grant = grant
        self.lock = threading.Lock()
        self.closed = False
        self.clients: set[socket.socket] = set()
        self.slot = threading.BoundedSemaphore(1)
        self.directory_fd = -1
        self.identity: tuple[int, int] | None = None
        self.name = f"pending-{secrets.token_hex(16)}.sock"
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            directory = native_pairing_directory()
            self.directory_fd = self._directory(directory)
            # Hold the validated directory open through publication and cleanup.
            before = os.fstat(self.directory_fd)
            self.server.bind(str(directory / self.name))
            entry = os.stat(self.name, dir_fd=self.directory_fd, follow_symlinks=False)
            self.identity = (entry.st_dev, entry.st_ino)
            os.chmod(self.name, 0o600, dir_fd=self.directory_fd)
            secured = os.stat(self.name, dir_fd=self.directory_fd, follow_symlinks=False)
            after = os.stat(directory, follow_symlinks=False)
            if ((before.st_dev, before.st_ino) != (after.st_dev, after.st_ino)
                    or (secured.st_dev, secured.st_ino) != self.identity
                    or not stat.S_ISSOCK(secured.st_mode) or secured.st_uid != os.getuid()
                    or stat.S_IMODE(secured.st_mode) != 0o600):
                raise OSError("Native pairing directory changed.")
            self.server.listen(4)
            self.server.settimeout(0.25)
        except OSError:
            self.close()
            raise CDPError("Native Chrome pairing requires a private local user directory and listener.") from None
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    @staticmethod
    def _directory(directory: Path) -> int:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        try:
            os.mkdir(directory.parent, mode=0o700)
        except FileExistsError:
            # Never repair or follow a pre-existing user-directory symlink.
            pass
        parent = os.open(directory.parent, flags)
        try:
            parent_info = os.fstat(parent)
            if parent_info.st_uid != os.getuid() or stat.S_IMODE(parent_info.st_mode) & 0o022:
                raise OSError("Invalid native pairing owner.")
            try:
                os.mkdir(directory.name, mode=0o700, dir_fd=parent)
            except FileExistsError:
                # Existing directories must already satisfy the private contract.
                pass
            descriptor = os.open(directory.name, flags, dir_fd=parent)
            info = os.fstat(descriptor)
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
                os.close(descriptor)
                raise OSError("Invalid native pairing directory.")
            return descriptor
        finally:
            os.close(parent)

    @staticmethod
    def _reply(client: socket.socket, response: dict[str, str]) -> None:
        client.sendall(json.dumps(response, separators=(",", ":")).encode("utf-8") + b"\n")

    def _serve(self) -> None:
        while True:
            try:
                client, _ = self.server.accept()
            except socket.timeout:
                continue
            except OSError:
                with self.lock:
                    if self.closed:
                        return
                raise
            client.settimeout(_REQUEST_SECONDS)
            with self.lock:
                if self.closed:
                    client.close()
                    return
                self.clients.add(client)
            if not self.slot.acquire(blocking=False):
                client.settimeout(0.25)
                try:
                    self._reply(client, {"error": "Native pairing is busy."})
                except OSError:
                    # The busy peer disconnected; no grant or credential was sent.
                    client.close()
                finally:
                    self._forget(client)
                continue
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _handle(self, client: socket.socket) -> None:
        deadline = time.monotonic() + _REQUEST_SECONDS
        try:
            try:
                response = self._request(client, deadline)
            except (ValueError, UnicodeError, RecursionError, OSError):
                # Never reflect input, private response values or exception details.
                response = {"error": "Native pairing request failed."}
            client.settimeout(max(0.001, deadline - time.monotonic()))
            self._reply(client, response)
        except OSError:
            # A partial reply must not be followed by a second response or retried.
            client.close()
        finally:
            self._forget(client)
            self.slot.release()

    def _request(self, client: socket.socket, deadline: float) -> dict[str, str]:
        raw = bytearray()
        while b"\n" not in raw:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or len(raw) >= _MAX_REQUEST:
                raise ValueError("Request limit.")
            client.settimeout(remaining)
            chunk = client.recv(min(1024, _MAX_REQUEST - len(raw)))
            if not chunk:
                raise ValueError("Incomplete request.")
            raw.extend(chunk)
        line, trailing = bytes(raw).split(b"\n", 1)
        if trailing:
            raise ValueError("One request per connection.")
        body = json.loads(line.decode("utf-8"), object_pairs_hook=_unique_object)
        if not isinstance(body, dict) or set(body) != {"origins", "allowFills"}:
            raise ValueError("Invalid fields.")
        origins = body["origins"]
        if not isinstance(origins, list) or not origins:
            raise ValueError("Managed scope required.")
        scope, fills = managed_grant({
            "origin": origins[0], "managedOrigins": origins, "allowFills": body["allowFills"],
        })
        return self.grant(scope, fills)

    def _forget(self, client: socket.socket) -> None:
        with self.lock:
            self.clients.discard(client)
        client.close()

    def close(self) -> None:
        with self.lock:
            if self.closed:
                return
            self.closed = True
            self.server.close()
            for client in self.clients:
                try:
                    client.shutdown(socket.SHUT_RDWR)
                except OSError:
                    client.close()
            if self.directory_fd >= 0:
                try:
                    if self.identity is not None:
                        try:
                            entry = os.stat(self.name, dir_fd=self.directory_fd, follow_symlinks=False)
                        except FileNotFoundError:
                            entry = None
                        if entry is not None and (entry.st_dev, entry.st_ino) == self.identity:
                            os.unlink(self.name, dir_fd=self.directory_fd)
                finally:
                    os.close(self.directory_fd)
                    self.directory_fd = -1
