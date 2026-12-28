from __future__ import annotations

import json
import logging
from typing import Any

from tars.agentic.context.save_context_tools import _exec_save_project_context, _exec_save_rule
from tars.agentic.evidence.tool_evidence import _manage_evidence_result
from tars.agentic.pull_requests.new_pr_delivery import execute_new_pr_delivery
from tars.agentic.pull_requests.pr_file_tool import get_pull_request_file
from tars.agentic.pull_requests.pr_review_fix_execution import execute_pr_review_fix_delivery
from tars.agentic.pull_requests.pr_snapshot_tool import get_pull_request_snapshot
from tars.agentic.pull_requests.pr_usage_checkpoint import (
    bind_pending_pr_usage_call,
    confirm_pr_usage_snapshot,
)
from tars.agentic.tools.session_messages import SESSION_MESSAGE_TOOLS, execute_session_message_tool
from tars.agentic.tools.tool_misc import (
    _exec_ask_user,
    _exec_fetch_url,
    _exec_lint_check,
    _exec_manage_tasks,
    _exec_switch_mode,
    _exec_web_search,
    _exec_write_file,
)
from tars.agentic.tools.tool_schema import _BROWSER_TOOLS, _exec_request_tool_pack
from tars.agentic.tools.tool_timeout import timeout_seconds_for_args
from tars.agentic.usage._usage import (
    format_pr_footer,
    summarize_usage,
    usage_checkpoint,
    usage_since_pr_checkpoint,
)
from tars.agentic.usage.execution_budget import plan_before_mutation_block
from tars.agentic.usage.usage_state import USAGE_LOCK, snapshot_usage_state
from tars.agentic.workspace.file_safety import _reject_unbounded_timeout_arg
from tars.agentic.workspace.multi_file_bulk_str_replace import _exec_multi_file_bulk_str_replace
from tars.agentic.workspace.search_tools import _exec_glob, _exec_grep
from tars.agentic.workspace.shell_tools import _exec_bash
from tars.agentic.workspace.tool_file_mutations import _exec_delete_file
from tars.agentic.workspace.tool_file_ops import _exec_file_outline, _exec_read_file
from tars.chat_csv_query import query_chat_attachment
from tars.chat_text import read_chat_attachment
from tars.runtime_context import turn_resources
from tars.skills.runtime_state import read_skill

_log = logging.getLogger("tars.agentic")


def execute_tool(
    name: str,
    args: dict[str, Any],
    cwd: str,
    state: dict[str, Any] | None = None,
    call_id: str | None = None,
    turn_ref: object | None = None,
) -> str:
    from tars.agentic.tools.remote_tool_bridge import _turn_was_invalidated
    from tars.execution_policy import policy_block, policy_for_state

    if state is not None and turn_ref is not None and _turn_was_invalidated(state, turn_ref):
        return "BLOCKED: originating turn cancelled; no operation executed."
    block = policy_block(state, call_id or "direct-tool", name, args, cwd, publish=True)
    if block:
        return block
    if name == "ReadLints" and policy_for_state(state).configured:
        return (
            "BLOCKED: ReadLints requires an exact future executable plan "
            "(nonretryable); no operation executed."
        )
    _log.info("execute_tool: %s args=%s", name, json.dumps(args, ensure_ascii=False, default=str))
    _reject_unbounded_timeout_arg(args, name)

    plan_block = plan_before_mutation_block(state, name, args)
    if plan_block:
        return plan_block
    if name == "ReadChatAttachment":
        return read_chat_attachment(args, state)
    if name == "QueryChatAttachment":
        return query_chat_attachment(args, state)
    if name == "SelectPrWork":
        from tars.agentic.pull_requests.pr_work_scope import select_pr_work

        return select_pr_work(args, state, call_id or "")
    if name == "UpdateObjectiveTree":
        from tars.agentic.objective.objective_tool import execute_objective_update

        return execute_objective_update(args, state, call_id)
    if name == "VerifyObjectiveEvidence":
        from tars.agentic.objective.objective_evidence_tool import verify_objective_evidence
        from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError

        try:
            result = verify_objective_evidence(state, args)
            if state is not None and call_id:
                state.setdefault("_objective_verification_status_by_call", {})[call_id] = "verified"
            return result
        except ObjectiveRuntimeError as exc:
            if exc.status not in {
                "invalid_acceptance", "revision_conflict", "unverified_criterion",
                "unsupported_criteria",
            }:
                raise
            if state is not None and call_id:
                state.setdefault("_objective_verification_status_by_call", {})[call_id] = exc.status
            return f"BLOCKED: Objective evidence verification rejected ({exc.status}): {exc}"
    if name == "RequestToolPack":
        return _exec_request_tool_pack(args["pack"], state)
    if name == "ReadProjectContext":
        from tars.agentic.context.project_context_tools import read_project_context

        return read_project_context(args, cwd, state)
    if name == "ManageEvidence":
        return _manage_evidence_result(state, call_id)
    if name == "ListInvocationEvidence":
        from tars.agentic.evidence.invocation_evidence_index import list_invocation_evidence

        return list_invocation_evidence(state, args, lookup_call_id=call_id)
    if name == "NewPrDelivery":
        return execute_new_pr_delivery(args, cwd, state, call_id)
    if name == "PrReviewFixDelivery":
        return execute_pr_review_fix_delivery(args, cwd, state, call_id)
    if name == "GetPullRequestSnapshot":
        result = get_pull_request_snapshot(
            args["pr"], cwd, timeout_seconds_for_args("GetPullRequestSnapshot", args),
            known_head_ref_oid=args.get("known_head_ref_oid"),
            known_base_ref_oid=args.get("known_base_ref_oid"),
        )
        if state is not None:
            confirm_pr_usage_snapshot(state, args["pr"], result)
        return result
    if name == "GetPullRequestReviewHistory":
        from tars.agentic.pull_requests.pr_review_history_tool import get_pull_request_review_history

        return get_pull_request_review_history(
            args["pr"], cwd, timeout_seconds_for_args(name, args), args.get("limit", 8),
            args.get("reviewer_login"), args.get("offset", 0),
        )
    if name == "GetPullRequestFile":
        return get_pull_request_file(
            args["pr"], args["revision"], args["path"], cwd,
            timeout_seconds_for_args(name, args),
            start_line=args.get("start_line", 1), end_line=args.get("end_line"),
        )
    if name == "Shell":
        bind_pending_pr_usage_call(state, call_id, str(args["command"]))
        output = _exec_bash(
            args["command"], cwd, timeout_seconds_for_args("Shell", args), state,
            explicit_timeout=args.get("timeout_seconds") is not None,
            call_id=call_id, turn_ref=turn_ref,
        )
        if state is not None:
            from tars.agentic.pull_requests.delivery_boundary import record_delivery_boundary

            record_delivery_boundary(state, entries=[{
                "name": "Shell", "call_id": call_id,
                "arguments_json": json.dumps(args), "output": output,
            }])
        return output
    if name == "Read":
        return _exec_read_file(
            args["path"], cwd, args.get("start_line"), args.get("end_line"), state
        )
    if name == "ViewImage":
        from tars.agentic.tools.tool_image_input import local_image_result

        return local_image_result(args["path"], cwd, state, call_id)
    if name == "ReadSkill":
        return read_skill(state or {}, args["name"])
    if name == "GetObjectiveConstraint":
        from tars.agentic.objective.objective_constraint_tool import get_objective_constraint
        from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError

        try:
            return get_objective_constraint(state, args)
        except ObjectiveRuntimeError as exc:
            if exc.status not in {"invalid_constraint_cursor", "revision_conflict"}:
                raise
            return (
                f"BLOCKED: Objective constraint read rejected ({exc.status}): {exc}. "
                "Refresh the committed Objective Tree projection and use the verified "
                "local-step constraint indices, not the root constraint indices."
            )
    if name == "ListObjectiveWork":
        from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
        from tars.agentic.objective.objective_work_tool import list_objective_work

        try:
            return list_objective_work(state, args)
        except ObjectiveRuntimeError as exc:
            if exc.status not in {"invalid_work_cursor", "revision_conflict"}:
                raise
            return f"BLOCKED: Objective work listing rejected ({exc.status}): {exc}."
    if name == "FileOutline":
        return _exec_file_outline(args["path"], cwd)
    if name == "MultiFileBulkStrReplace":
        return _exec_multi_file_bulk_str_replace(args["files"], cwd, state)
    if name == "Write":
        return _exec_write_file(args["path"], args["content"], cwd, state)
    if name == "Delete":
        return _exec_delete_file(args["path"], cwd, state)
    if name == "Grep":
        if policy_for_state(state).configured:
            from tars.agentic.workspace.file_safety import _resolve_path
            from tars.agentic.workspace.search_tools import _python_grep_fallback

            return _python_grep_fallback(
                args["pattern"], _resolve_path(args.get("path") or cwd, cwd),
                cwd, args.get("include"),
            )
        return _exec_grep(args["pattern"], cwd, args.get("path"), args.get("include"))
    if name == "Glob":
        return _exec_glob(args["pattern"], cwd, args.get("path"))
    if name == "WebSearch":
        return _exec_web_search(args["query"], cwd)
    if name == "GenerateImage":
        from tars.agentic.integrations.image_generation import generate_azure_image

        return generate_azure_image(
            prompt=args["prompt"],
            cwd=cwd,
            output_path=args.get("output_path"),
            size=args.get("size", "1024x1024"),
            quality=args.get("quality", "medium"),
        )
    if name == "GenerateVideo":
        from tars.agentic.integrations.video_generation import generate_sora_video

        return generate_sora_video(
            prompt=args["prompt"],
            cwd=cwd,
            output_path=args.get("output_path"),
            size=args.get("size", "720x1280"),
            seconds=int(args.get("seconds") or 4),
            reference_path=args.get("reference_path"),
            poll_interval_seconds=int(args.get("poll_interval_seconds") or 20),
            poll_timeout_seconds=int(args.get("poll_timeout_seconds") or 900),
        )
    if name in {"GenerateNarration", "GenerateSpeech"}:
        from tars.agentic.integrations.narration_generation import generate_azure_narration

        return generate_azure_narration(
            text=args["text"],
            cwd=cwd,
            output_path=args.get("output_path"),
            voice=args.get("voice"),
            speaker_profile_id=args.get("speaker_profile_id"),
            rate=args.get("rate", "-6%"),
        )
    if name == "SwitchMode":
        return _exec_switch_mode(args["target_mode_id"], args.get("explanation", ""), state)
    if name == "SemanticSearch":
        from tars.agentic.workspace.explore_tool import _exec_semantic_search

        return _exec_semantic_search(
            args["query"], cwd, args.get("limit", 10),
            turn_resources(state).on_progress if state else None,
        )
    if name == "explore":
        from tars.agentic.workspace.explore_tool import _exec_explore

        return _exec_explore(args["question"], cwd, state)
    if name == "Task":
        from tars.agentic.subagents import dispatch_task

        return dispatch_task(args, cwd, state)
    if name == "AwaitShell":
        from tars.agentic.subagents import dispatch_await_task

        return dispatch_await_task(args, state, turn_ref=turn_ref)
    if name == "SaveRule":
        return _exec_save_rule(
            args["title"], args["rule"], cwd, args.get("supersedes"),
        )
    if name == "SaveProjectContext":
        return _exec_save_project_context(
            args["operation"],
            args["id"],
            cwd,
            text=args.get("text", ""),
            paths=args.get("paths"),
            supersedes=args.get("supersedes"),
            kind=args.get("kind"),
            scope=args.get("scope"),
            state=state,
            call_id=call_id,
        )
    if name == "TodoWrite":
        return _exec_manage_tasks(args["tasks"], state or {}, bool(args.get("replace")))
    if name == "WebFetch":
        return _exec_fetch_url(args["url"])
    if name == "ReadLints":
        return _exec_lint_check(args["paths"], cwd)
    if name in {"MCPListTools", "MCPCallTool"}:
        from tars.agentic.integrations.app_mcp import call_app_mcp

        return call_app_mcp(name, args, cwd, state, turn_ref)
    if name == "ManageMCPServers":
        from tars.agentic.integrations.mcp_config import manage_mcp_servers

        return manage_mcp_servers(
            cwd=cwd,
            operation=args["operation"],
            name=args.get("name"),
            transport=args.get("transport", "stdio"),
            command=args.get("command"),
            args=args.get("args"),
            env=args.get("env"),
            server_cwd=args.get("cwd"),
            url=args.get("url"),
            headers=args.get("headers"),
        )
    if name in _BROWSER_TOOLS:
        from tars.agentic.integrations.local_browser import execute_local_browser_tool

        return execute_local_browser_tool(name, args, cwd, state, call_id or "")
    if name == "AskQuestion":
        return _exec_ask_user(args["questions"], state or {})
    if name in SESSION_MESSAGE_TOOLS:
        return execute_session_message_tool(name, args, state, call_id)
    if name == "GetUsageStats":
        return _exec_get_session_usage_stats(state or {})
    raise RuntimeError(f"Unknown tool: {name}")


def _exec_get_session_usage_stats(state: dict[str, Any]) -> str:
    """Render the PR-delta usage snapshot + the canonical PR footer line."""
    usage_state = snapshot_usage_state(state)
    delta_state = usage_since_pr_checkpoint(usage_state)
    snapshot = summarize_usage(delta_state)
    snapshot["scope"] = "since_last_pr_footer"
    snapshot["session_totals"] = summarize_usage(state)["totals"]
    snapshot["footer_line"] = format_pr_footer(delta_state)
    with USAGE_LOCK:
        pending = state.get("_pending_pr_usage_checkpoint")
        if isinstance(pending, dict) and pending.get("pr_url"):
            snapshot["pending_pr_url"] = pending["pr_url"]
        else:
            state["_pending_pr_usage_checkpoint"] = {
                "usage": usage_checkpoint(usage_state),
                "footer_line": snapshot["footer_line"],
                "call_id": None,
            }
    return json.dumps(snapshot, ensure_ascii=False, indent=2)
