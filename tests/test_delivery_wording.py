from tars.agentic.system_prompt import CORE_TEXT


def test_commit_push_and_pr_only_when_asked():
    # A finished change in a folder without Git must not be reported as blocked.
    assert "Commit, push or open a PR only when the user asked for it" in CORE_TEXT
    assert "uncommitted local changes complete the request" in CORE_TEXT
    assert "without Git or a remote is not a blocker" in CORE_TEXT


def test_finished_change_is_answered_without_a_completion_call():
    assert "records the completion from those calls" in CORE_TEXT
    assert "no separate completion call is needed" in CORE_TEXT
    assert "are a suggested new goal, not unfinished work to wait on" in CORE_TEXT
