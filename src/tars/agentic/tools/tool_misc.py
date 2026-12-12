from __future__ import annotations

import logging
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from tars.agentic.integrations.web_fetch import fetch_url
from tars.agentic.usage.execution_budget import record_execution_plan
from tars.agentic.workspace.file_safety import (
    _large_file_growth_block,
    _large_file_growth_notice,
    _modularity_guard_deferred_edit_block,
    _resolve_path,
)
from tars.agentic.workspace.tool_file_ops import _invalidate_read_cache
from tars.runtime_context import turn_resources

_log = logging.getLogger("tars.agentic")

TODO_UNCHANGED_PREFIX = "Tasks unchanged."
_QUESTION_SCOPE_LABELS = {
    "continuation": "Continue current work",
    "correction": "Change current goal",
    "new_goal": "Start a new goal",
}


def _exec_web_search(query: str, cwd: str) -> str:
    from tars.agentic.integrations.web_search import _search, format_search_results
    try:
        results = _search(query)
    except RuntimeError as exc:
        return (
            f"ERROR: WebSearch unavailable: {exc}\n"
            "Continue without WebSearch: use WebFetch for specific documentation URLs, "
            "or use Shell with `python - <<'PY'` / `curl` for a bounded URL fetch "
            "if you know the URL."
        )
    return format_search_results(query, results[:10])


_VALID_SWITCH_MODE_TARGETS = {"plan", "agent"}


def _exec_switch_mode(target_mode_id: str, explanation: str, state: dict[str, Any] | None) -> str:
    target = (target_mode_id or "").strip().lower()
    if target not in _VALID_SWITCH_MODE_TARGETS:
        return (
            "ERROR: SwitchMode target_mode_id must be 'plan' or 'agent', "
            f"got '{target_mode_id}'."
        )
    if target == "agent":
        target = "execute"
    current = (state.get("_mode") if state else None) or "execute"
    label = "Plan" if target == "plan" else "Agent"
    if current == target:
        return f"Already in {label} mode."
    if current == "plan" and target == "execute":
        return (
            "BLOCKED: cannot switch Plan→Agent via SwitchMode. "
            "Finish the plan and ask the user to approve the implementation task; "
            "the normal plan-approval flow resumes execution. "
            "Plan→Agent unilaterally would bypass the approval flow."
        )
    if state is not None:
        state["_mode"] = target
    note = f" — {explanation.strip()}" if (explanation or "").strip() else ""
    return f"Switched to {label} mode{note}. Next iteration runs in {label} mode."


def _exec_write_file(path: str, content: str, cwd: str, state: dict[str, Any] | None = None) -> str:
    from tars.agentic.workspace.file_edit_state import lock_edit_paths

    with lock_edit_paths([_resolve_path(path, cwd)]):
        return _write_file_content(path, content, cwd, state)


def _write_file_content(path, content, cwd, state):
    from tars.agentic.workspace.file_edit_state import create_file, read_snapshot, replace_snapshot

    resolved = _resolve_path(path, cwd)
    p = Path(resolved)

    if p.exists():
        edit_block = _modularity_guard_deferred_edit_block(str(p.resolve()), state)
        if edit_block:
            return edit_block
        snapshot = read_snapshot(p)
        original_content = snapshot.content
        large_file_block = _large_file_growth_block(path, original_content, content, state)
        if large_file_block:
            return large_file_block
        large_file_notice = _large_file_growth_notice(path, original_content, content)
        orig = tempfile.NamedTemporaryFile(
            prefix="tars_orig_", suffix=p.suffix, delete=False, mode="w", encoding="utf-8",
        )
        orig.write(original_content)
        orig.close()
        action = "overwrite"
    else:
        large_file_block = _large_file_growth_block(path, None, content, state)
        if large_file_block:
            return large_file_block
        large_file_notice = _large_file_growth_notice(path, None, content)
        p.parent.mkdir(parents=True, exist_ok=True)
        orig = None
        action = "create"

    if action == "overwrite":
        replace_snapshot(snapshot, content)
    else:
        create_file(p, content)
    _invalidate_read_cache(str(p.resolve()), state, revision_changed=True)

    if state is not None:
        changes = state.setdefault("_file_changes", [])
        changes.append({
            "path": resolved,
            "original": orig.name if orig else None,
            "action": action,
        })

    result = (
        f"{'Overwrote' if action == 'overwrite' else 'Created'} {path} "
        f"({len(content.splitlines())} lines)"
    )
    if large_file_notice:
        result += "\n\n" + large_file_notice
    return result


def _exec_manage_tasks(
    tasks: list[dict[str, Any]], state: dict[str, Any], replace: bool = True,
) -> str:
    """Replace-by-default matches `TodoWrite(merge=false)` semantics. The
    old append-by-default caused 72/221-task pileups that drowned the active
    task and triggered read-thrash (sessions cYFJnJtDO2…, l1Seu…). Pass
    `replace=False` to merge into the existing list when you genuinely want
    incremental updates."""
    from tars.agentic.objective.objective_compatibility import tree_enabled

    delegated = state.get("_objective_delegation") is not None
    if tree_enabled(state) and not delegated:
        return (
            "ERROR: TodoWrite is disabled for Objective Tree sessions; "
            "use UpdateObjectiveTree at the committed revision."
        )
    key = "_delegated_task_list" if delegated else "_task_list"
    previous = {
        str(tid): dict(task)
        for tid, task in (state.get(key) or {}).items()
        if isinstance(task, dict)
    }
    task_list = {} if replace else {str(tid): dict(task) for tid, task in previous.items()}
    for task in tasks:
        tid = task["id"]
        if tid in task_list:
            if task.get("description"):
                task_list[tid]["description"] = task["description"]
            if task.get("status"):
                task_list[tid]["status"] = task["status"]
            if "exploration_justification" in task:
                task_list[tid]["exploration_justification"] = task["exploration_justification"]
        else:
            task_list[tid] = {
                "id": tid,
                "description": task.get("description", tid),
                "status": task.get("status", "pending"),
            }
            if "exploration_justification" in task:
                task_list[tid]["exploration_justification"] = task["exploration_justification"]
    active_ids = [
        tid for tid, task in task_list.items()
        if str(task.get("status") or "").strip().lower() == "in_progress"
    ]
    normalized_note = ""
    if len(active_ids) > 1:
        for tid in active_ids[1:]:
            task_list[tid]["status"] = "pending"
        normalized_note = (
            f"Only one task can be in_progress. Kept {active_ids[0]!r} active; "
            f"moved {len(active_ids) - 1} later task(s) back to pending."
        )
    elif not active_ids and len(task_list) > 1:
        for tid, task in task_list.items():
            status = str(task.get("status") or "").strip().lower()
            if status in {"pending", ""}:
                task["status"] = "in_progress"
                normalized_note = (
                    "Multiple objectives detected. Working one at a time: "
                    f"marked {tid!r} in_progress; "
                    "leave the rest pending until this one is completed."
                )
                break
    icons = {
        "pending": "○",
        "in_progress": "◉",
        "completed": "✓",
        "cancelled": "✗",
        "superseded": "↻",
        "deferred": "↷",
    }
    lines = []
    for t in task_list.values():
        icon = icons.get(t["status"], "?")
        lines.append(f"  {icon} [{t['status']}] {t['description']}")
    rendered = ("Tasks replaced:\n" if replace else "Tasks updated:\n") + "\n".join(lines)
    if previous == task_list:
        record_execution_plan(state)
        streak = int(state.get("_todowrite_noop_streak") or 0) + 1
        state["_todowrite_noop_streak"] = streak
        if streak >= 3:
            return (
                f"{TODO_UNCHANGED_PREFIX} Stop updating the task list; "
                "continue with code, validation, or final response."
            )
        return TODO_UNCHANGED_PREFIX
    state["_todowrite_noop_streak"] = 0
    state[key] = task_list
    record_execution_plan(state)
    state["_task_list_version"] = int(state.get("_task_list_version") or 0) + 1
    signal_sse = turn_resources(state).signal_sse
    if callable(signal_sse):
        signal_sse()
    if normalized_note:
        rendered += "\n\n" + normalized_note
    return rendered


def _exec_fetch_url(url: str) -> str:
    return fetch_url(url)


def _exec_lint_check(paths: list[str], cwd: str) -> str:
    results = []
    for path in paths:
        resolved = _resolve_path(path, cwd)
        p = Path(resolved)
        if not p.exists():
            results.append(f"{path}: file not found")
            continue

        suffix = p.suffix.lower()
        if suffix == ".py":
            cmd = ["ruff", "check", "--no-fix", resolved]
            fallback_cmd = ["python3", "-m", "py_compile", resolved]
            try:
                r = subprocess.run(
                    cmd, cwd=cwd, capture_output=True, text=True, timeout=30, check=False,
                )
            except FileNotFoundError:
                r = subprocess.run(
                    fallback_cmd, cwd=cwd, capture_output=True, text=True, timeout=30, check=False,
                )
            output = (r.stdout or "").strip() + ("\n" + r.stderr if r.stderr else "")
            if r.returncode == 0 and not output.strip():
                results.append(f"{path}: no errors")
            else:
                results.append(f"{path}:\n{output.strip()}")
        elif suffix in (".js", ".ts", ".tsx", ".jsx"):
            project = next((parent for parent in p.parents
                            if (parent / "package.json").is_file()), None)
            workspace = Path(cwd).resolve()
            binary = next((parent / "node_modules" / ".bin" / "eslint"
                           for parent in p.parents
                           if (parent == workspace or workspace in parent.parents
                               or (parent in workspace.parents
                                   and (parent / "package.json").is_file()))
                           if (parent / "node_modules" / ".bin" / "eslint").exists()), None)
            if not project or not binary:
                results.append(
                    f"{path}: ESLint not installed in this package; run its supported "
                    "test/build scripts for validation instead."
                )
                continue
            cmd = [str(binary), "--no-fix", resolved]
            try:
                r = subprocess.run(
                    cmd, cwd=project, capture_output=True, text=True, timeout=30, check=False,
                )
                output = (r.stdout or "").strip()
                if r.returncode == 0 and not output:
                    results.append(f"{path}: no errors")
                else:
                    results.append(f"{path}:\n{output}")
            except FileNotFoundError:
                results.append(f"{path}: eslint not found, skipping")
        else:
            results.append(f"{path}: no linter configured for {suffix} files")

    return "\n\n".join(results)


def _exec_ask_user(questions: list[dict[str, Any]], state: dict[str, Any]) -> str:
    state["_pending_questions"] = questions
    formatted = []
    for q in questions:
        opts = ", ".join(
            f"[{o['id']}] {o['label']}" + (
                f" ({_QUESTION_SCOPE_LABELS[o['scope']]})"
                if o.get("scope") in _QUESTION_SCOPE_LABELS else ""
            ) for o in q.get("options", [])
        )
        formatted.append(f"Q: {q['prompt']}\nOptions: {opts}")
    return "Questions sent to user. Waiting for response.\n\n" + "\n\n".join(formatted)


def _format_questions_as_markdown(questions: list[dict[str, Any]]) -> str:
    blocks = []
    for q in questions:
        lines = []
        prompt = str(q.get("prompt", "")).strip()
        if prompt:
            lines.append(prompt)
        for opt in q.get("options", []):
            label = str(opt.get("label", "")).strip()
            if label:
                scope = _QUESTION_SCOPE_LABELS.get(opt.get("scope"))
                lines.append(f"- {label}" + (f" ({scope})" if scope else ""))
        block = "\n".join(lines).strip()
        if block:
            blocks.append(block)
    return "\n\n".join(blocks)
