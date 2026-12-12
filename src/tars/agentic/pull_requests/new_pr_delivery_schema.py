"""On-demand schema for receipt-driven new-PR delivery."""

NEW_PR_DELIVERY_TOOL = {
    "type": "function",
    "function": {
        "name": "NewPrDelivery",
        "description": (
            "Validate, commit, push, create and verify a new PR in one bounded receipt; "
            "complete only the explicitly linked delivery task. Generates the usage footer "
            "internally. Never retries partial delivery."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "repository_path": {
                    "type": "string",
                    "description": "Checkout-owner path; defaults to current workspace.",
                },
                "delivery_node_id": {
                    "type": "string",
                    "description": (
                        "Active dedicated delivery node for storage-enabled sessions; "
                        "requires supported new_pr_delivery criterion."
                    ),
                },
                "expected_revision": {"type": "integer", "minimum": 0},
                "delivery_task_id": {
                    "type": "string",
                    "description": (
                        "Existing in-progress task exclusively representing this delivery, "
                        "not the broader objective."
                    ),
                },
                "validation_command": {
                    "type": "string",
                    "description": "Focused validation to run before commit.",
                },
                "commit_message": {"type": "string"},
                "head_ref": {"type": "string", "description": "Current feature branch to push."},
                "base_ref": {"type": "string", "description": "Explicit PR base branch."},
                "title": {"type": "string"},
                "body": {
                    "type": "string",
                    "description": "Markdown with real newlines, without usage footer.",
                },
                "intended_paths": {"type": "array", "items": {"type": "string"}, "minItems": 1},
            },
            "required": [
                "validation_command",
                "commit_message",
                "head_ref",
                "base_ref",
                "title",
                "body",
                "intended_paths",
            ],
        },
    },
}
