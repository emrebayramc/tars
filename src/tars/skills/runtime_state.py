from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tars.runtime_context import turn_scratch
from tars.skills.loader import Skill


def _skill_item(skill: Skill, *, active: bool) -> dict[str, Any]:
    path = skill.path
    if isinstance(path, Path):
        path_text = str(path)
    else:
        path_text = str(path or "")
    return {
        "name": skill.name,
        "description": skill.description or skill.name,
        "path": path_text,
        "active": active,
    }


def _normalized_path(path_text: str) -> str:
    if not isinstance(path_text, str):
        return ""
    value = path_text.strip()
    if not value:
        return ""
    try:
        return str(Path(value).resolve())
    except (OSError, RuntimeError, ValueError):
        return value


def store_skills_content_map(state: dict[str, Any], skills: list[Skill]) -> None:
    content_map: dict[str, dict[str, str]] = {}
    content_by_name: dict[str, dict[str, str]] = {}
    for skill in skills:
        path_text = str(skill.path)
        key = _normalized_path(path_text) or path_text
        entry = {
            "name": skill.name,
            "path": path_text,
            "content": skill.content or "",
        }
        content_map[key] = entry
        content_by_name[skill.name] = entry
    state["_skills_content_by_path"] = content_map
    state["_skills_content_by_name"] = content_by_name


def _active_skill_context(runtime: dict[str, Any]) -> str:
    active = runtime.get("active") if isinstance(runtime.get("active"), list) else []
    if not active:
        return ""
    lines = [
        "Model-selected skills for this turn:",
        "Selected instructions remain in their latest skill-read result after compaction.",
    ]
    for item in active:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        lines.append(f"- {name}")
    return "\n".join(lines)


def active_skill_replay_sources(
    state: dict[str, Any], *, chain: list[dict[str, Any]] | None = None,
    current_read_ids: set[str] | None = None,
) -> dict[str, str]:
    """Keep one complete, catalog-backed result per explicitly selected skill."""
    runtime = state.get("_skills_runtime")
    active = runtime.get("active") if isinstance(runtime, dict) else None
    bodies = state.get("_active_skill_bodies")
    if not isinstance(active, list) or not isinstance(bodies, dict):
        return {}
    if chain is None:
        chain = state.get("_turn_function_chain") or []
    turn_id = state.get("_current_turn_id")
    candidates = [
        entry for entry in reversed(chain)
        if not entry.get("inherited") and entry.get("turn_id") == turn_id and entry.get("call_id")
    ]
    candidates = (
        [entry for entry in candidates if entry.get("name") == "ReadSkill"]
        + [entry for entry in candidates if entry.get("name") == "Read"]
    )
    from tars.agentic.workspace.read_evidence import current_read_call_ids, read_entry_is_current

    if current_read_ids is None:
        current_read_ids = current_read_call_ids(state)
    selected: dict[str, tuple[str, str]] = {}
    for skill in active:
        if not isinstance(skill, dict):
            continue
        name = str(skill.get("name") or "")
        path = str(skill.get("path") or "")
        body_entry = bodies.get(_normalized_path(path) or path)
        if not name or not isinstance(body_entry, dict):
            continue
        if body_entry.get("activated_turn_id") != turn_id:
            continue
        body = str(body_entry.get("content") or "").strip()
        if not body:
            continue
        rendered = f'<skill name="{name}">\n{body}\n</skill>'
        for entry in candidates:
            if entry.get("name") == "ReadSkill":
                arguments = json.loads(entry.get("arguments_json") or "{}")
                if not isinstance(arguments, dict):
                    continue
                output = str(entry.get("output") or "")
                if (
                    arguments.get("name") != name and output != rendered
                    or not output.startswith(f'<skill name="{name}">')
                ):
                    continue
            elif entry.get("name") == "Read":
                from tars.agentic.workspace.read_file_helpers import entry_has_successful_output

                if (
                    _normalized_path(str(entry.get("read_path") or ""))
                    != _normalized_path(path)
                    or not entry_has_successful_output(entry)
                    or not read_entry_is_current(state, entry, current_ids=current_read_ids)
                ):
                    continue
                numbered_lines = [
                    text for line in str(entry["output"]).splitlines()
                    for number, separator, text in [line.partition("|")]
                    if separator and number.strip().isdigit()
                ]
                if "\n".join(body.splitlines()) not in "\n".join(numbered_lines):
                    continue
                rendered = str(entry["output"])
            else:
                continue
            selected[name] = (str(entry["call_id"]), rendered)
            break
    return dict(selected.values())


def restore_active_skill_replay(
    state: dict[str, Any], replay: list[dict[str, Any]], *,
    chain: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Restore selected instructions without replacing a fresh load with a reload."""
    sources = active_skill_replay_sources(state, chain=chain)
    chain = chain if chain is not None else state.get("_turn_function_chain") or []
    kept = set(turn_scratch(state).get("_tool_result_context_requested_call_ids") or []) | set(
        state.get("_tool_result_context_pinned_call_ids") or []
    )
    source_names = {
        str(skill.get("name")): f'<skill name="{skill.get("name")}">'
        for skill in (state.get("_skills_runtime") or {}).get("active") or []
        if isinstance(skill, dict)
    }
    repeated_bodies = {
        str(entry["output"]): (name, str(entry["call_id"]))
        for entry in chain if entry.get("name") == "ReadSkill"
        and str(entry.get("call_id")) in sources
        for name, prefix in source_names.items()
        if str(entry.get("output") or "").startswith(prefix)
    }
    skill_ids = {
        str(entry.get("call_id")) for entry in chain
        if entry.get("name") == "ReadSkill" and not entry.get("inherited")
        and entry.get("turn_id") == state.get("_current_turn_id")
    }
    restored = []
    for item in replay:
        call_id = str(item.get("call_id") or "")
        if item.get("type") == "function_call_output":
            if call_id in sources:
                item = {**item, "output": sources[call_id]}
            elif call_id in skill_ids and call_id not in kept:
                repeated = repeated_bodies.get(str(item.get("output") or ""))
                if repeated:
                    name, latest_call = repeated
                    item = {**item, "output": f"Skill {name} reloaded by ReadSkill call {latest_call}."}
        restored.append(item)
    return restored


def _refresh_skills_context(state: dict[str, Any]) -> None:
    runtime = state.get("_skills_runtime")
    if not isinstance(runtime, dict):
        state.pop("_skills_context", None)
        return
    context_text = _active_skill_context(runtime)
    if context_text:
        state["_skills_context"] = context_text
    else:
        state.pop("_skills_context", None)


def update_skills_state(
    state: dict[str, Any],
    *,
    all_skills: list[Skill],
    active_skills: list[Skill],
) -> None:
    active_names = {skill.name for skill in active_skills}
    available = [_skill_item(skill, active=skill.name in active_names) for skill in all_skills]
    active = [_skill_item(skill, active=True) for skill in active_skills]
    state["_skills_runtime"] = {
        "turn_id": state.get("_current_turn_id"),
        "active": active,
        "available": available,
    }
    _refresh_skills_context(state)
    state["_skills_version"] = int(state.get("_skills_version") or 0) + 1
    checkpoint = state.get("_session_checkpoint")
    if callable(checkpoint):
        checkpoint()


def sticky_active_skills(state: dict[str, Any], all_skills: list[Skill]) -> list[Skill]:
    """Restore skill selections only when resuming the same turn."""
    bodies = state.get("_active_skill_bodies")
    if not isinstance(bodies, dict) or not bodies:
        return []
    current_turn = state.get("_current_turn_id")
    current_bodies = {
        key: entry for key, entry in bodies.items()
        if isinstance(entry, dict) and entry.get("activated_turn_id") == current_turn
    }
    if current_bodies != bodies:
        state["_active_skill_bodies"] = current_bodies
    by_path = {
        _normalized_path(str(skill.path)) or str(skill.path): skill for skill in all_skills
    }
    restored: list[Skill] = []
    seen: set[str] = set()
    for key, entry in current_bodies.items():
        norm = _normalized_path(str(key)) or str(key)
        skill = by_path.get(norm)
        if skill is None:
            name = str(entry.get("name") or "")
            skill = next((s for s in all_skills if s.name == name), None)
        if skill is None or skill.name in seen:
            continue
        seen.add(skill.name)
        restored.append(skill)
    return restored


def clear_sticky_active_skills(state: dict[str, Any]) -> None:
    state.pop("_active_skill_bodies", None)
    state.pop("_skills_context", None)
    runtime = state.get("_skills_runtime")
    if not isinstance(runtime, dict):
        return
    available = runtime.get("available")
    if isinstance(available, list):
        for item in available:
            if isinstance(item, dict):
                item["active"] = False
    runtime["active"] = []
    state["_skills_runtime"] = runtime
    state["_skills_version"] = int(state.get("_skills_version") or 0) + 1


def mark_skill_active_from_read(
    state: dict[str, Any],
    *,
    skill_path: str,
) -> str | None:
    runtime = state.get("_skills_runtime")
    if not isinstance(runtime, dict):
        return None

    available = runtime.get("available")
    if not isinstance(available, list):
        return None

    resolved_requested = _normalized_path(skill_path)
    if not resolved_requested:
        return None

    matched: dict[str, Any] | None = None
    for item in available:
        if not isinstance(item, dict):
            continue
        item_path = str(item.get("path") or "")
        if not item_path:
            continue
        if _normalized_path(item_path) == resolved_requested:
            matched = item
            break

    if not matched:
        return None

    skill_name = str(matched.get("name") or "").strip()
    if not skill_name:
        return None
    changed = False
    if not matched.get("active"):
        matched["active"] = True
        changed = True

    active = runtime.get("active")
    if not isinstance(active, list):
        active = []
        runtime["active"] = active

    already_active = any(
        isinstance(item, dict) and str(item.get("name") or "") == skill_name
        for item in active
    )
    if not already_active:
        active.append(
            {
                "name": skill_name,
                "description": str(matched.get("description") or skill_name),
                "path": str(matched.get("path") or ""),
                "active": True,
            }
        )
        changed = True

    content_map = state.get("_skills_content_by_path")
    body = ""
    if isinstance(content_map, dict):
        entry = content_map.get(resolved_requested)
        if isinstance(entry, dict):
            body = str(entry.get("content") or "")
    bodies = state.get("_active_skill_bodies")
    if not isinstance(bodies, dict):
        bodies = {}
    path_text = str(matched.get("path") or skill_path)
    prev = bodies.get(resolved_requested)
    current_turn = state.get("_current_turn_id")
    activation_turn = current_turn if isinstance(current_turn, int) else None
    next_entry = {
        "name": skill_name,
        "path": path_text,
        "content": body,
        "activated_turn_id": activation_turn,
    }
    if prev != next_entry:
        bodies[resolved_requested] = next_entry
        state["_active_skill_bodies"] = bodies
        changed = True

    if not changed:
        return skill_name

    runtime["turn_id"] = state.get("_current_turn_id")
    state["_skills_runtime"] = runtime
    _refresh_skills_context(state)
    state["_skills_version"] = int(state.get("_skills_version") or 0) + 1
    checkpoint = state.get("_session_checkpoint")
    if callable(checkpoint):
        checkpoint()
    return skill_name


def read_skill(state: dict[str, Any], skill_name: str) -> str:
    requested = str(skill_name or "").strip()
    content_by_name = state.get("_skills_content_by_name")
    entry = content_by_name.get(requested) if isinstance(content_by_name, dict) else None
    if not isinstance(entry, dict):
        # Compaction may retain active runtime bodies while dropping the catalog.
        runtime = state.get("_skills_runtime")
        active = runtime.get("active") if isinstance(runtime, dict) else []
        bodies = state.get("_active_skill_bodies")
        active_item = next(
            (item for item in active if isinstance(item, dict) and item.get("name") == requested),
            None,
        )
        path = str(active_item.get("path") or "") if isinstance(active_item, dict) else ""
        body = bodies.get(_normalized_path(path) or path) if isinstance(bodies, dict) else None
        if isinstance(body, dict) and isinstance(body.get("content"), str):
            entry = {"name": requested, "path": path, "content": body["content"]}
        elif isinstance(content_by_name, dict):
            available = ", ".join(sorted(str(name) for name in content_by_name))
            return f"ERROR: unknown skill '{requested}'. Available skills: {available}."
        else:
            return "ERROR: skills are unavailable for this turn."
    path = str(entry.get("path") or "")
    content = str(entry.get("content") or "")
    activated = mark_skill_active_from_read(state, skill_path=path)
    if not activated:
        return f"ERROR: skill '{requested}' could not be activated."
    body = content.strip()
    return f'<skill name="{requested}">\n{body}\n</skill>'


def skills_payload(state: dict[str, Any]) -> dict[str, Any]:
    runtime = state.get("_skills_runtime")
    if not isinstance(runtime, dict):
        runtime = {}
    active = runtime.get("active") if isinstance(runtime.get("active"), list) else []
    available = runtime.get("available") if isinstance(runtime.get("available"), list) else []
    payload: dict[str, Any] = {
        "version": int(state.get("_skills_version") or 0),
        "active": active,
        "available": available,
    }
    turn_id = runtime.get("turn_id")
    if isinstance(turn_id, int):
        payload["turn_id"] = turn_id
    return payload
