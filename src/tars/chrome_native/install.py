"""Explicit per-user source installer: python -m tars.chrome_native.install."""
from __future__ import annotations

import argparse
import hashlib
import os
import shlex
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .protocol import EXTENSION_ID, MAX_MESSAGE, NativeError, decode, encode
from .storage import (
    check_file,
    consent_lock,
    open_directory,
    private_directory,
    read_private,
    user_home,
    write_private,
)

HOST_NAME = "com.tars.chrome"
DESCRIPTION = "TARS Chrome native bootstrap (source installer)"
LAUNCHER_NAME = "native-host"
_LAUNCHER_MARKER = b"#!/bin/sh\n# TARS Chrome native bootstrap source launcher v1\n"
_ENABLED_NAME = "enabled-v1"
_ENABLED_CONTENT = b"native\n"


def path_extension_id(path: Path) -> str:
    """Chromium GenerateIdForPath on macOS: first 16 SHA-256 bytes of POSIX path."""
    digest = hashlib.sha256(os.fsencode(path)).hexdigest()[:32]
    return "".join(chr(ord("a") + int(character, 16)) for character in digest)


def extension_id(folder: Path | None, explicit: str | None) -> str:
    if explicit is not None:
        if not EXTENSION_ID.fullmatch(explicit):
            raise NativeError("Extension ID must be exactly 32 lowercase a–p characters.")
        return explicit
    if folder is None:
        folder = Path(__file__).resolve().parents[3] / "chrome-extension"
    folder = folder.expanduser().resolve(strict=True)
    if not folder.is_dir():
        raise NativeError("Select the unpacked Chrome extension directory.")
    with (folder / "manifest.json").open("rb") as stream:
        manifest = decode(stream.read(MAX_MESSAGE + 1))
    if "key" in manifest:
        raise NativeError("A keyed extension requires its explicit public extension ID.")
    if manifest.get("manifest_version") != 3:
        raise NativeError("Select the unpacked TARS Chrome extension directory.")
    return path_extension_id(folder)


@contextmanager
def chrome_manifest_directory() -> Iterator[int]:
    """Inspect each existing ancestor; never follow links or repair permissions."""
    fd = os.open(user_home(), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    opened = [fd]
    try:
        for name in ("Library", "Application Support", "Google", "Chrome", "NativeMessagingHosts"):
            fd = open_directory(fd, name, 0o700, False)
            opened.append(fd)
        yield fd
    finally:
        for item in reversed(opened):
            os.close(item)


def _existing_launcher(root: int) -> bytes | None:
    try:
        fd = os.open(LAUNCHER_NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=root)
    except FileNotFoundError:
        return None
    try:
        check_file(fd, 0o700)
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(MAX_MESSAGE + 1)
        if len(raw) > MAX_MESSAGE or not raw.startswith(_LAUNCHER_MARKER):
            raise NativeError("Existing native launcher is unrelated; nothing was replaced.")
        return raw
    finally:
        os.close(fd)


def _check_manifest(hosts: int, launcher_path: str) -> None:
    raw = read_private(hosts, HOST_NAME + ".json")
    if raw is None:
        return
    value = decode(raw)
    allowed = value.get("allowed_origins")
    if (set(value) != {"name", "description", "path", "type", "allowed_origins"}
            or value.get("name") != HOST_NAME or value.get("description") != DESCRIPTION
            or value.get("path") != launcher_path or value.get("type") != "stdio"
            or not isinstance(allowed, list) or len(allowed) != 1
            or not isinstance(allowed[0], str) or not allowed[0].startswith("chrome-extension://")
            or not allowed[0].endswith("/") or not EXTENSION_ID.fullmatch(allowed[0][19:-1])):
        raise NativeError("Existing native host manifest is unrelated; nothing was replaced.")


def _launcher() -> bytes:
    # Isolated Python ignores environment injection; -B never creates bytecode.
    # Only public source paths and fixed program text appear in argv or this file.
    source = str(Path(__file__).resolve().parents[2])
    executable = str(Path(sys.executable).absolute())
    program = ("import runpy,sys;sys.path.insert(0," + repr(source) + ");"
               "runpy.run_module('tars.chrome_native',run_name='__main__',alter_sys=True)")
    command = "exec " + shlex.quote(executable) + " -I -B -c " + shlex.quote(program) + ' "$@" 2>/dev/null\n'
    return _LAUNCHER_MARKER + command.encode("utf-8")


def _check_enabled(root: int) -> bool:
    raw = read_private(root, _ENABLED_NAME)
    if raw is None:
        return False
    if raw != _ENABLED_CONTENT:
        raise NativeError("Existing opt-in file is unrecognized; nothing was replaced.")
    return True


def _enable(root: int) -> None:
    # Exclusive creation never replaces even a destination changed after preflight.
    try:
        fd = os.open(_ENABLED_NAME, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                     | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=root)
    except FileExistsError:
        if not _check_enabled(root):
            raise NativeError("Local opt-in file changed; installation stopped safely.") from None
        return
    try:
        os.fchmod(fd, 0o600)
        check_file(fd)
        with os.fdopen(fd, "wb", closefd=False) as stream:
            stream.write(_ENABLED_CONTENT)
            stream.flush()
            os.fsync(fd)
        os.fsync(root)
    finally:
        os.close(fd)


def install(extension: str, *, enable: bool = False) -> None:
    with private_directory() as (path, root), consent_lock(root), chrome_manifest_directory() as hosts:
        if enable:
            _check_enabled(root)
        launcher_path = str(path / LAUNCHER_NAME)
        _existing_launcher(root)
        _check_manifest(hosts, launcher_path)
        launcher = _launcher()
        if len(launcher) > MAX_MESSAGE:
            raise NativeError("Source launcher is too large.")
        manifest = encode({
            "name": HOST_NAME, "description": DESCRIPTION, "path": launcher_path, "type": "stdio",
            "allowed_origins": ["chrome-extension://" + extension + "/"],
        })
        write_private(root, LAUNCHER_NAME, launcher, 0o700)
        write_private(hosts, HOST_NAME + ".json", manifest)
        if enable:
            _enable(root)


def main() -> int:
    parser = argparse.ArgumentParser(description="Install the per-user macOS TARS Chrome native host from source.")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--extension-dir", type=Path,
                           help="Exact unpacked folder loaded in Chrome; defaults to this checkout.")
    selection.add_argument("--extension-id", help="Explicit public Chrome extension ID for a store/keyed extension.")
    parser.add_argument("--enable", action="store_true",
                        help="Persist explicit local-app native bootstrap opt-in after successful installation.")
    args = parser.parse_args()
    try:
        if sys.platform != "darwin":
            raise NativeError("The Chrome native host installer requires macOS.")
        selected = extension_id(args.extension_dir, args.extension_id)
        install(selected, enable=args.enable)
    except NativeError as exc:
        print("Installation stopped: " + str(exc), file=sys.stderr)
        return 1
    except Exception:
        # Do not print exception paths, input data, or existing file contents.
        print("Installation stopped: local native host installation failed safely.", file=sys.stderr)
        return 1
    print("Installed com.tars.chrome for chrome-extension://" + selected + "/")
    if args.enable:
        print("Persistent local-app native bootstrap opt-in enabled.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
