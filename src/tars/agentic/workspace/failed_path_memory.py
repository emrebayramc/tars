"""Checkout-validated negative path evidence, independent of turn replay."""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from tars.agentic.workspace.checkout_executor import CheckoutUnavailableError, run_checkout_command

_KEY = "_failed_path_memory"
_LIMIT = 64
_VALIDATE = """
import json, pathlib, sys
print(json.dumps([not pathlib.Path(p).exists() for p in json.loads(sys.argv[1])]))
"""


def record_path_outcomes(
    state: dict[str, Any],
    entries: list[dict[str, Any]],
    cwd: str,
) -> None:
    """Only explicit not-found receipts establish absence; other errors do not."""
    memory = state.setdefault(_KEY, {})
    if entries and memory and state.get("_failed_path_guidance_fresh"):
        state["_failed_path_guidance_expired"] = True
    for entry in entries:
        if entry.get("name") in {"Write", "Delete", "Shell", "MultiFileBulkStrReplace"}:
            state["_failed_path_guidance_dirty"] = True
            if memory:
                state["_failed_path_guidance_expired"] = True
        if entry.get("name") != "Read":
            continue
        args = json.loads(entry.get("arguments_json") or "{}")
        path = entry.get("read_path") or args.get("path")
        if not isinstance(path, str) or not path:
            continue
        resolved = os.path.normpath(os.path.join(cwd, path))
        output = str(entry.get("output") or "").strip()
        if output.startswith("ERROR: File not found:"):
            state["_failed_path_guidance_dirty"] = True
            memory.pop(resolved, None)
            memory[resolved] = str(entry.get("call_id") or "")
        elif output and not output.startswith(("ERROR", "BLOCKED:", "TIMEOUT:", "DUPLICATE")):
            if resolved in memory:
                state["_failed_path_guidance_dirty"] = True
                memory.pop(resolved)
    while len(memory) > _LIMIT:
        memory.pop(next(iter(memory)))


def corrected_project_context(state: dict[str, Any], project: str) -> str:
    """Validate where files live before correcting guidance; never block a read."""
    cwd = str(state.get("working_dir") or "")
    if not cwd:
        return project
    if _KEY not in state:
        # Upgrade existing sessions without inheriting completed-turn transcripts.
        for entries in (state.get("_tool_evidence_by_turn") or {}).values():
            record_path_outcomes(state, entries, cwd)
    state["_failed_path_guidance_dirty"] = False
    state["_failed_path_guidance_fresh"] = False
    state.pop("_failed_path_guidance_expired", None)
    memory = state.get(_KEY) or {}
    paths = [p for p in memory if Path(p).is_relative_to(cwd)]
    if not paths:
        return project
    try:
        result = run_checkout_command(
            ["python3", "-c", _VALIDATE, json.dumps(paths)],
            cwd,
            state,
            timeout=30,
            read_only=True,
        )
        if result["returncode"] != 0:
            raise RuntimeError(f"Failed-path validation failed: {result['stderr']}")
        absent = json.loads(result["stdout"])
        if (
            not isinstance(absent, list)
            or len(absent) != len(paths)
            or any(type(value) is not bool for value in absent)
        ):
            raise ValueError("Invalid failed-path validation receipt")
    except CheckoutUnavailableError:
        return (
            unverified_project_context(state, project)
            + "\nCheckout validation is unavailable; previously missing paths are unverified."
        )
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        logging.getLogger(__name__).warning(
            "Missing-path guidance verification unavailable: %s", exc
        )
        return (
            project + "\nMissing-path receipts could not be reverified for this checkout; "
            "historical absence is not current evidence. "
            "Verify project-map paths before relying on them."
        )

    missing = []
    for path, is_absent in zip(paths, absent):
        if is_absent:
            missing.append(path)
        else:
            memory.pop(path, None)
    if not missing:
        return project
    state["_failed_path_guidance_fresh"] = True
    relative = {str(Path(p).relative_to(cwd)): p for p in missing}
    # Exact path tokens only: absence of foo.py must not remove foo.py.bak.
    lines = [
        line
        for line in project.splitlines()
        if not any(
            token.strip("`'\"(),:;") in relative or token.strip("`'\"(),:;") in missing
            for token in re.split(r"\s+", line)
        )
    ]
    notes = ["", "Paths absent at the last checkout check; recheck before relying on them:"]
    for path in missing:
        notes.append(f"- `{path}` — absent; prior Read receipt `{memory[path]}`.")
    return "\n".join(lines + notes)


def unverified_project_context(state: dict[str, Any], project: str) -> str:
    """Expire negative evidence without claiming another checkout validation."""
    state["_failed_path_guidance_fresh"] = False
    cwd = str(state.get("working_dir") or "")
    paths = [
        path for path in (state.get(_KEY) or {})
        if cwd and Path(path).is_relative_to(cwd)
    ]
    if not paths:
        return project
    notes = ["", "Previously missing paths may have changed; verify before relying on them:"]
    notes.extend(f"- `{Path(path).relative_to(cwd)}`" for path in paths)
    return "\n".join([project, *notes])
