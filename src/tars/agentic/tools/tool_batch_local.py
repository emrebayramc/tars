"""Local batch execution, read caching, and file-mutation serialization."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from tars.agentic.tools.tool_definitions_browser import BROWSER_TOOL_NAMES
from tars.agentic.tools.tool_execution_status import mark_server_nonexecuted
from tars.agentic.workspace.mutation_guards import _modularity_guard_edit_block


def execute_local_batch(batch, executable, results_map,  cwd, state,
                        capture_read_revision, turn_ref=None):
    import tars.agentic.tools.tool_dedup as _tool_dedup
    import tars.agentic.tools.tool_runtime as _tool_runtime
    serial_tools = frozenset({"MultiFileBulkStrReplace", "Write", "Delete"}) | BROWSER_TOOL_NAMES

    ready: list[tuple[str, str, dict[str, Any]]] = []
    for tc_id, fn_name, fn_args in executable:
        modularity_block = _modularity_guard_edit_block(
             fn_name, fn_args, cwd, state
        )
        blocked_streak = (
            modularity_block
            or _tool_dedup._check_str_replace_failure_loop(tc_id, fn_name, fn_args, cwd, state)
            or _tool_dedup._check_str_replace_streak(tc_id, fn_name, fn_args, cwd, state)
        )
        if blocked_streak:
            results_map[tc_id] = mark_server_nonexecuted(state, blocked_streak)
            continue
        blocked_search = _tool_dedup._check_dedup_search(fn_name, fn_args, state, tc_id)
        if blocked_search:
            results_map[tc_id] = blocked_search
            continue
        ready.append((tc_id, fn_name, fn_args))

    serial: list[tuple[str, str, dict[str, Any]]] = []
    parallel: list[tuple[str, str, dict[str, Any]]] = []
    for item in ready:
        (serial if item[1] in serial_tools else parallel).append(item)

    if parallel:
        for tc_id, fn_name, fn_args in parallel:
            capture_read_revision(tc_id, fn_name, fn_args, cwd, state)
        if len(parallel) == 1:
            tc_id, fn_name, fn_args = parallel[0]
            results_map[tc_id] = _tool_runtime._execute_single_tool(
                tc_id, fn_name, fn_args, cwd, state, turn_ref=turn_ref,
            )
        else:
            with ThreadPoolExecutor(max_workers=min(len(parallel), 6)) as pool:
                futures = {
                    pool.submit(
                        _tool_runtime._execute_single_tool, tc_id, fn_name, fn_args, cwd, state,
                        turn_ref=turn_ref,
                    ): tc_id
                    for tc_id, fn_name, fn_args in parallel
                }
                for future in as_completed(futures):
                    tc_id = futures[future]
                    results_map[tc_id] = future.result()

    for tc_id, fn_name, fn_args in serial:
        results_map[tc_id] = _tool_runtime._execute_single_tool(
            tc_id, fn_name, fn_args, cwd, state, turn_ref=turn_ref,
        )

    return [results_map[tc_id] for tc_id, _, _ in batch]
