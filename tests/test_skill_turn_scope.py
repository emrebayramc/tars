from pathlib import Path

from tars.skills.loader import Skill
from tars.skills.runtime_state import (
    read_skill,
    restore_active_skill_replay,
    sticky_active_skills,
    store_skills_content_map,
    update_skills_state,
)


def test_skill_body_is_selected_per_turn_without_losing_catalog(tmp_path):
    skill = Skill(
        name="review", trigger="review", path=Path(tmp_path / "SKILL.md"),
        content="Review code only.", description="Review code changes.",
    )
    state = {"_current_turn_id": 1}
    store_skills_content_map(state, [skill])
    update_skills_state(state, all_skills=[skill], active_skills=[])
    assert "Review code only." in read_skill(state, "review")
    assert sticky_active_skills(state, [skill]) == [skill]
    assert "Review code only." in read_skill(state, "review")

    state["_current_turn_id"] = 2
    assert sticky_active_skills(state, [skill]) == []
    assert state["_active_skill_bodies"] == {}
    update_skills_state(state, all_skills=[skill], active_skills=[])
    assert not state["_skills_runtime"]["active"]
    assert len(state["_skills_runtime"]["available"]) == 1
    assert "Review code only." in read_skill(state, "review")
    assert sticky_active_skills(state, [skill]) == [skill]


def test_repeated_skill_reads_do_not_duplicate_replay_body(tmp_path):
    skill = Skill(
        name="review", trigger="", path=tmp_path / "SKILL.md",
        content="x" * 7_800, description="Review changes.",
    )
    state = {"_current_turn_id": 1}
    store_skills_content_map(state, [skill])
    update_skills_state(state, all_skills=[skill], active_skills=[])
    body = read_skill(state, "review")
    assert read_skill(state, "review") == body
    state["_turn_function_chain"] = [{
        "name": "ReadSkill", "call_id": call_id, "turn_id": 1, "output": body,
    } for call_id in ("first", "second")]
    replay = [{
        "type": "function_call_output", "call_id": call_id, "output": body,
    } for call_id in ("first", "second")]
    restored = restore_active_skill_replay(state, replay)
    assert restored[1]["output"] == body
    assert restored[0]["output"] == "Skill review reloaded by ReadSkill call second."
