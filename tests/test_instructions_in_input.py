"""Instructions travel as a leading developer message where the provider would not cache them."""

import pytest

from tars.agentic.context.chain_instructions import (
    instructions_in_input,
    place_instructions,
    record_instruction_payload,
    stream_request_kwargs,
)

SEGMENTS = [("core", "Be careful. "), ("project_map", "map v1. "), ("skills_index", "skills. ")]
TEXT = "".join(text for _, text in SEGMENTS)


def _chained_state(response_id="resp_1", segments=SEGMENTS, in_input=True):
    state: dict = {}
    record_instruction_payload(
        state, response_id=response_id, instructions="".join(t for _, t in segments),
        segments=segments, instructions_in_input=in_input,
    )
    return state


@pytest.mark.parametrize(("model", "flag", "expected"), [
    ("azure/gpt-6.2-sol", "", True),
    ("openai/gpt-6.2-sol", "", False),
    ("openai/gpt-6.2-sol", "1", True),
    ("azure/gpt-6.2-sol", "0", False),
    ("anthropic/claude-opus", "1", False),
    ("local/qwen", "1", False),
])
def test_only_providers_that_skip_caching_the_field_move_instructions(monkeypatch, model, flag, expected):
    monkeypatch.setenv("TARS_INSTRUCTIONS_IN_INPUT", flag)
    assert instructions_in_input(model) is expected


def test_a_fresh_request_leads_with_the_instructions():
    items = [{"role": "user", "content": "hi"}]
    sent, in_input = place_instructions(
        {}, instructions=TEXT, segments=SEGMENTS, input_items=items, previous_response_id=None,
    )
    assert in_input is True
    assert sent == [{"role": "developer", "content": TEXT}, *items]


def test_a_chained_request_with_the_same_instructions_adds_nothing():
    items = [{"type": "function_call_output", "call_id": "c1", "output": "ok"}]
    sent, in_input = place_instructions(
        _chained_state(), instructions=TEXT, segments=SEGMENTS, input_items=items,
        previous_response_id="resp_1",
    )
    assert (sent, in_input) == (items, True)


def test_a_chained_request_sends_only_the_changed_section_after_the_new_input():
    changed = [("core", "Be careful. "), ("project_map", "map v2. "), ("skills_index", "skills. ")]
    items = [{"type": "function_call_output", "call_id": "c1", "output": "ok"}]
    sent, in_input = place_instructions(
        _chained_state(), instructions="".join(t for _, t in changed), segments=changed,
        input_items=items, previous_response_id="resp_1",
    )
    assert in_input is True and sent[0] == items[0]
    update = sent[-1]["content"]
    assert update.startswith("Instructions update") and "<project_map>\nmap v2. \n</project_map>" in update
    assert "core" not in update and "skills_index" not in update


def test_a_removed_section_is_withdrawn():
    fewer = SEGMENTS[:2]
    sent, _ = place_instructions(
        _chained_state(), instructions="".join(t for _, t in fewer), segments=fewer,
        input_items=[], previous_response_id="resp_1",
    )
    assert "The <skills_index> section of the earlier instructions no longer applies." in sent[-1]["content"]


def test_unsegmented_changes_replace_the_whole_instructions():
    sent, _ = place_instructions(
        _chained_state(), instructions="Something else.", segments=None,
        input_items=[], previous_response_id="resp_1",
    )
    assert "replace all earlier instructions" in sent[-1]["content"]
    assert "<instructions>\nSomething else.\n</instructions>" in sent[-1]["content"]


@pytest.mark.parametrize(("state_kwargs", "previous"), [
    ({"in_input": False}, "resp_1"),
    ({}, "resp_other"),
])
def test_a_chain_that_does_not_hold_the_instructions_keeps_the_field(state_kwargs, previous):
    items = [{"role": "user", "content": "next"}]
    sent, in_input = place_instructions(
        _chained_state(**state_kwargs), instructions=TEXT, segments=SEGMENTS,
        input_items=items, previous_response_id=previous,
    )
    assert (sent, in_input) == (items, False)


def test_the_streamed_request_carries_the_instructions_in_one_place_only():
    base = {"model": "azure/m", "instructions": "old copy", "tools": [], "input": ["stale"]}
    moved = stream_request_kwargs(base, input_items=["new"], instructions="ins", instructions_in_input=True)
    assert "instructions" not in moved and moved["input"] == ["new"] and moved["stream"] is True
    kept = stream_request_kwargs(base, input_items=["new"], instructions="ins", instructions_in_input=False)
    assert kept["instructions"] == "ins"
    assert base["instructions"] == "old copy"
