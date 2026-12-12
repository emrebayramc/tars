"""Project and user subagent profile declarations."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

BUILTIN_SUBAGENT_TYPES = ("explore", "shell", "best_of_n", "general")


def _load_profile_file(path: Path) -> dict[str, dict[str, Any]]:
    if not path.is_file():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    out: dict[str, dict[str, Any]] = {}
    if isinstance(payload, dict) and isinstance(payload.get("profiles"), list):
        for item in payload["profiles"]:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip().lower()
            if name:
                out[name] = {**item, "source": str(path)}
    elif isinstance(payload, dict):
        for key, value in payload.items():
            name = str(key or "").strip().lower()
            if key != "profiles" and name and isinstance(value, dict):
                out[name] = {**value, "source": str(path)}
    return out


def _load_subagent_profiles(cwd: str) -> dict[str, dict[str, Any]]:
    merged = _load_profile_file(Path(os.path.expanduser("~")) / ".tars" / "subagents.json")
    if cwd:
        merged.update(_load_profile_file(Path(cwd) / ".tars" / "subagents.json"))
    return merged


def _apply_prompt_profile(profile: dict[str, Any], prompt: str) -> str:
    template = profile.get("prompt_template")
    if isinstance(template, str) and "{prompt}" in template:
        return template.replace("{prompt}", prompt)
    prefix, suffix = profile.get("prompt_prefix"), profile.get("prompt_suffix")
    if isinstance(prefix, str) and prefix:
        prompt = f"{prefix}\n{prompt}"
    if isinstance(suffix, str) and suffix:
        prompt = f"{prompt}\n{suffix}"
    return prompt


def _resolve_subagent_type(requested, profiles):
    profile = profiles.get(requested)
    return ((str(profile.get("base") or "explore").strip().lower(), profile)
            if profile else (requested, None))


def _valid_subagent_types(cwd: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys((*BUILTIN_SUBAGENT_TYPES, *sorted(_load_subagent_profiles(cwd)))))
