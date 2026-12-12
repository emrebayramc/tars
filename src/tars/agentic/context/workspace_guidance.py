"""Binding workspace policy is instruction context, not disposable tool evidence."""
from tars.agentic.context.prompt_input_helpers import load_project_rules
from tars.project.user_rules import format_user_rules_block


def binding_workspace_guidance(state, *, cwd=None):
    chunks = []
    unavailable = state.get("_workspace_guidance_unavailable") or {}
    user_rules = state.get("_user_rules") or ""
    if user_rules:
        chunks.append(format_user_rules_block(user_rules))
    root = state.get("_root_agent_docs") or ""
    if root and "AGENTS.md" not in unavailable:
        chunks.append("\n<workspace_agent_instructions>\n" + root + "\n</workspace_agent_instructions>\n")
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
