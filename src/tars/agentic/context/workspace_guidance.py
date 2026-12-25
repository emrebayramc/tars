"""Binding workspace policy is instruction context, not disposable tool evidence."""
from tars.agentic.context.prompt_input_helpers import load_project_rules
from tars.project.user_rules import format_user_rules_block

# Read last, a repository's "never run tests locally" otherwise outranks the
# focused-test rule in the core prompt; state how the two combine, beside it.
_WORKSPACE_TEST_NOTE = (
    "(Apply these together with your core rules. A rule here against running tests "
    "locally, or leaving tests to CI, means no full-suite or CI-style runs; still run "
    "focused tests of your own change unless it explicitly forbids those too.)\n"
)


def binding_workspace_guidance(state, *, cwd=None):
    chunks = []
    unavailable = state.get("_workspace_guidance_unavailable") or {}
    user_rules = state.get("_user_rules") or ""
    if user_rules:
        chunks.append(format_user_rules_block(user_rules))
    root = state.get("_root_agent_docs") or ""
    if root and "AGENTS.md" not in unavailable:
        chunks.append(
            "\n<workspace_agent_instructions>\n" + _WORKSPACE_TEST_NOTE + root
            + "\n</workspace_agent_instructions>\n"
        )
    working_dir = cwd if cwd is not None else state.get("working_dir") or ""
    if working_dir:
        rules = load_project_rules(working_dir, state)
        if rules:
            chunks.append("\n<project_rules>\n" + rules + "\n</project_rules>\n")
    if unavailable:
        chunks.append(
            "\n<workspace_guidance_unavailable>\n"
            "Complete current policy text is unavailable for the paths below. "
            "Do not treat a retained prefix or previous version as the current policy. "
            "Retrieve the complete source before relying on it; do not repeat an "
            "already acknowledged policy write:\n"
            + "\n".join(unavailable.values())
            + "\n</workspace_guidance_unavailable>\n"
        )
    return chunks
