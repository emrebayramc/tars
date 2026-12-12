"""Disjoint wait, inspect and explicitly authorized continuation operations."""

CONTINUATION_SCHEMA = {
    "type": "object",
    "properties": {
        "checkpoint_iterations": {"type": "integer", "minimum": 0},
        "progress": {
            "type": "string",
            "description": "Observed change or lack of change, grounded in task receipts and artifacts. "
            "Say when no implementation occurred; do not invent progress to resume.",
        },
        "remaining_work": {
            "type": "string",
            "description": "Specific next approach for unfinished work. If the last attempt only "
            "repeated evidence, identify the changed approach instead of restarting discovery.",
        },
    },
    "required": ["checkpoint_iterations", "progress", "remaining_work"],
    "additionalProperties": False,
}

def _action(kind, properties):
    fields = {"kind": {"type": "string", "enum": [kind]}, **properties}
    return {
        "type": "object", "properties": fields,
        "required": list(fields), "additionalProperties": False,
    }


AWAIT_TASK_TOOL = {
    "type": "function",
    "function": {
        "name": "AwaitShell",
        "description": (
            "Read a Task's full current receipt with status, wait for new activity or completion, "
            "inspect evidence, or explicitly resume a paused checkpoint. Choose one action; "
            "a running receipt is not a final result. "
            "Inspection never resumes work. Cancel abandons further execution while retaining "
            "evidence; it does not undo in-flight work. After integrating a stopped task, "
            "release_workspace confirms no artifact or runtime still needs that checkout. "
            "It waits for the stopped task's worker to exit, then removes only the clean "
            "checkout while retaining its branch. Completion alone never releases it. "
            "Dirty, untracked and ignored contents are protected. Do not retry a retained "
            "workspace until its reported blocker changes. Receipts list available actions."
        ),
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "action": {"anyOf": [
                    _action("status", {}),
                    _action("wait", {}),
                    _action("inspect", {
                        "exchange": {"type": "integer", "minimum": 1},
                        "field": {"type": "string", "enum": ["output", "arguments"]},
                        "start": {"type": "integer", "minimum": 0},
                        "length": {"type": "integer", "minimum": 1, "maximum": 12000},
                    }),
                    _action("resume", {"continuation": CONTINUATION_SCHEMA}),
                    _action("cancel", {}),
                    _action("release_workspace", {}),
                ]},
            },
            "required": ["task_id", "action"],
            "additionalProperties": False,
        },
    },
}
