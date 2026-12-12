"""Fail closed when dependent mutations share an execution batch."""
from __future__ import annotations

from tars.agentic.tools.tool_execution_status import server_nonexecuted_result
from tars.agentic.tools.tool_mutation import tool_can_mutate
from tars.agentic.workspace.shell_command_intent import command_kinds


def reject_browser_selection_batch(batch, state):
    browsers = [(name, args) for _, name, args in batch if name.startswith("browser_")]
    if len(browsers) > 1 and any(
        name in {"browser_connect", "browser_select_tab"}
        or (name == "browser_navigate" and isinstance(args, dict)
            and bool(str(args.get("cdp_endpoint") or args.get("cdpEndpoint") or "").strip()))
        for name, args in browsers
    ):
        return [server_nonexecuted_result(
            state, call_id, "BLOCKED: confirm the browser connection or tab selection in a "
            "separate batch before other browser calls; no tools in this batch were executed.",
        ) for call_id, _, _ in batch]
    return None


def reject_mixed_mutations(batch, state):
    browser_block = reject_browser_selection_batch(batch, state)
    if browser_block is not None:
        return browser_block
    delivery_indexes = set()
    for index, (_, name, args) in enumerate(batch):
        if name in {"NewPrDelivery", "PrReviewFixDelivery"}:
            delivery_indexes.add(index)
        if name == "Shell":
            command = str(args.get("command") or "")
            kinds = command_kinds(command)
            if any(kind in {"push", "pr_create"} for kind in kinds):
                delivery_indexes.add(index)
    if delivery_indexes and len(batch) > 1 and (
        len(delivery_indexes) > 1 or any(
            tool_can_mutate(name, args) and index not in delivery_indexes
            for index, (_, name, args) in enumerate(batch)
        )
    ):
        return [server_nonexecuted_result(
            state, call_id,
            "BLOCKED: delivery and other mutations must execute in separate tool batches; "
            "no tools in this batch were executed.",
        ) for call_id, _, _ in batch]
    names = {name for _, name, _ in batch}
    if "Delete" not in names or not names.intersection(
        {"MultiFileBulkStrReplace", "Write"}
    ):
        return None
    return [server_nonexecuted_result(
        state, call_id,
        "BLOCKED: edits and deletions cannot share a tool batch. Apply and verify "
        "the atomic source edits before issuing dependent deletions separately; "
        "no tools in this batch were executed.",
    ) for call_id, _, _ in batch]
