"""Provider output schema; rendering does not depend on validating this metadata."""
from typing import Any

from tars.agentic.primary.primary_terminal_constraints import constraint_selection_schema
from tars.agentic.primary.primary_terminal_work import work_selection_schema
from tars.agentic.pull_requests.delivery_context import delivery_assessment_schema
from tars.turn_status import TERMINAL_STATUSES

TERMINAL_RESPONSE_SCHEMA_NAME = "tars_terminal_response"


TERMINAL_RESPONSE_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "answer": {
            "type": "string",
            "description": (
                "Direct plain-language answer with key evidence and caveats. "
                "Do not repeat next_action or no_next_action_reason."
            ),
        },
        "next_action": {
            "type": "string",
            "description": (
                "One proposed follow-up action (or exact operation for approval), "
                "or '' iff next_action_kind is none."
            ),
        },
        "no_next_action_reason": {
            "type": "string",
            "description": (
                "Concrete blocker or explicit user limit preventing an applicable follow-up; "
                "'' otherwise."
            ),
        },
        "no_next_action_scope": {
            "type": ["string", "null"],
            "enum": ["current_step", "root", "user_limit", None],
            "description": (
                "Null when no_next_action_reason is ''. current_step: only this path is "
                "exhausted; root: blocked root with root hold (no next_work); user_limit: "
                "user asked to stop (follow_up_requested=false)."
            ),
        },
        "follow_up_requested": {
            "type": "boolean",
            "description": (
                "True if an applicable direct user instruction or standing preference "
                "asks for a next TARS action."
            ),
        },
        "next_action_prerequisite": {
            "type": "string",
            "description": "Observed unmet condition required before a proposed continuation; '' if none.",
        },
        "status": {
            "type": "string",
            "enum": list(TERMINAL_STATUSES),
            "description": (
                "Current request state: working continues this turn; completed fulfills the "
                "request; needs_input awaits a real user decision; blocked marks an unmet "
                "external prerequisite with no authorized alternative."
            ),
        },
        "execution_scope": {
            "type": "string",
            "enum": ["answer", "step", "goal"],
            "description": (
                "goal: authorized to pursue outcome across approaches (keep working if feasible); "
                "step: bounded experiment/review; answer: explanation/status only, including a "
                "command run just to report its outcome, pass or fail (leave work_selection null)."
            ),
        },
        "blocker_call_id": {
            "type": "string",
            "description": "Current-turn source_call_id supporting this blocker, or ''.",
        },
        "next_action_kind": {
            "type": "string",
            "enum": ["execute", "wait", "input", "approval", "none"],
            "description": (
                "execute: runnable now on selection; wait: unmet external prerequisite; "
                "input: open user decision/info; approval: explicit permission; "
                "none: no follow-up (next_action='')."
            ),
        },
        "next_action_scope": {
            "type": "string",
            "enum": ["continuation", "correction", "new_goal"],
            "description": (
                "continuation: same goal/limits; correction: changed limit/strategy; "
                "new_goal: distinct outcome."
            ),
        },
        "next_action_basis": {
            "type": ["string", "null"],
            "enum": ["required_work", "additional_confidence", "behavior_change", None],
            "description": (
                "Null unless next_action_kind is execute (or input with behavior_change). "
                "Distinguishes unmet requirement, optional extra confidence, or behavior change."
            ),
        },
        "constraint_selection": {
            **constraint_selection_schema(),
            "description": (
                "Changed source-quoted restrictions/standing preferences at the committed "
                "revision, or null when unchanged."
            ),
        },
        "work_selection": {
            **work_selection_schema(),
            "description": (
                "Atomic evidence-backed milestone completion and next-step selection at the "
                "committed revision, or null when unchanged/no primary work is selected. "
                "Read-only reviews may complete work here. A delivered assessment requires "
                "completion of the unfinished focused root by exact node_id, not just its active "
                "child. Complete children before parents; never cite skill/planning calls. "
                "When status is completed, nothing is left or offered, and a check run after your "
                "last edit passed or the user told you to stop there (user_limit), "
                "leave this null: TARS records completion from this turn's "
                "edits and that check."
            ),
        },
        "review_scope_action": {
            "type": "string",
            "enum": ["none", "end"],
            "description": (
                "end exits the PR-review phase (use with working in review-and-fix cycles); "
                "none keeps it."
            ),
        },
        "delivery_assessment": {
            **delivery_assessment_schema(),
            "description": (
                "Cumulative assessment of the usable root deliverable (holds, working_context, "
                "counts linked to source_call_ids), or null for unrelated chat, or null for a "
                "verified completed change (see work_selection)."
            ),
        },
    },
    "required": ["answer", "status", "execution_scope", "blocker_call_id", "follow_up_requested", "next_action_basis",
                 "next_action", "no_next_action_reason", "no_next_action_scope", "next_action_prerequisite",
                 "next_action_kind", "next_action_scope",
                 "constraint_selection", "work_selection", "review_scope_action", "delivery_assessment"],
    "additionalProperties": False,
}


def terminal_response_text_format(*, verbosity: str) -> dict[str, Any]:
    """Responses API text payload for an answer and task-facing next action."""
    return {
        "verbosity": verbosity,
        "format": {
            "type": "json_schema",
            "name": TERMINAL_RESPONSE_SCHEMA_NAME,
            "strict": True,
            "schema": TERMINAL_RESPONSE_JSON_SCHEMA,
        },
    }
