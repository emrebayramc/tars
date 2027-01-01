from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

from tars.agentic.workspace.file_safety import _file_large_progress_suffix, _read_file_result_char_budget
from tars.runtime_context import turn_scratch

_log = logging.getLogger("tars.agentic")


def _parse_tool_call_args(raw: str, name: str) -> dict[str, Any]:
    try:
        return json.loads(raw, parse_int=lambda s: int(s) if len(s.lstrip("-")) <= 4300 else s)
    except (json.JSONDecodeError, ValueError) as exc:
        _log.error("invalid JSON in tool call arguments for %s: %s — raw: %.200s", name, exc, raw)
        raise ValueError(f"Tool call '{name}' has invalid JSON arguments: {exc}") from exc


def _parse_response_tool_calls(function_calls: list) -> list[tuple[str, str, dict[str, Any]]]:
    from tars.agentic.tools.tool_call_identity import unique_tool_calls

    batch: list[tuple[str, str, dict[str, Any]]] = []
    for fc in function_calls:
        name = getattr(fc, "name", None) or (fc.get("name") if isinstance(fc, dict) else "")
        arguments = getattr(fc, "arguments", None) or (
            fc.get("arguments", "{}") if isinstance(fc, dict) else "{}"
        )
        call_id = (
            getattr(fc, "call_id", None)
            or getattr(fc, "id", None)
            or (fc.get("call_id") if isinstance(fc, dict) else None)
            or (fc.get("id") if isinstance(fc, dict) else None)
        )
        args = _parse_tool_call_args(arguments, name)
        batch.append((call_id, name, args))
    return unique_tool_calls(batch)


def _is_responses_tool_call_id_mismatch(exc: BaseException) -> bool:
    s = str(exc).lower()
    return (
        "no tool call found" in s
        or "no tool output found for function call" in s
        or ("function call output" in s and "call_id" in s)
        # Azure Responses API: input item id starts with 'call_' but must start with 'fc'
        or ("expected an id that begins with" in s and "fc" in s)
        or ("input[" in s and ".id" in s and ("call_" in s or "begins with" in s))
    )


def _is_previous_response_not_found(exc: BaseException) -> bool:
    s = str(exc).lower()
    return (
        "previous_response_not_found" in s
        or ("previous response" in s and "not found" in s)
        or ("previous_response_id" in s and "not found" in s)
    )


def _clip_progress_text(text: str, max_len: int = 96) -> str:
    t = (text or "").replace("\n", " ")
    if len(t) <= max_len:
        return t
    return t[: max_len - 1] + "…"


def _grep_progress_scope(raw_path: str, cwd: str | None) -> str:
    rp = (raw_path or "").strip()
    if not rp:
        return "." if cwd else "workspace"
    if not cwd:
        return rp
    try:
        full = os.path.normpath(rp if os.path.isabs(rp) else os.path.join(cwd, rp))
        cnorm = os.path.normpath(cwd)
        if full == cnorm or full.rstrip(os.sep) == cnorm.rstrip(os.sep):
            return "."
        if full.startswith(cnorm + os.sep):
            return os.path.relpath(full, cwd)
    except (OSError, ValueError):
        pass
    return rp


def _progress_label(fn_name: str, fn_args: dict[str, Any], cwd: str | None = None) -> str:
    if not isinstance(fn_args, dict):
        return f"{fn_name}: invalid argument object"
    if fn_name == "GetPullRequestSnapshot":
        return f"Retrieving PR snapshot {fn_args.get('pr', '')}"
    if fn_name == "GetPullRequestReviewHistory":
        return f"Reading closed PR discussions for {fn_args.get('pr', '')}"
    if fn_name == "GetPullRequestFile":
        return f"Reading PR file {fn_args.get('path', '')} at {str(fn_args.get('revision', ''))[:8]}"
    if fn_name == "Shell":
        cmd = fn_args.get("command", "")
        return f"Running: {cmd}"
    if fn_name == "Read":
        p = fn_args.get("path", "") or ""
        base = f"Reading {_grep_progress_scope(p, cwd)}"
        if cwd and p:
            base += _file_large_progress_suffix(p, cwd)
        return base
    if fn_name == "ReadSkill":
        return f"Loading skill {fn_args.get('name', '')}"
    if fn_name == "ManageEvidence":
        return "Updating evidence context"
    if fn_name == "FileOutline":
        p = fn_args.get("path", "") or ""
        base = f"Outline {p}"
        if cwd and p:
            base += _file_large_progress_suffix(p, cwd)
        return base
    if fn_name == "MultiFileBulkStrReplace":
        files = fn_args.get("files") or []
        names = [
            os.path.basename(str(item.get("path") or item.get("file_path") or ""))
            for item in files
            if isinstance(item, dict) and (item.get("path") or item.get("file_path"))
        ]
        if len(files) == 1 and names:
            raw_path = str(files[0].get("path") or files[0].get("file_path") or "")
            return f"Editing {raw_path}"
        if names:
            shown = ", ".join(names[:4])
            extra = f", +{len(names) - 4} more" if len(names) > 4 else ""
            return f"Editing {len(files)} file(s): {shown}{extra}"
        return f"Editing {len(files)} file(s)"
    if fn_name == "Write":
        return f"Writing {_grep_progress_scope(fn_args.get('path') or '', cwd)}"
    if fn_name == "Delete":
        return f"Deleting {_grep_progress_scope(fn_args.get('path') or '', cwd)}"
    if fn_name == "Grep":
        pattern = fn_args.get("pattern", "") or ""
        include = (fn_args.get("include") or "").strip()
        scope = _grep_progress_scope(fn_args.get("path") or "", cwd)
        pat = _clip_progress_text(pattern, 88)
        line = f"Searching {scope} for '{pat}'"
        if include:
            line += f" ({include})"
        return line
    if fn_name == "Glob":
        gpat = fn_args.get("pattern", "") or ""
        gscope = _grep_progress_scope(fn_args.get("path") or "", cwd)
        return f"Finding files in {gscope}: {gpat}"
    if fn_name == "SemanticSearch":
        q = fn_args.get("query", "") or ""
        try:
            lim = int(fn_args.get("limit") or 10)
        except (TypeError, ValueError):
            lim = 10
        return (
            f'Semantic search (embeddings) in workspace: "{_clip_progress_text(q, 100)}" '
            f"(top {lim})"
        )
    if fn_name == "WebSearch":
        return f"Web search: {fn_args.get('query', '')}"
    if fn_name == "explore":
        return f"Exploring: {fn_args.get('question', '')[:80]}"
    if fn_name == "Task":
        sub_t = fn_args.get("subagent_type", "explore")
        prm = (fn_args.get("prompt", "") or "")[:80]
        bg = " in background" if fn_args.get("run_in_background") else ""
        if sub_t == "best_of_n":
            n = fn_args.get("attempts", 3)
            return f"Running best-of-{n}{bg}: {prm}"
        return f"Sub-agent ({sub_t}){bg}: {prm}"
    if fn_name == "AwaitShell":
        tid = fn_args.get("task_id", "?")
        action = fn_args.get("action")
        action = action if isinstance(action, dict) else {}
        if action.get("kind") == "status":
            return f"Reading background sub-agent {tid} status"
        if action.get("kind") == "inspect":
            return f"Inspecting background sub-agent {tid} evidence exchange {action.get('exchange')}"
        if action.get("kind") == "resume":
            return f"Resuming background sub-agent {tid} from its paused checkpoint"
        if action.get("kind") == "release_workspace":
            return f"Releasing stopped task {tid} workspace"
        if action.get("kind") == "cancel":
            return f"Cancelling background sub-agent {tid}"
        wait_ms = fn_args.get("block_until_ms")
        if wait_ms is not None:
            return f"Checking background sub-agent {tid} (up to {wait_ms}ms)"
        return f"Awaiting background sub-agent {tid}"
    if fn_name in ("TodoWrite", "UpdateObjectiveTree"):
        return "Updating tasks…"
    if fn_name == "SaveRule":
        return f"Saving rule: {(fn_args.get('rule') or '')[:80]}"
    if fn_name == "SaveProjectContext":
        return f"Updating project context: {fn_args.get('id', '')}"
    if fn_name == "WebFetch":
        return f"Fetching: {fn_args.get('url', '')[:60]}"
    if fn_name == "browser_connect":
        return ("Connecting to workspace browser" if fn_args.get("source") == "workspace"
                else "Connecting to Chrome")
    if fn_name == "browser_tabs":
        return "Listing browser tabs"
    if fn_name == "browser_select_tab":
        return f"Selecting browser tab {fn_args.get('tab_id', '')}"
    if fn_name == "browser_navigate":
        return f"Browser navigate: {fn_args.get('url', '')[:80]}"
    if fn_name == "browser_click":
        return f"Browser click: {(fn_args.get('selector') or fn_args.get('text') or '')[:80]}"
    if fn_name == "browser_type":
        return f"Browser type: {(fn_args.get('selector') or fn_args.get('text') or '')[:80]}"
    if fn_name == "browser_scroll":
        return "Browser scroll"
    if fn_name == "browser_snapshot":
        return "Browser snapshot"
    if fn_name == "browser_screenshot":
        return "Browser screenshot"
    if fn_name == "browser_console":
        return "Browser console"
    if fn_name == "browser_network":
        return "Browser network"
    if fn_name == "ReadLints":
        paths = fn_args.get("paths", [])
        return f"Linting {len(paths)} file(s)…"
    if fn_name == "MCPListTools":
        return "Listing MCP tools…"
    if fn_name == "MCPCallTool":
        return f"Calling MCP tool: {fn_args.get('tool_name', '')}"
    if fn_name == "ManageMCPServers":
        return f"MCP config: {fn_args.get('operation', 'list')}"
    if fn_name == "AskQuestion":
        return "Asking user…"
    if fn_name == "GetUsageStats":
        return "Reading session usage stats…"
    if fn_name == "ListSessions":
        return "Listing other sessions…"
    if fn_name == "SendSessionMessage":
        return f"Messaging session {fn_args.get('session_id', '')}"
    if fn_name == "GenerateVideo":
        return "Generating video…"
    if fn_name in {"GenerateNarration", "GenerateSpeech"}:
        return "Generating speech…"
    return f"{fn_name}…"


_TOOL_RESULT_LIMITS = {
    "ReadChatAttachment": 37000,
    "QueryChatAttachment": 23000,
    "GetPullRequestSnapshot": 32000,
    "GetPullRequestFile": 32000,
    "GetPullRequestReviewHistory": 32000,
    "Grep": 32000,
    "Glob": 8000,
    "Shell": 8000,
    "WebSearch": 8000,
    "GenerateVideo": 2000,
    "GenerateNarration": 2000,
    "GenerateSpeech": 2000,
    "explore": 16000,
    "MultiFileBulkStrReplace": 2000,
    "Write": 500,
    "Delete": 200,
    "SaveRule": 200,
    "SaveProjectContext": 300,
    "TodoWrite": 500,
    "WebFetch": 16000,
    "ReadLints": 8000,
    "MCPListTools": 20000,
    "MCPCallTool": 24000,
    "ManageMCPServers": 8000,
    "AskQuestion": 500,
    "FileOutline": 24000,
    "GetUsageStats": 4000,
    "ListSessions": 20000,
}


def _tool_result_limit(fn_name: str) -> int:
    if fn_name == "Read":
        return _read_file_result_char_budget()
    return _TOOL_RESULT_LIMITS.get(fn_name, 6000)


def _truncate_tool_result_for_model(
    result: str,
    fn_name: str,
    *,
    tc_id: str,
    cwd: str,
    state: dict[str, Any] | None,
) -> str:
    """Cap model output while retaining a complete artifact when possible."""
    from tars.agentic.context.replay_evidence import _persist_tool_output_artifact
    from tars.agentic.tools.tool_result_projection import oversized_json_projection

    if fn_name == "CheckoutCommand":
        from tars.agentic.tools.tool_execution_status import internal_checkout_call_ids

        if tc_id in internal_checkout_call_ids.get():
            # This is an executor protocol consumed by Python, not model-facing prose.
            return result
    limit = _tool_result_limit(fn_name)
    total = len(result)
    if total <= limit:
        return result
    artifact_path = ""
    if state is not None and tc_id:
        from tars.agentic.context.replay_evidence import tool_result_artifact_path

        full_chars = (turn_scratch(state).get("_full_output_artifact_chars") or {}).get(str(tc_id)) or next((
            entry.get("full_output_chars") for entry in state.get("_turn_function_chain") or []
            if entry.get("call_id") == tc_id and entry.get("full_output_chars")
        ), 0)
        artifact_path = (
            tool_result_artifact_path(state, cwd, str(tc_id)) if full_chars
            else _persist_tool_output_artifact(state, output=result, cwd=cwd, call_id=str(tc_id))
        )
    if artifact_path:
        truncated_index: dict[str, int] = turn_scratch(state).setdefault("_full_output_artifact_chars", {})
        truncated_index.setdefault(str(tc_id), full_chars or total)
        retrieval = (
            f"The complete returned tool output is archived at {artifact_path}. "
            "Any executor-reported upstream omissions still apply. Reach the rest with Read "
            "(offset/limit) or Grep; shell commands cannot access this remote archive."
        )
    else:
        retrieval = "The complete output could not be archived; omitted results remain unknown."
    if fn_name == "GetPullRequestSnapshot" and artifact_path:
        from tars.agentic.pull_requests.pr_snapshot_projection import project_pr_snapshot

        suffix = f"\n(Inventory projection of {total} chars; {retrieval})"
        projection = project_pr_snapshot(
            result, max(0, limit - len(suffix)), state=state, cwd=cwd, call_id=str(tc_id),
        )
        if projection is not None:
            return projection + suffix
    if fn_name == "Shell":
        execution = ((state or {}).get("_shell_execution_by_source_call") or {}).get(tc_id)
        status = {
            key: execution[key] for key in ("state", "code", "output_truncated", "termination_observed")
            if isinstance(execution, dict) and key in execution
        }
        prefix = "Shell execution: " + json.dumps(status or {"state": "unknown"}) + "\n"
        # The note sits at the cut, so the text still ends with the command's own last lines.
        marker = f"\n[... middle of {total} returned chars omitted. {retrieval} ...]\n"
        available = max(0, limit - len(prefix) - len(marker))
        head = available // 4
        tail = available - head
        return prefix + result[:head] + marker + (result[-tail:] if tail else "")
    if fn_name == "WebFetch" and artifact_path and state is not None:
        from tars.agentic.integrations.web_document_projection import project_web_document

        suffix = f"\n…(section projection of {total} chars; {retrieval})"
        projection = project_web_document(
            result, max(0, limit - len(suffix)), state=state, cwd=cwd, call_id=str(tc_id),
        )
        if projection is not None:
            return projection + suffix
    projection = oversized_json_projection(result, limit) if artifact_path else None
    if projection is not None:
        return projection + f"\n…(JSON projection of {total} chars; {retrieval})"
    return result[:limit] + f"\n…(truncated, {total} chars total; {retrieval})"


def _execute_single_tool(
    tc_id: str,
    fn_name: str,
    fn_args: dict[str, Any],
    cwd: str,
    state: dict[str, Any] | None = None,
    turn_ref: object | None = None,
) -> dict[str, Any]:
    from tars.agentic.tools.remote_tool_bridge import _turn_was_invalidated
    from tars.execution_approval import nonexecuted_result
    from tars.execution_policy import policy_block

    if state is not None and turn_ref is not None and _turn_was_invalidated(state, turn_ref):
        return nonexecuted_result(
            state, tc_id, fn_name, fn_args, "BLOCKED: originating turn cancelled; no operation executed.",
        )
    block = policy_block(state, tc_id, fn_name, fn_args, cwd)
    if block:
        return nonexecuted_result(state, tc_id, fn_name, fn_args, block)
    from tars.agentic.evidence.invocation_evidence import (
        record_external_invocation_evidence,
        redacted_invocation_output,
    )
    from tars.agentic.objective.objective_result_fence import (
        capture_batch,
        objective_step_block,
        promote_results,
    )
    from tars.agentic.tools.tool_dispatch import execute_tool

    batch = [(tc_id, fn_name, fn_args)]
    if state is not None and tc_id not in (state.get("_objective_result_origins") or {}):
        capture_batch(state, batch)
    step_block = objective_step_block(state, batch)
    if step_block:
        return promote_results(state, batch, [
            nonexecuted_result(state, tc_id, fn_name, fn_args, step_block)
        ])[0]
    if fn_name not in {"UpdateObjectiveTree", "NewPrDelivery"} and state is not None:
        from tars.agentic.objective.objective_admission import require_objective_execution

        require_objective_execution(state, tool_names=(fn_name,), tool_calls=batch)
        # Revalidate the exact captured call immediately before side effects.
        capture_batch(state, batch)
    _tool_start = time.monotonic()
    started = True
    try:
        result = execute_tool(
            fn_name, fn_args, cwd, state, call_id=tc_id, turn_ref=turn_ref,
        )
    except Exception as exc:
        execution = ((state or {}).get("_shell_execution_by_source_call") or {}).get(tc_id)
        started = isinstance(execution, dict) and execution.get("started") is True
        _log.error(
            "tool %s crashed after %.1fs: %s",
            fn_name,
            time.monotonic() - _tool_start,
            exc,
            exc_info=True,
        )
        if fn_name == "NewPrDelivery":
            from tars.agentic.pull_requests.new_pr_delivery import failed_delivery_receipt

            result = failed_delivery_receipt(f"{type(exc).__name__}: {exc}")
        else:
            result = f"ERROR: {type(exc).__name__}: {exc}\n\nFix the issue and try again."
        if fn_name == "Shell":
            from tars.agentic.workspace.shell_tools import _SHELL_RECEIPT_PREFIX

            result = _SHELL_RECEIPT_PREFIX + result
    receipt = {"role": "tool", "tool_call_id": tc_id, "content": result}
    from tars.agentic.workspace.mutation_receipts import (
        FILE_MUTATION_SUCCESS_PREFIXES,
        acknowledged_file_mutation,
    )
    if fn_name in FILE_MUTATION_SUCCESS_PREFIXES:
        receipt["mutation_acknowledged"] = acknowledged_file_mutation(fn_name, str(result or ""))
    if not (fn_name == "UpdateObjectiveTree" and state and state.get("_objective_serial_batch")):
        promote_results(state, batch, [receipt])
    result = receipt["content"]
    if fn_name == "Shell" and not receipt.get("objective_stale"):
        invocation_state = state if state is not None else {}
        invocation_evidence = record_external_invocation_evidence(
            invocation_state,
            source_call_id=tc_id,
            fn_name=fn_name,
            fn_args=fn_args,
            output=str(result or ""),
            elapsed_seconds=time.monotonic() - _tool_start,
            started=started,
            cwd=cwd,
        )
        if invocation_evidence is not None:
            result = redacted_invocation_output(invocation_evidence)
        else:
            from tars.agentic.evidence.invocation_output import (
                archive_invocation_output,
                credential_redacted_output,
            )

            archive_invocation_output(
                invocation_state, source_call_id=tc_id, output=str(result or ""), cwd=cwd,
            )
            result = credential_redacted_output(str(result or ""))
    result = _truncate_tool_result_for_model(result, fn_name, tc_id=tc_id, cwd=cwd, state=state)
    _log.info(
        "tool %s completed in %.1fs result_len=%d",
        fn_name,
        time.monotonic() - _tool_start,
        len(result),
    )
    return {**receipt, "content": result}
