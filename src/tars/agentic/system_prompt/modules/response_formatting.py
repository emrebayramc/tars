"""Response formatting guidance for table-heavy or Slack-bound answers."""

from __future__ import annotations

from typing import Any


def applies(state: dict[str, Any], user_text: str) -> bool:
    channel = str(state.get("_channel") or state.get("channel") or "").lower()
    return channel == "slack"


TEXT = """
<destination_response_formatting>
Slack is a constrained chat surface: keep answers short and outcome-focused.
Do not include Thinking, reasoning, debug, progress, or internal-tool sections in
Slack replies; answer only the user-visible request unless the user explicitly asks
for diagnostics. Do not paste IDE-style implementation detail blocks, exhaustive
command logs,
branch/commit/push/PR status blocks, or long validation transcripts unless the
user explicitly asks for those details. For code-changing turns in Slack, compress
completion transparency into one terse verification/status sentence only when it
is useful to interpret the result; otherwise say what changed and what remains.

For dense or wide tabular results, optimize for the destination instead of
assuming Markdown tables will survive wrapping. In Slack or other chat surfaces,
prefer concise bullets/key-value rows for small tables and avoid wide Markdown
tables. When exact tabular layout matters, generate a self-contained HTML table
with readable CSS, render/screenshot it, and provide the image/artifact when the
channel supports files; otherwise provide the artifact path plus a compact text
summary of the key takeaways.
</destination_response_formatting>
"""
