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


def _update_package_lock(path: Path, package_name: str, version: str) -> None:
    if not path.exists():
        return
    data = json.loads(path.read_text(encoding="utf-8"))
    data["version"] = version
    packages = data.get("packages")
    if isinstance(packages, dict) and "" in packages and isinstance(packages[""], dict):
        packages[""]["version"] = version
    deps = data.get("dependencies")
    if isinstance(deps, dict) and package_name in deps and isinstance(deps[package_name], dict):
        deps[package_name]["version"] = version
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def bump(version: str, build_id: str) -> None:
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?", version):
        raise RuntimeError("version must be semver, for example 0.2.0 or 0.2.0-beta.1")
    if not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z._+-]*", build_id):
        raise RuntimeError("build_id may only contain letters, numbers, dots, underscores, pluses, and dashes")

    _replace_once(
        ROOT / "pyproject.toml",
        r'^(version\s*=\s*)"[0-9A-Za-z._+-]+"',
        rf'\1"{version}"',
    )
    _replace_once(
        ROOT / "src/tars/__init__.py",
        r'^(TARS_BUILD\s*=\s*)"[0-9A-Za-z._+-]+"',
        rf'\1"{build_id}"',
    )
    _replace_once(
        ROOT / "tars-code/overlay/extensions/tars-chat/src/extension.ts",
        r'^(const TARS_BUILD\s*=\s*)"[0-9A-Za-z._+-]+";',
        rf'\1"{build_id}";',
    )

    _update_json_version(ROOT / "tars-code/overlay/package.json", version)
    _update_package_lock(ROOT / "tars-code/overlay/package-lock.json", "code-oss-dev", version)
    _update_json_version(ROOT / "tars-code/overlay/extensions/tars-chat/package.json", version)


def main() -> None:
    parser = argparse.ArgumentParser(description="Bump all TARS distribution version markers.")
    parser.add_argument("version", help="Semver release version, for example 0.2.0")
    parser.add_argument(
        "--build-id",
        default=None,
        help="Backend/extension compatibility build id. Defaults to the version.",
    )
    args = parser.parse_args()
    bump(args.version, args.build_id or args.version)


if __name__ == "__main__":
    main()
