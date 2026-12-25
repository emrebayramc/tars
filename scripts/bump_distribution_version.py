#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _replace_once(path: Path, pattern: str, replacement: str) -> None:
    text = path.read_text(encoding="utf-8")
    updated, count = re.subn(pattern, replacement, text, count=1, flags=re.MULTILINE)
    if count != 1:
        raise RuntimeError(f"Expected one match in {path} for {pattern!r}, found {count}")
    path.write_text(updated, encoding="utf-8")


def _update_json_version(path: Path, version: str) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    data["version"] = version
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _update_package_lock(path: Path, version: str) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    data["version"] = version
    data["packages"][""]["version"] = version
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def bump(version: str) -> None:
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?", version):
        raise RuntimeError("version must be semver, for example 0.2.0 or 0.2.0-beta.1")

    _replace_once(
        ROOT / "pyproject.toml",
        r'^(version\s*=\s*)"[0-9A-Za-z._+-]+"',
        rf'\1"{version}"',
    )
    _replace_once(
        ROOT / "src/tars/__init__.py",
        r'^(TARS_BUILD\s*=\s*)"[0-9A-Za-z._+-]+"',
        rf'\1"{version}"',
    )
    _update_json_version(ROOT / "tars-code/package.json", version)
    _update_package_lock(ROOT / "tars-code/package-lock.json", version)


def main() -> None:
    parser = argparse.ArgumentParser(description="Bump all TARS distribution version markers.")
    parser.add_argument("version", help="Semver release version, for example 0.2.0")
    args = parser.parse_args()
    bump(args.version)


if __name__ == "__main__":
    main()
