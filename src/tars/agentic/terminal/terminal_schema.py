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
                "Direct answer in plain language, with the evidence that changes the decision "
                "and any material limit. Use next_action for later work or approval and "
                "no_next_action_reason for a required stopping reason. Do not repeat those here."
            ),
        },
        "next_action": {
            "type": "string",
            "description": (
                "One later action for selection, or the empty string exactly when "
                "next_action_kind is none. Do authorized required work now. "
                "Hand off a finished bounded request with evidence and material caveats; an open "
                "parent objective does not require a recommendation. For approval, name the exact operation."
            ),
        },
        "no_next_action_reason": {
            "type": "string",
            "description": (
                "Describe the concrete blocker or the explicit user limit that prevents "
                "an otherwise applicable follow-up. Leave empty when no follow-up is "
                "called for, when proposing an action, or when continuing this turn."
            ),
        },
        "no_next_action_scope": {
            "type": ["string", "null"],
            "enum": ["current_step", "root", "user_limit", None],
            "description": (
                "Null when there is no no_next_action_reason. current_step means only this "
                "step or evidence path is exhausted; the root can still be in progress. "
                "A finished step needs no stopping reason unless follow-up was requested. "
                "Claim a root-wide blocker only with a blocked assessment and a source-linked root hold. "
                "An old case hold or one failed tool is not a whole-goal blocker. "
                "Offer an actionable unblocking step, including wait/input/approval when "
                "appropriate, even when execution cannot continue now. "
                "Do not select next_work with a root-wide reason. Use user_limit only when "
                "the user explicitly asks to stop or not receive a recommendation; state "
                "that instruction as the reason and set follow_up_requested=false."
            ),
        },
        "follow_up_requested": {
            "type": "boolean",
            "description": (
                "An applicable direct user instruction, including a retained standing "
                "preference, asks for a next TARS action on this task. False for general "
                "advice or explanation without such an instruction."
            ),
        },
        "next_action_prerequisite": {
            "type": "string",
            "description": (
                "Observed condition required before a proposed continuation can be attempted; "
                "empty when no such condition exists. This is work state, not a user restriction."
            ),
        },
        "status": {
            "type": "string",
            "enum": list(TERMINAL_STATUSES),
            "description": (
                "State of the current user request, not deployment or the overall goal. "
                "working reports progress and continues this turn; completed means "
                "the requested outcome is fulfilled. If the user asked to solve the "
                "overall problem and one approach failed, continue a feasible alternative "
                "now; if only that approach was authorized, offer the next one for selection. "
                "Elapsed time or call count is not completion. needs_input requires a genuinely "
                "missing user decision after newer direct instructions are applied; a "
                "historical handover alone does not create that ambiguity. "
                "blocked identifies a concrete unmet external prerequisite or failed "
                "operation. One failed setup path is not a blocker if an authorized alternative works."
            ),
        },
        "execution_scope": {
            "type": "string",
            "enum": ["answer", "step", "goal"],
            "description": (
                "goal when the latest applicable direct user instruction authorizes pursuing "
                "the outcome across approaches, including working until success while the "
                "user is away. step for a bounded experiment or review. answer when "
                "the requested deliverable is an explanation, status or history, even "
                "if you retrieved sources. Leave work_selection null; answering does "
                "not complete inherited work or require a continuation. "
                "A later direct goal instruction overrides a selected single-step proposal. "
                "For goal, unfinished feasible work requires working, not a final report "
                "or an executable recommendation asking the user to continue."
            ),
        },
        "blocker_call_id": {
            "type": "string",
            "description": (
                "Recorded operation that actually supports this blocker after the "
                "latest user instruction; never cite an unrelated prior call. "
                "Empty when no operation supports the blocker."
            ),
        },
        "next_action_kind": {
            "type": "string",
            "enum": ["execute", "wait", "input", "approval", "none"],
            "description": (
                "execute: TARS can attempt the task now after selection; wait: an "
                "external job, future time, or other unmet prerequisite prevents it. "
                "State that condition in next_action_prerequisite. Waiting does not "
                "offer a Run button, schedule a task, or ask the user to keep checking. input: "
                "information or an open-ended user decision is needed; approval: "
                "explicit permission for the proposed operation is needed, presented "
                "as Approve / Don't approve choices; none: "
                "no useful follow-up is proposed. A permission request is approval, "
                "not input or execute. none requires an empty next_action."
            ),
        },
        "next_action_scope": {
            "type": "string",
            "enum": ["continuation", "correction", "new_goal"],
            "description": (
                "continuation: same goal and restrictions; correction: changed restriction "
                "or strategy; new_goal: distinct outcome, including a new experiment "
                "offered when retained_settled_root is true."
            ),
        },
        "next_action_basis": {
            "type": ["string", "null"],
            "enum": ["required_work", "additional_confidence", "behavior_change", None],
            "description": (
                "null unless next_action_kind is execute, or input with behavior_change. "
                "For execute, distinguish an unmet user requirement, optional extra confidence, or an "
                "unselected change to the user's chosen behavior. State optional coverage as a caveat; "
                "offer it as a separate goal only when asked for follow-up. For a behavior change, "
                "explain the agreed and alternative outcomes and ask for a choice (input), not execution. "
                "Use behavior_change or null for that input question. "
                "A directly requested change is authorized work."
            ),
        },
        "constraint_selection": {
            **constraint_selection_schema(),
            "description": (
                "Changed source-quoted restrictions and standing preferences at the "
                "projected revision. Record a new standing preference with session scope. "
                "Use null when unchanged; an empty declaration is not required. "
                "Existing restrictions remain unless explicitly retired. When also providing "
                "nonempty work_selection, use the same committed revision; both commit atomically."
            ),
        },
        "work_selection": {
            **work_selection_schema(),
            "description": (
                "Commit evidence-backed milestone completion and select remaining work "
                "atomically, independently of turn status and overall delivery status. "
                "Map each completed criterion to observed call IDs with "
                "evidence_kind=observation, or use evidence_kind=answer and [] when "
                "the final answer delivers that criterion. If blocked and using answer "
                "evidence, do not complete the root in the same selection. This selection also "
                "updates a previously observation-typed criterion atomically. Do not cite skill "
                "loads or planning tools as outcome evidence. Complete "
                "children before parents. Use node_id=null to complete the active step at "
                "expected_revision. Select concrete next_work when continuing "
                "execution; a completed milestone may remain settled without a successor "
                "even when the broader goal is unfinished. "
                "select needs only an existing node_id; create needs outcome and nonempty "
                "criteria. Use next_work=null when no next step is selected, never a "
                "placeholder with empty fields. A negative experiment may complete its "
                "investigation without achieving the goal. Do not leave finished work "
                "active or repeat it to reconstruct evidence. Null when unchanged or "
                "outside execute mode. A status or analysis answer may complete the "
                "current request while inherited execution remains unfinished; leave "
                "that work unchanged rather than completing or resuming it just to "
                "publish the answer. An empty completions list with next_work=null is a "
                "no-op whose revision is ignored. When changing work alongside "
                "constraint_selection, use the same last "
                "committed expected_revision; rejected updates do not advance it. "
                "Both selections commit atomically. "
                "Selecting work here does not offer or authorize a new user action; "
                "next_action remains your separate recommendation."
            ),
        },
        "review_scope_action": {
            "type": "string",
            "enum": ["none", "end"],
            "description": (
                "end leaves the PR-review phase so already-authorized work can continue "
                "in the selected mode; it grants no new permission. In a review-and-fix "
                "cycle, use end with working to fix findings or proceed after a clean review. "
                "none retains the phase."
            ),
        },
        "delivery_assessment": {
            **delivery_assessment_schema(),
            "description": (
                "Assess the user's usable deliverable separately from completion of this turn. "
                "Assess the usable root deliverable, not just the selected substep. "
                "Carry forward the cumulative root decision and its remaining gap. "
                "For an executable continuation, state the root decision at stake and "
                "name its focused-root criterion ID. For favorable and unfavorable "
                "results, describe the acceptance gap reduced, prerequisite resolved, "
                "viable approach ruled out, or delivery decision changed. Progress counts "
                "even when an independent hold keeps the overall delivery blocked. "
                "If the requested work is done, report any unmeasured coverage as a caveat, "
                "not a new required step. A handoff does not claim release or deployment. "
                "Use holds for exhausted evidence (sources, coverage, exact missing trigger "
                "and unblock condition), working_context for reusable access/artifact "
                "references including hashes, and counts for distinct scoped progress "
                "categories. Link each record to observed source_call_ids; empty lists "
                "mean no updates. Resolving a hold needs fresh evidence, not approval. "
                "Null for unrelated conversation. This is your assessment, not verified success."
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
