from tars.agentic.system_prompt import CORE_TEXT


def test_commit_push_and_pr_only_when_asked():
    # A finished change in a folder without Git must not be reported as blocked.
    assert "Commit, push or open a PR only when the user asked for it" in CORE_TEXT
    assert "uncommitted local changes complete the request" in CORE_TEXT
    assert "without Git or a remote is not a blocker" in CORE_TEXT


def test_finished_change_completes_root_before_answering():
    assert "complete the root objective with those calls as evidence" in CORE_TEXT
    assert "are a suggested new goal, not unfinished work to wait on" in CORE_TEXT
