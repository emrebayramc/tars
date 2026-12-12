#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path

# Keyed by file-name suffix. The editor's update notice links the first
# download listed for its platform, so the Linux .deb (sorted first) wins there.
DOWNLOAD_DETAILS = {
    "macos-arm64.zip": ("macOS", "Apple Silicon ZIP", "Download macOS ZIP"),
    "windows-x64.exe": ("Windows", "x64", "Download Windows installer"),
    "linux-x64.deb": ("Linux", "x64 .deb", "Download Linux .deb package"),
    "linux-x64.rpm": ("Linux", "x64 .rpm", "Download Linux .rpm package"),
    "linux-x64.tar.gz": ("Linux", "x64 .tar.gz", "Download Linux archive"),
}

NOTES = {
    ".zip": (
        "Developer ZIP build for the TARS desktop app. Unzip it, move "
        "TARS.app to Applications, then open it."
    ),
    ".gz": (
        "Portable archive of the TARS desktop app. Extract it and run "
        "tars-linux-x64/bin/tars."
    ),
}


def _details_for_file(name: str) -> tuple[str, str, str] | None:
    lowered = name.lower()
    for suffix, details in DOWNLOAD_DETAILS.items():
        if lowered.endswith(suffix):
            return details
    return None


def build_manifest(version: str, url_map: dict[str, str]) -> dict:
    downloads = []
    for file_name, url in sorted(url_map.items()):
        details = _details_for_file(file_name)
        if not details:
            continue
        platform, arch, label = details
        notes = NOTES.get(
            Path(file_name).suffix,
            "Native installer for the TARS desktop app and setup assistant.",
        )
        downloads.append(
            {
                "platform": platform,
                "arch": arch,
                "file": file_name,
                "url": url,
                "label": label,
                "notes": notes,
            }
        )
    return {"version": version, "baseUrl": "/downloads", "downloads": downloads}


def main() -> None:
    parser = argparse.ArgumentParser(description="Write the public TARS release manifest.")
    parser.add_argument("--version", required=True)
    parser.add_argument("--urls-json", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()

    url_map = json.loads(args.urls_json.read_text(encoding="utf-8"))
    manifest = build_manifest(args.version, url_map)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
