#!/usr/bin/env python3
from __future__ import annotations

import argparse
import io
import re
import tarfile
from pathlib import Path

EXPECTED_PUBLIC_ARTIFACTS = {
    "tars-macos-arm64.pkg",
    "tars-setup-windows-x64.exe",
    "tars-linux-x64.tar.gz",
    "tars-linux-x64.deb",
    "tars-linux-x64.rpm",
}

MIN_ARTIFACT_BYTES = 10 * 1024 * 1024

FORBIDDEN_PATH_PARTS = {
    ".aws",
    ".azure",
    ".env",
    ".git",
    ".github",
    ".npmrc",
    ".ssh",
    "__pycache__",
}

FORBIDDEN_FILE_SUFFIXES = {
    ".map",
    ".pem",
    ".pfx",
    ".p12",
    ".key",
    ".ts",
    ".tsx",
    ".py",
    ".pyc",
}

# The bundled server is Python source, with compiled copies and a list of public certificates.
BACKEND_FILE_SUFFIXES = {".py", ".pyc", ".pem"}

FORBIDDEN_FILE_NAMES = {
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    "id_rsa",
    "known_hosts",
    "credentials",
}

SECRET_PATTERNS = [
    re.compile(rb"-----BEGIN (?:RSA |DSA |EC |OPENSSH |)PRIVATE KEY-----"),
    re.compile(rb"(?i)\b(?:OPENAI_API_KEY|AZURE_CLIENT_SECRET|TARS_API_KEY)\s*=\s*['\"]?[A-Za-z0-9_./+=-]{16,}"),
]


def _fail(message: str) -> None:
    raise SystemExit(f"release artifact validation failed: {message}")


def _read_ar_members(path: Path) -> dict[str, bytes]:
    data = path.read_bytes()
    if not data.startswith(b"!<arch>\n"):
        _fail(f"{path.name} is not a valid deb/ar archive")

    members: dict[str, bytes] = {}
    offset = 8
    while offset + 60 <= len(data):
        header = data[offset : offset + 60]
        offset += 60
        name = header[:16].decode("utf-8", "replace").strip().rstrip("/")
        size_text = header[48:58].decode("ascii", "replace").strip()
        try:
            size = int(size_text)
        except ValueError:
            _fail(f"{path.name} has an invalid ar member size")
        members[name] = data[offset : offset + size]
        offset += size + (size % 2)
    return members


def _iter_deb_data_paths(path: Path) -> list[str]:
    members = _read_ar_members(path)
    data_member = next(
        (
            content
            for name, content in members.items()
            if name.startswith("data.tar.")
        ),
        None,
    )
    if data_member is None:
        _fail(f"{path.name} does not contain data.tar payload")

    with tarfile.open(fileobj=io.BytesIO(data_member), mode="r:*") as tar:
        return [member.name for member in tar.getmembers() if not member.isdir()]


def _validate_deb_paths(path: Path) -> None:
    for raw_name in _iter_deb_data_paths(path):
        _validate_payload_path(path, raw_name)


def _validate_payload_path(path: Path, raw_name: str) -> None:
    normalized = raw_name.replace("\\", "/").lower()
    parts = {part for part in normalized.split("/") if part}
    file_name = Path(normalized).name
    suffix = Path(normalized).suffix
    is_declaration_file = normalized.endswith(".d.ts")
    if "/resources/backend/" in normalized and suffix in BACKEND_FILE_SUFFIXES:
        return
    if parts & FORBIDDEN_PATH_PARTS:
        _fail(f"{path.name} contains forbidden path {raw_name!r}")
    if file_name in FORBIDDEN_FILE_NAMES:
        _fail(f"{path.name} contains forbidden file {raw_name!r}")
    if suffix in FORBIDDEN_FILE_SUFFIXES and not is_declaration_file:
        _fail(f"{path.name} contains source/secret-like file {raw_name!r}")
    if "resources/app/src/" in normalized:
        _fail(f"{path.name} contains source directory {raw_name!r}")


def _validate_tar_paths(path: Path) -> None:
    try:
        with tarfile.open(path, mode="r:gz") as archive:
            names = [member.name for member in archive.getmembers() if not member.isdir()]
    except tarfile.TarError:
        _fail(f"{path.name} is not a valid tar.gz archive")

    if "tars-linux-x64/tars" not in names:
        _fail(f"{path.name} does not contain the tars executable")
    for raw_name in names:
        _validate_payload_path(path, raw_name)


def _scan_for_secrets(path: Path) -> None:
    with path.open("rb") as artifact:
        previous = b""
        while True:
            chunk = artifact.read(1024 * 1024)
            if not chunk:
                return
            window = previous + chunk
            for pattern in SECRET_PATTERNS:
                if pattern.search(window):
                    _fail(f"{path.name} contains a secret-like byte pattern")
            previous = window[-256:]


def validate_artifact(path: Path) -> None:
    if path.name not in EXPECTED_PUBLIC_ARTIFACTS:
        _fail(f"unexpected public artifact {path.name!r}")
    if not path.is_file():
        _fail(f"{path.name} is not a file")
    if path.stat().st_size < MIN_ARTIFACT_BYTES:
        _fail(f"{path.name} is unexpectedly small")
    if path.name.endswith(".tar.gz"):
        _validate_tar_paths(path)
    # The workflow checks the paths inside the .pkg on a Mac, which can open it.
    if path.suffix == ".pkg" and path.open("rb").read(4) != b"xar!":
        _fail(f"{path.name} is not a macOS installer package")
    if path.suffix == ".deb":
        _validate_deb_paths(path)
    _scan_for_secrets(path)


def validate_artifacts_dir(artifacts_dir: Path, *, allow_subset: bool = False) -> None:
    artifacts = sorted(path for path in artifacts_dir.iterdir() if path.is_file())
    names = {artifact.name for artifact in artifacts}
    if allow_subset:
        if not names:
            _fail("no release artifacts found")
        extra = sorted(names - EXPECTED_PUBLIC_ARTIFACTS)
        if extra:
            _fail(f"unexpected public artifact(s): {extra}")
    elif names != EXPECTED_PUBLIC_ARTIFACTS:
        missing = sorted(EXPECTED_PUBLIC_ARTIFACTS - names)
        extra = sorted(names - EXPECTED_PUBLIC_ARTIFACTS)
        _fail(f"artifact set mismatch; missing={missing}, extra={extra}")

    for artifact in artifacts:
        validate_artifact(artifact)


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate public TARS release artifacts.")
    parser.add_argument("--artifacts-dir", required=True, type=Path)
    parser.add_argument(
        "--allow-subset",
        action="store_true",
        help="Allow publishing a non-empty subset of expected platform installers.",
    )
    args = parser.parse_args()
    validate_artifacts_dir(args.artifacts_dir, allow_subset=args.allow_subset)


if __name__ == "__main__":
    main()
