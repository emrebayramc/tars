"""Read installed Chrome extension origins without creating or repairing files."""
from __future__ import annotations

import json
import os
import re
import stat
import sys

_ORIGIN = re.compile(r"chrome-extension://[a-p]{32}/")
_LIMIT = 16 * 1024


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate manifest field")
        result[key] = value
    return result


def installed_extension_origins() -> frozenset[str]:
    if sys.platform != "darwin":
        return frozenset()
    import pwd

    uid = os.getuid()
    home = pwd.getpwuid(uid).pw_dir
    descriptors: list[int] = []
    try:
        # Traverse every component with no-follow, including the account home.
        directory = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
        descriptors.append(directory)
        components = home.strip("/").split("/") + [
            "Library", "Application Support", "Google", "Chrome", "NativeMessagingHosts"
        ]
        for index, component in enumerate(components):
            directory = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                dir_fd=directory)
            descriptors.append(directory)
            info = os.fstat(directory)
            # System ancestors of home may be root-owned; home and below must be ours.
            if index >= len(home.strip("/").split("/")) - 1 and info.st_uid != uid:
                return frozenset()
        descriptor = os.open("com.tars.chrome.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                             dir_fd=directory)
        descriptors.append(descriptor)
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_size > _LIMIT:
            return frozenset()
        chunks = bytearray()
        while len(chunks) <= _LIMIT:
            chunk = os.read(descriptor, _LIMIT + 1 - len(chunks))
            if not chunk:
                break
            chunks.extend(chunk)
        if len(chunks) > _LIMIT:
            return frozenset()
        manifest = json.loads(chunks.decode("utf-8"), object_pairs_hook=_unique_object)
        if not isinstance(manifest, dict) or manifest.get("name") != "com.tars.chrome":
            return frozenset()
        origins = manifest.get("allowed_origins")
        if not isinstance(origins, list) or not origins or any(
            not isinstance(origin, str) or not _ORIGIN.fullmatch(origin) for origin in origins
        ):
            return frozenset()
        return frozenset(origin[:-1] for origin in origins)
    except (OSError, UnicodeError, ValueError, RecursionError):
        # An unavailable/unsafe installation grants no cross-site access.
        return frozenset()
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)
