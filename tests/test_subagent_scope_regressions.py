from __future__ import annotations

import json

from tars.agentic.subagents import registry
from tars.agentic.subagents.background_delivery import (
    cancel_running_background,
    prepare_background_delivery,
)
from tars.agentic.subagents.replay_context import (
    MAX_CONTEXT_CHARS,
    model_context,
    retrieve_evidence,
)


def test_fork_continuation_cannot_cancel_source_session_task():
    registry.reset_for_tests()
    task = registry.BackgroundTask(
        task_id="source-task", subagent_type="general", prompt="work", output_file=None,
        started_at=0, owner_session_id="source-session",
    )
    registry._TASKS[task.task_id] = task
    fork = {
        "session_id": "fork-session",
        "_background_task_ids": [task.task_id],
        "_background_delivery_scope": [1, "old"],
        "_current_turn_id": 2,
        "_turn_token": "new",
        "_current_user_text": "continue",
        "_semantic_transition": {
            "turn_id": 2, "user_text": "continue",
            "conversation_transition": {
                "intent": "continuation", "objective_update": "preserve_main",
            },
        },
    }
    try:
        prepare_background_delivery(fork, replay=False)
        assert cancel_running_background(fork) == []
        assert task.status == "running"
        assert not task.cancellation_event.is_set()
    finally:
        registry.reset_for_tests()




def test_oversized_current_batch_is_bounded_and_exact_results_remain_retrievable():
    transcript = [{"role": "user", "content": "read sources"}]
    for index in range(8):
        transcript.extend([
            {"type": "function_call", "call_id": f"call-{index}", "name": "Read",
             "arguments": json.dumps({"path": f"file-{index}"})},
            {"type": "function_call_output", "call_id": f"call-{index}",
             "output": f"marker-{index}" + "x" * 159_990},
        ])

    context = model_context(transcript, {"_last_batch_start_exchange": 1}, "", 1, None)

    assert len(json.dumps(context, ensure_ascii=False)) <= MAX_CONTEXT_CHARS
    assert "Current batch exchanges: 1-8" in context[1]["content"]
    assert len([item for item in context if item.get("type") == "function_call_output"]) == 8
    for index in range(8):
        page = json.loads(retrieve_evidence(transcript, {"exchange": index + 1, "length": 20}))
        assert page["output"].startswith(f"marker-{index}")
        assert page["total_chars"] == 159_998
