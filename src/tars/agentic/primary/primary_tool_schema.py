"""Expose primary planning authority without changing legacy adapter contracts."""
from __future__ import annotations

from copy import deepcopy


def core_planning_tools(tools, *, settled_root=False):
    """Keep ordinary plan edits executable without hydrating advanced controls."""
    allowed = {
        "set_user_constraints", "revise_node", "create_node", "change_focus", "complete_node",
    }
    selected_work = ""
    if settled_root:
        allowed.add("create_root")
        selected_work = (
            "The focused root is settled. Use create_root, create_node, and change_focus "
            "in that order to select newly authorized work. "
        )
    else:
        allowed.add("reconcile_root")
    result = []
    for original in tools:
        if original.get("name") != "UpdateObjectiveTree":
            result.append(original)
            continue
        tool = deepcopy(original)
        actions = tool["parameters"]["properties"]["actions"]
        actions["items"]["anyOf"] = [
            choice for choice in actions["items"]["anyOf"]
            if choice["properties"]["kind"].get("const") in allowed
        ]
        tool["description"] = (
            f"Maintain the current plan at the projected revision. {selected_work}"
            "Refine the placeholder child "
            "with revise_node, add concrete steps with create_node, and select work with "
            "change_focus. revise_node cannot change the root: when its outcome or criteria need it, "
            "put one reconcile_root with a reason first. "
            "Combine related changes in one call, and start the work in the same "
            "response: Read, Grep, Glob, FileOutline, Write and MultiFileBulkStrReplace sent with a "
            "plan update run under it once it is committed. Shell (even ls, cat or git status), "
            "Delete and deliveries sent with a plan update are blocked and cost a step, so send "
            "them in the next step. "
            "complete_node cites original tool-result source_call_ids by criterion; "
            "terminal work_selection can commit the same completion without another call. "
            "set_user_constraints records changed source-quoted restrictions only; "
            "no empty declaration is required. The planning pack adds advanced controls."
        )
        result.append(tool)
    return result


def planning_tools(tools, *, primary):
    result = []
    for original in tools:
        if primary and original.get("name") == "VerifyObjectiveEvidence":
            continue
        if original.get("name") != "UpdateObjectiveTree":
            result.append(original)
            continue
        tool = deepcopy(original)
        choices = tool["parameters"]["properties"]["actions"]["items"]["anyOf"]
        excluded = (
            {"complete_from_children", "refresh_delivery_sha"} if primary
            else {"set_user_constraints", "revise_node"}
        )
        choices = [choice for choice in choices
                   if choice["properties"]["kind"].get("const") not in excluded]
        for choice in choices:
            kind = choice["properties"]["kind"].get("const")
            if primary and kind == "complete_node":
                choice["properties"].pop("acceptance_record_ids", None)
                choice.setdefault("required", []).append("evidence_by_criterion")
            if not primary and kind in {"reconcile_root", "retire_node"}:
                choice["properties"].pop("reason", None)
                choice["properties"]["source_quote"] = {
                    "type": "string", "minLength": 1, "maxLength": 1000,
                }
                choice.setdefault("required", []).append("source_quote")
        tool["parameters"]["properties"]["actions"]["items"]["anyOf"] = choices
        if primary:
            tool["description"] = (
                "Repair the delivery plan at the projected revision. You interpret user "
                "intent: reconcile_root and retire_node accept a correction reason; "
                "revise_node refines unfinished children, not roots. Combine set_user_constraints, "
                "goal changes, retirement and replacement focus in one atomic update. "
                "Actions run in order: select work before declaring its local limits; "
                "retire obsolete children before completing their parent. "
                "Use retired_constraint_ids with retirement_reason for mistaken, expired "
                "or superseded restrictions; retain independent user limits and approvals. "
                "complete_node maps every criterion to observed tool-call IDs in "
                "evidence_by_criterion; cite the final outcome, not an upstream step. "
                "Completed, blocked or retired work may remain "
                "settled without a successor; select concrete work before further execution. "
                "Do not invent a task just to close a milestone. Call separately from execution."
            )
        result.append(tool)
    return result
