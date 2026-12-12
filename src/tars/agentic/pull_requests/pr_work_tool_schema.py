"""Tool schema for selecting turn-bound pull-request work."""

SELECT_PR_WORK_TOOL = {
    "type": "function",
    "function": {
        "name": "SelectPrWork",
        "description": (
            "Select the PR and action requested by the current user, resolving references "
            "and approvals from the conversation. Unrelated PRs are not authorized. "
            "Use snapshot to pin the head for an authorized validation or other execution "
            "follow-up, including one selected from a review answer. Snapshot does not "
            "enter read-only review or grant permission to run checks or change the PR. "
            "Select before PR evidence tools or PR-fix delivery. When review and fixes "
            "are both authorized, select fix first, then enter review. For multiple "
            "PRs, declare remaining_prs on the first selection for that user message. "
            "Deliver the selected fix before selecting a declared remaining PR."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "pr": {
                    "type": "string",
                    "description": "PR number in this repository or full GitHub PR URL.",
                },
                "kind": {"type": "string", "enum": ["snapshot", "review", "fix"]},
                "user_request_quote": {
                    "type": "string",
                    "description": (
                        "Exact excerpt of the latest user's request or approval. "
                        "It need not repeat the PR number when context identifies it."
                    ),
                },
                "read_only_prs": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Additional PRs the same request authorizes reading, such as source "
                        "PRs in a consolidation. Not independent review or mutation targets."
                    ),
                },
                "remaining_prs": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Other independent PR targets explicitly requested in the same user "
                        "message. Declare them on its first selection; this list cannot grow "
                        "under that message. Not a grant to read or change them yet."
                    ),
                },
            },
            "required": ["pr", "kind", "user_request_quote"],
        },
    },
}
