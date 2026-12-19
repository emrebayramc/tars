"""Source-quoted restrictions with explicit session, objective, and turn scope."""
from __future__ import annotations

from hashlib import sha256
from typing import Literal

from tars.agentic.objective.objective_reducer import ValidationContext
from tars.agentic.objective.objective_runtime import ObjectiveRuntimeError
from tars.agentic.objective.objective_state import (
    ChangeSet,
    Operation,
    Record,
    RecordConstraints,
    ReviseNode,
    Revision,
    Text,
)
from tars.agentic.objective.objective_work_view import ObjectiveContractError
from tars.agentic.primary.primary_turn_scope import (
    primary_instruction_text,
    primary_scope_for_state,
)


class ConstraintRecord(Record):
    id: Text
    source_id: Text
    quote: Text
    scope: Literal["session", "objective", "turn"]
    source_turn_uid: Text | None = None
    work_node_id: Text | None = None
    source_kind: Literal[
        "user_request", "selected_proposal", "recorded_instruction",
    ] = "recorded_instruction"


def validated_records(value):
    if value is None:
        return None
    if not isinstance(value, list):
        raise ObjectiveRuntimeError("invalid_output", "source restrictions must be a list")
    try:
        for record in value:
            ConstraintRecord.model_validate(record)
    except ValueError as error:
        raise ObjectiveRuntimeError(
            "invalid_output", "invalid source restriction record",
        ) from error
    return [dict(record) for record in value]


def latest_scope_operation(tree, root_id):
    return next((
        receipt.operation for receipt in reversed(tree.history)
        if any((receipt.operation.intake_transition or {}).get(flag) is True
               for flag in ("primary_turn", "primary_scope_update"))
        and receipt.operation.intake_transition.get("root_id") == root_id
    ), None)


def inherited_constraints(tree, root_id, *, new_goal=False):
    operation = latest_scope_operation(tree, root_id)
    records = validated_records(
        (operation.intake_transition or {}).get("constraint_records") if operation else None
    )
    if records is None:
        return None
    scopes = {"session"} if new_goal else {"session", "objective"}
    return [record for record in records if record["scope"] in scopes]


def primary_planning_call(state, name, arguments):
    if (name != "UpdateObjectiveTree" or not isinstance(arguments, dict)
            or primary_scope_for_state(state or {}) is None
            or (state or {}).get("_objective_delegation") is not None):
        return False
    return True


def primary_scope_call(state, name, arguments):
    if not primary_planning_call(state, name, arguments):
        return False
    actions = arguments.get("actions")
    return (
        isinstance(actions, list) and len(actions) == 1
        and isinstance(actions[0], dict)
        and actions[0].get("kind") == "set_user_constraints"
    )


def instruction_source_ids(tree, instructions):
    sources = {
        record["id"]: record["source_id"]
        for receipt in tree.history
        for record in validated_records(
            (receipt.operation.intake_transition or {}).get("constraint_records"),
        ) or []
    }
    result = {}
    for entry in instructions:
        source = entry.get("source_id") or sources.get(entry["id"], entry["id"])
        seen = set()
        while source in sources and sources[source] != source:
            if source in seen:
                raise ObjectiveRuntimeError("invalid_output", "restriction source contains a cycle")
            seen.add(source)
            source = sources[source]
        result[entry["id"]] = source
    return result


def work_constraint_records(tree):
    """Retain work-owned limits when focus leaves, but never resurrect a retirement."""
    records = {}
    for receipt in tree.history:
        metadata = receipt.operation.intake_transition or {}
        changes = metadata.get("work_constraint_updates")
        if changes is not None:
            for identity in changes["removed"]:
                records.pop(identity, None)
            for record in validated_records(changes["records"]) or []:
                records[record["id"]] = record
            continue
        for action in (metadata.get("primary_update") or {}).get("actions") or []:
            if action.get("kind") == "set_user_constraints":
                for identity in action.get("retired_constraint_ids") or []:
                    records.pop(identity, None)
        for record in validated_records(metadata.get("constraint_records")) or []:
            if record["scope"] == "turn":
                if record.get("work_node_id"):
                    records[record["id"]] = record
            else:
                records.pop(record["id"], None)
    return records


def constraint_record_id(source_id, quote, owned_work, *, work_node_id=None, retiring=()):
    identity = source_id + "\n" + quote
    record_id = "constraint:" + sha256(identity.encode()).hexdigest()
    if work_node_id is not None:
        # Keep a task's qualified identity after another task retires the
        # original unqualified record for the same source and quote.
        record_id = next((
            record["id"] for record in owned_work.values()
            if record["source_id"] == source_id and record["quote"] == quote
            and record["work_node_id"] == work_node_id
        ), record_id)
        if (record_id in owned_work and record_id not in retiring
                and owned_work[record_id]["work_node_id"] != work_node_id):
            record_id = "constraint:" + sha256(
                (identity + "\nwork:" + work_node_id).encode(),
            ).hexdigest()
    return record_id


def constraints_for_work(tree, records, node_id):
    if records is None:
        return None
    ancestry = set()
    node = tree.nodes.get(node_id)
    while node is not None:
        ancestry.add(node.id)
        node = tree.nodes.get(node.parent_id)
    by_id = {
        identity: record for identity, record in work_constraint_records(tree).items()
        if record["work_node_id"] in ancestry
    }
    by_id.update({record["id"]: record for record in records})
    return [
        record for record in by_id.values()
        if record["scope"] != "turn"
        or record.get("work_node_id", tree.active_node_id) in ancestry
    ]


def successor_local_records(records, successor_ids):
    return [
        record for record in records or ()
        if record["id"] in successor_ids and (
            record["scope"] == "objective"
            or (record["scope"] == "turn" and record.get("work_node_id") is None)
        )
    ]


def selected_successor_constraints(tree, choice, step_id, state=None):
    """Restore the local limits of an authenticated executable successor offer."""
    from tars.agentic.primary.primary_turn_scope import primary_scope_receipt

    if choice is None or choice[2:] != ("execute", "new_goal"):
        return None
    offer_uid = choice[0]
    receipt = primary_scope_receipt(tree, offer_uid)
    intake = (receipt.operation.intake_transition or {}) if receipt else {}
    latest = next((
        entry.operation.intake_transition for entry in reversed(tree.history)
        if entry.operation.source.turn_id == offer_uid
        and (entry.operation.intake_transition or {}).get("primary_scope_update") is True
    ), intake)
    # choice authenticates the exact completed offer, including its selected scope.
    offer = next((
        (entry.get("extras") or {}).get("next_action") for entry in (state or {}).get("history") or []
        if isinstance(entry, dict) and entry.get("role") == "assistant" and entry.get("turn_uid") == offer_uid
    ), None)
    verification = isinstance(offer, dict) and offer.get("basis") == "additional_confidence"
    if not receipt or tree.focused_root_id is None or latest.get("root_id") != tree.focused_root_id:
        if verification and tree.focused_root_id is not None:
            raise ObjectiveRuntimeError("invalid_operation", "the verification offer's objective has changed")
        return None
    retained = intake.get("retained_settled_root") and latest.get("root_id") == intake.get("root_id")
    if not verification and not retained:
        return None
    local = successor_local_records(
        validated_records(latest.get("constraint_records")),
        set(latest.get("successor_constraint_ids") or ()) if retained else set(),
    )
    if not local and not verification:
        return None
    inherited = inherited_constraints(tree, tree.focused_root_id, new_goal=not verification)
    if verification and inherited is None:
        inherited = []
        for text in tree.nodes[tree.focused_root_id].constraints:
            source = "instruction:" + sha256(text.encode()).hexdigest()
            inherited.append({"id": source, "source_id": source, "quote": text, "scope": "objective"})
    records = {record["id"]: record for record in inherited or ()}
    owned_work = work_constraint_records(tree)
    for record in local:
        if record["scope"] == "turn":
            record = {
                **record, "work_node_id": step_id,
                "id": constraint_record_id(
                    record["source_id"], record["quote"], owned_work, work_node_id=step_id,
                ),
            }
        records.setdefault(record["id"], record)
    return list(records.values())


def _retired_constraint_revisions(tree, existing, records, retiring, root_id):
    """Remove inherited copies without dropping same-text limits from other live scopes."""
    retired = [record for record in existing if record["id"] in retiring]
    if not retired:
        return []
    retained = {
        identity: record for identity, record in work_constraint_records(tree).items()
        if identity not in retiring
    }
    retained.update({record["id"]: record for record in records})

    def applies(record, ancestry):
        return record["scope"] != "turn" or (
            record.get("work_node_id") or root_id
        ) in ancestry

    revisions = []
    for node in sorted(tree.nodes.values(), key=lambda item: item.id):
        if node.status in {"completed", "cancelled", "superseded"}:
            continue
        ancestry, current = set(), node
        while current is not None:
            ancestry.add(current.id)
            current = tree.nodes.get(current.parent_id)
        if root_id not in ancestry:
            continue
        removed = {record["quote"] for record in retired if applies(record, ancestry)}
        protected = {
            record["quote"] for record in retained.values() if applies(record, ancestry)
        }
        constraints = [
            text for text in node.constraints if text not in removed or text in protected
        ]
        if constraints != node.constraints:
            revisions.append(ReviseNode(revision=Revision(
                node_id=node.id, outcome=node.outcome, criteria=node.criteria,
                constraints=constraints,
            )))
    return revisions


def prepare_constraint_selection(update, tree, source, state):
    from tars.agentic.primary.primary_request_provenance import instruction_source_kind
    from tars.turn_steering import current_quote_matches, current_user_records

    action = update.actions[0]
    if len(update.actions) != 1:
        raise ObjectiveRuntimeError("invalid_operation", "expected one restriction declaration")
    latest = next(reversed(tree.interpretations.values()), None)
    root = tree.nodes.get(tree.focused_root_id)
    active = tree.nodes.get(tree.active_node_id)
    scope = primary_scope_for_state(state)
    if (latest is None or latest.source.turn_id != source.turn_id
            or latest.status != "applied" or root is None or scope is None):
        raise ObjectiveRuntimeError("invalid_operation", "restriction selection needs current scope")
    settled_root = root.status in {"completed", "cancelled", "superseded"}
    pending_successor = settled_root and scope.get("retained_settled_root")
    previous = latest_scope_operation(tree, root.id)
    from tars.agentic.primary.primary_request_provenance import primary_instruction_history

    prior = primary_instruction_history(tree, previous, state) if previous is not None else []
    sources = {entry["id"]: primary_instruction_text(tree, entry, state) for entry in prior}
    origins = {entry["id"]: entry.get("source_turn_uid") for entry in prior}
    canonical = instruction_source_ids(tree, prior)
    for index, entry in enumerate(prior):
        reference = f"prior:{index}"
        sources[reference] = sources[entry["id"]]
        origins[reference] = origins[entry["id"]]
        canonical[reference] = canonical[entry["id"]]
    sources.update({
        f"user-request:{item.source.turn_id}": item.user_text
        for item in tree.interpretations.values()
    })
    origins.update({
        f"user-request:{item.source.turn_id}": item.source.turn_id
        for item in tree.interpretations.values()
    })
    sources["current"] = latest.user_text
    origins["current"] = latest.source.turn_id
    canonical["current"] = f"user-request:{latest.source.turn_id}"
    owned_work = work_constraint_records(tree)
    existing_records = {
        record["id"]: record for record in scope.get("constraint_records") or []
    }
    successor_ids = set()
    current_direct_sources = set()
    if pending_successor:
        successor_ids.update(scope.get("successor_constraint_ids") or ())
        successor_ids.difference_update(action.retired_constraint_ids)
        current_direct_sources.update(
            entry["turn_uid"] for entry in current_user_records(state, source.turn_id)
            if not (entry.get("extras") or {}).get("selected_next_action_source")
        )
    declared_ids = set(owned_work) | set(existing_records)
    retired_ids = {
        identity
        for receipt in tree.history
        for change in (receipt.operation.intake_transition or {}).get(
            "primary_update", {},
        ).get("actions", [])
        if change.get("kind") == "set_user_constraints"
        for identity in change.get("retired_constraint_ids") or []
    }
    scope_strength = {"turn": 0, "objective": 1, "session": 2}
    records = []
    for restriction in action.constraints:
        from tars.source_quotes import source_quote

        text = sources.get(restriction.source_id)
        quoted = source_quote(text, restriction.source_quote)
        if quoted is None:
            raise ObjectiveRuntimeError("invalid_operation", "restriction quote/source mismatched")
        # Store the original span, never a normalized or model-paraphrased restriction.
        restriction = restriction.model_copy(update={"source_quote": quoted})
        source_id = canonical.get(restriction.source_id, restriction.source_id)
        work_node_id = (
            (active or root).id if restriction.scope == "turn" and not settled_root else None
        )
        record_id = constraint_record_id(
            source_id, restriction.source_quote, owned_work,
            work_node_id=work_node_id, retiring=action.retired_constraint_ids,
        )
        source_turn_uid = origins.get(restriction.source_id)
        source_kind = instruction_source_kind(tree, state, source_turn_uid)
        scope_quote = restriction.scope_source_quote
        widening_authorized = (
            current_quote_matches(state, scope_quote, latest.source.turn_id, direct=True)
        )
        # Recording an earlier direct instruction is not itself a scope change.
        source_supports_quote = (
            source_kind == "user_request" and bool(scope_quote and scope_quote.strip())
            and source_quote(text, scope_quote) is not None
        )
        if scope_quote is not None and not (widening_authorized or source_supports_quote):
            raise ObjectiveRuntimeError(
                "invalid_operation",
                "scope quote must match its direct user source or a current direct user message",
            )
        if (record_id in retired_ids and record_id not in declared_ids
                and not widening_authorized):
            raise ObjectiveRuntimeError(
                "invalid_operation",
                "this source restriction was retired; keep it retired unless a current "
                "direct user quote explicitly reinstates it",
            )
        # Keeping or narrowing an existing quoted condition does not extend its authority.
        within_existing_scope = any(
            record["source_id"] == source_id
            and scope_strength[restriction.scope] <= scope_strength[record["scope"]]
            and restriction.source_quote in record["quote"]
            for record in existing_records.values()
        )
        if (source_kind != "user_request" and restriction.scope != "turn"
                and not widening_authorized and not within_existing_scope):
            raise ObjectiveRuntimeError(
                "invalid_operation",
                "selected or unverified historical instructions do not establish lasting "
                "restrictions; use turn scope or a direct user quote for wider scope",
            )
        if pending_successor and restriction.scope in {"objective", "turn"} and (
            source_turn_uid in current_direct_sources or widening_authorized
        ):
            successor_ids.add(record_id)
        records.append({
            "id": record_id,
            "source_id": source_id, "quote": restriction.source_quote,
            "scope": restriction.scope,
            "source_turn_uid": source_turn_uid,
            "work_node_id": work_node_id,
            "source_kind": source_kind,
        })
    existing = scope.get("constraint_records")
    if existing is None:
        existing = [{
            "id": "instruction:" + sha256(text.encode()).hexdigest(),
            "source_id": "instruction:" + sha256(text.encode()).hexdigest(),
            "quote": text, "scope": "objective",
        } for text in root.constraints]
    selected = {record["id"]: record for record in records}
    retiring = set(action.retired_constraint_ids)
    if (len(retiring) != len(action.retired_constraint_ids)
            or not retiring.issubset(record["id"] for record in existing)
            or retiring and not (
                action.retirement_reason and action.retirement_reason.strip()
                or current_quote_matches(state, action.retirement_quote, latest.source.turn_id)
            )):
        known_ids = {record["id"] for record in existing}
        raise ObjectiveContractError(
            "invalid_operation", "retirement needs known restriction IDs and a correction reason",
            issue="invalid_constraint_retirement", known_restriction_ids=sorted(known_ids),
            received_restriction_ids=action.retired_constraint_ids,
            unknown_restriction_ids=sorted(retiring - known_ids),
            duplicate_restriction_ids=sorted({
                cid for cid in retiring if action.retired_constraint_ids.count(cid) > 1
            }),
            required_fields=["retired_constraint_ids", "retirement_reason or retirement_quote"],
        )
    if action.retirement_quote is not None and not current_quote_matches(
        state, action.retirement_quote, latest.source.turn_id,
    ):
        raise ObjectiveRuntimeError("invalid_operation", "retirement quote/source mismatched")
    prior_records = {
        record["id"]: record
        for receipt in tree.history
        for record in validated_records(
            (receipt.operation.intake_transition or {}).get("constraint_records"),
        ) or []
    }
    for restriction, record in zip(action.constraints, records):
        prior_record = prior_records.get(record["id"])
        if (prior_record is not None
                and scope_strength[record["scope"]] > scope_strength[prior_record["scope"]]
                and not current_quote_matches(
                    state, restriction.scope_source_quote, latest.source.turn_id, direct=True,
                )):
            raise ObjectiveRuntimeError(
                "invalid_operation", "widening a restriction needs a current direct user quote",
            )
    for record in existing:
        if record["id"] in retiring:
            continue
        if any(
            replacement["id"] == record["id"]
            and scope_strength[replacement["scope"]] < scope_strength[record["scope"]]
            for replacement in records
        ):
            raise ObjectiveRuntimeError(
                "invalid_operation", "shortening a restriction needs explicit retirement",
            )
    # Identical wording from another source does not replace an existing restriction.
    for record in existing:
        if record["id"] not in selected and record["id"] not in retiring:
            selected[record["id"]] = record
    records = list(selected.values())
    global_text = list(dict.fromkeys(
        record["quote"] for record in records if record["scope"] in {"session", "objective"}
    ))
    current_text = list(dict.fromkeys(record["quote"] for record in records))
    key = sha256(f"{tree.session_id}:{source.turn_id}:{source.call_id}".encode()).hexdigest()
    if settled_root:
        mutations = [RecordConstraints(root_id=root.id)]
    else:
        mutations = [
            *_retired_constraint_revisions(tree, existing, records, retiring, root.id),
            ReviseNode(revision=Revision(
                node_id=root.id, outcome=root.outcome, criteria=root.criteria,
                constraints=global_text,
            )),
            *([ReviseNode(revision=Revision(
                node_id=active.id, outcome=active.outcome, criteria=active.criteria,
                constraints=current_text,
            ))] if active is not None and active.id != root.id else []),
        ]
    operation = Operation(
        session_id=tree.session_id, id=f"primary-constraints:{key}",
        expected_revision=update.expected_revision, source=source,
        action=ChangeSet(actions=mutations),
        intake_transition={
            "primary_scope_update": True, "primary_update": update.model_dump(),
            "root_id": root.id, "response_constraints": current_text,
            "constraint_records": records, "constraints_selected": True,
            "successor_constraint_ids": [
                record["id"] for record in successor_local_records(records, successor_ids)
            ],
            "prior_scope_id": previous.id if previous is not None else None,
            "prior_instructions": [{
                "id": record["id"], "text": record["quote"],
                "source_id": record["source_id"],
                "source_turn_uid": record.get("source_turn_uid"), "scope": record["scope"],
            } for record in records],
        },
    )
    return operation, ValidationContext(
        source_turn_id=source.turn_id, source_call_id=source.call_id,
        authorized_user_turn_ids=frozenset({source.turn_id}),
    )
