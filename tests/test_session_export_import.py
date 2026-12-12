from __future__ import annotations

from tars.server.session_exports import session_export_payload, turn_export_payload


def test_session_export_requires_explicit_prompt_opt_in() -> None:
    payload = {"response_id": "response-1", "instructions": "private workspace guidance"}
    metadata = {"candidate_response_id": "response-1", "instruction_payload": payload}
    state = {"turns": [{"turn_id": 1, "turn_uid": "turn-1"}], "_response_chaining": metadata}

    default = session_export_payload(session_id="session-1", state=state)
    authorized = session_export_payload(
        session_id="session-1", state=state, include_prompts=True,
    )

    assert default["response_chaining"] == {"candidate_response_id": "response-1"}
    assert authorized["response_chaining"]["instruction_payload"] == payload

    class UnselectedEvidence:
        def __deepcopy__(self, _memo):
            raise AssertionError("unselected evidence must not be copied")

    narrow_state = {
        "turns": [{"turn_id": 1, "turn_uid": "old"}, {"turn_id": 2, "turn_uid": "new"}],
        "history": [
            {"role": "user", "content": "old", "turn_id": 1, "turn_uid": "old"},
            {"role": "user", "content": "new", "turn_id": 2, "turn_uid": "new"},
        ],
        "_tool_evidence_by_turn": {"1": [UnselectedEvidence()], "2": [{"call_id": "new"}]},
        "_external_invocation_evidence_by_source_call": {
            "old": UnselectedEvidence(), "new": {"output": "visible"},
        },
        "_shell_execution_by_source_call": {
            "old": UnselectedEvidence(),
            "new": {"state": "exited", "code": 0, "output_truncated": False},
        },
        "_turn_evidence_rounds_by_turn": {"1": [UnselectedEvidence()], "2": [{"iteration": 1}]},
        "_prompt_snapshots": [
            {"turn_id": 1, "messages": UnselectedEvidence()}, {"turn_id": 2},
        ],
    }
    tail = session_export_payload(session_id="session-1", state=narrow_state, tail_turns=1)
    assert [turn["turn_uid"] for turn in tail["turns"]] == ["new"]
    assert [item["content"] for item in tail["history"]] == ["new"]
    assert tail["tool_evidence_by_turn"] == {"2": [{"call_id": "new"}]}
    assert tail["external_invocation_evidence_by_source_call"] == {"new": {"output": "visible"}}
    assert tail["shell_execution_by_source_call"] == {
        "new": {"state": "exited", "code": 0, "output_truncated": False},
    }

    turn = turn_export_payload(
        session_id="session-1", state=narrow_state, turn_uid="new", include_prompts=True,
    )
    assert turn is not None
    assert [item["content"] for item in turn["history"]] == ["new"]
    assert turn["turn_evidence_rounds_by_turn"] == {"2": [{"iteration": 1}]}
    assert turn["shell_execution_by_source_call"] == tail["shell_execution_by_source_call"]
    assert turn["prompt_snapshots"] == [{"turn_id": 2}]
