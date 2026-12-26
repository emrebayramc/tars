"""Workspace tool definitions: shell, file, search, pull-request, and subagent tools.

The list starts with the browser and video tool definitions. Order is part of
the serialized tool schema, so keep it stable.
"""
from __future__ import annotations

from tars.agentic.integrations.video_tool_definitions import VIDEO_TOOL_DEFINITIONS
from tars.agentic.pull_requests.new_pr_delivery_schema import NEW_PR_DELIVERY_TOOL
from tars.agentic.pull_requests.pr_work_tool_schema import SELECT_PR_WORK_TOOL
from tars.agentic.subagents.continuation_schema import AWAIT_TASK_TOOL
from tars.agentic.tools.tool_definitions_browser import BROWSER_TOOL_DEFINITIONS
from tars.agentic.tools.tool_timeout import TIMEOUT_CLASS_PROPERTY, TIMEOUT_SECONDS_PROPERTY

WORKSPACE_TOOL_DEFINITIONS = [
    *BROWSER_TOOL_DEFINITIONS,
    *VIDEO_TOOL_DEFINITIONS,
    NEW_PR_DELIVERY_TOOL,
    {
        "type": "function",
        "function": {
            "name": "RequestToolPack",
            "description": "Enable an optional tool pack for the next step.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pack": {
                        "type": "string",
                        "enum": [
                            "editing", "planning", "web", "project",
                            "browser", "media", "mcp", "sessions", "all",
                        ],
                        "description": "Optional tool pack to hydrate with full schemas.",
                    },
                },
                "required": ["pack"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ManageEvidence",
            "description": (
                "Pin, unpin, or request results from calls in this turn by call id. "
                "Request replays context; it does not execute a check, renew its objective "
                "revision, or create a VerifyObjectiveEvidence call id."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["pin", "unpin", "request"],
                    },
                    "call_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                },
                "required": ["action", "call_ids"],
            },
        },
    },
    SELECT_PR_WORK_TOOL,
    {
        "type": "function",
        "function": {
            "name": "GetPullRequestSnapshot",
            "description": (
                "Get PR repository/URL, head/base branches and SHAs, description, complete changed-file "
                "inventory, revision-pinned patches, and contents when GitHub omits a patch."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "pr": {
                        "type": "string",
                        "description": "Pull request number or full GitHub pull request URL.",
                    },
                    "known_head_ref_oid": {
                        "type": "string",
                        "pattern": "^[0-9a-f]{40}$",
                        "description": (
                            "Prior snapshot head SHA. Supply it alone for ancestry evidence "
                            "with the full current snapshot, or with its base SHA for cache reuse."
                        ),
                    },
                    "known_base_ref_oid": {
                        "type": "string",
                        "pattern": "^[0-9a-f]{40}$",
                        "description": "Prior snapshot base SHA; unchanged returns no patches.",
                    },
                    "timeout_class": TIMEOUT_CLASS_PROPERTY,
                    "timeout_seconds": TIMEOUT_SECONDS_PROPERTY,
                },
                "required": ["pr"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "GetPullRequestReviewHistory",
            "description": (
                "Read reviews and comments on recent closed PRs authored by the authenticated "
                "GitHub user in the reviewed PR's repository. Returns commenter identities "
                "and URLs."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "pr": {"type": "string", "description": "Full URL of the reviewed GitHub PR."},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 15},
                    "offset": {
                        "type": "integer", "minimum": 0, "maximum": 99,
                        "description": "Index into the bounded closed-PR listing; use for older PRs.",
                    },
                    "reviewer_login": {
                        "type": "string",
                        "description": (
                            "Exact GitHub login to filter; omit first to discover "
                            "logins in commenter_counts."
                        ),
                    },
                    "timeout_class": TIMEOUT_CLASS_PROPERTY,
                    "timeout_seconds": TIMEOUT_SECONDS_PROPERTY,
                },
                "required": ["pr"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "PrReviewFixDelivery",
            "description": (
                "Verify the explicit PR checkout, branch, revision and changed-path boundary "
                "before optional authorized validation, commit and push. Never switches branches. "
                "A recorded unapplied commit can be resumed after the same boundary checks. "
                "Configured exact-command policies require Shell instead of this compound tool."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "finding": {
                        "type": "string",
                        "description": (
                            "Optional explicit review finding; defaults to the carried "
                            "transition finding."
                        ),
                    },
                    "validation_command": {
                        "type": "string",
                        "description": (
                            "Run only when user/workspace policy authorizes validation. Omit to "
                            "deliver without running checks; prior evidence is not automatically rerun."
                        ),
                    },
                    "run_git_hooks": {
                        "type": "boolean",
                        "description": (
                            "Explicitly choose whether commit/push may run repository hooks. "
                            "Honor user validation restrictions and required hook policy; false "
                            "disables hooks for these commands only, not GitHub merge controls."
                        ),
                    },
                    "commit_message": {
                        "type": "string",
                        "description": "Commit message for the fix.",
                    },
                    "pr": {
                        "type": "string",
                        "description": "Full GitHub PR URL; a number alone is ambiguous across checkouts.",
                    },
                    "repository_path": {
                        "type": "string",
                        "description": (
                            "Absolute root of the edited PR worktree. Omit only to reuse this "
                            "session's recorded checkout for this exact PR; never defaults to session cwd."
                        ),
                    },
                    "expected_head_oid": {
                        "type": "string",
                        "pattern": "^[0-9a-f]{40}$",
                        "description": "Full current PR head SHA; checkout HEAD must match before committing.",
                    },
                    "head_ref": {
                        "type": "string",
                        "description": "Known PR head branch to receive the push.",
                    },
                    "intended_paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Repository-relative paths changed by the approved fix. "
                            "Delivery refuses unrelated working-tree changes and stages only "
                            "these paths."
                        ),
                    },
                },
                "required": [
                    "commit_message", "pr", "head_ref", "expected_head_oid", "intended_paths", "run_git_hooks"
                ],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "Shell",
            "description": (
                "Run bounded commands; use dedicated tools for files. Shell exit status is "
                "the final process status, not proof that all nested checks succeeded. "
                "Shell browser scripting is not bound to an authenticated tab; for browser "
                "UI work use the browser pack to connect and select the intended tab. "
                "For multi-command checks propagate failures and quote arguments to avoid "
                "unintended shell expansion."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "The shell command to execute"},
                    "approval_required": {
                        "type": "boolean",
                        "description": (
                            "Decide whether this exact command needs the user's approval before "
                            "execution. Set true for operations that should not run without "
                            "explicit consent; false otherwise. Configured user policy may "
                            "also require approval or prohibit execution."
                        ),
                    },
                    "changes_outside_project": {
                        "type": "array",
                        "items": {"type": "string", "minLength": 1},
                        "description": (
                            "Every folder outside the project whose files this command creates, "
                            "changes or deletes, except temporary folders; [] if none. TARS asks the "
                            "user about folders they have not always allowed, so do not also set "
                            "approval_required for that."
                        ),
                    },
                    "timeout_class": TIMEOUT_CLASS_PROPERTY,
                    "timeout_seconds": TIMEOUT_SECONDS_PROPERTY,
                },
                "required": ["command", "approval_required", "changes_outside_project"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "Read",
            "description": (
                "Read a file, line range, or directory. IDE remote reads are limited "
                "to the active repository and its registered worktrees; external "
                "paths need an authorized system command. For large structured "
                "artifacts, select only the needed fields instead of loading "
                "entire arrays into context."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Absolute or relative file path"},
                    "start_line": {
                        "type": "integer",
                        "description": "Start line (1-indexed, optional).",
                    },
                    "end_line": {
                        "type": "integer",
                        "description": (
                            "End line (1-indexed, optional; omit or use 0 to read to EOF)."
                        ),
                    },
                    "timeout_class": TIMEOUT_CLASS_PROPERTY,
                    "timeout_seconds": TIMEOUT_SECONDS_PROPERTY,
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ReadSkill",
            "description": "Load a skill by its exact catalog name before applying it.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Exact skill name from <agent_skills>.",
                    },
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "FileOutline",
            "description": "List symbols and headings with line numbers.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Absolute or relative file path"},
                    "timeout_class": TIMEOUT_CLASS_PROPERTY,
                    "timeout_seconds": TIMEOUT_SECONDS_PROPERTY,
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "MultiFileBulkStrReplace",
            "description": (
                "Atomically replace exact file text. Use existing Read paths once each; combine "
                "all edits per path. Copy old_str without line prefixes; JSON-encode once. "
                "Rejects placeholders, duplicate paths, no-ops and non-unique anchors; "
                "writes nothing on failure."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "files": {
                        "type": "array",
                        "minItems": 1,
                        "description": "One entry per existing file, with all its edits.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "path": {"type": "string", "description": "File path to edit"},
                                "edits": {
                                    "type": "array",
                                    "minItems": 1,
                                    "items": {
                                        "type": "object",
                                        "properties": {
                                            "old_str": {
                                                "type": "string",
                                                "description": "Exact string to find and replace",
                                            },
                                            "new_str": {
                                                "type": "string",
                                                "description": "Replacement string",
                                            },
                                        },
                                        "required": ["old_str", "new_str"],
                                    },
                                },
                            },
                            "required": ["path", "edits"],
                        },
                    },
                    "timeout_class": TIMEOUT_CLASS_PROPERTY,
                    "timeout_seconds": TIMEOUT_SECONDS_PROPERTY,
                },
                "required": ["files"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "Write",
            "description": "Create or overwrite one file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path to write"},
                    "content": {"type": "string", "description": "Complete file content"},
                    "timeout_class": TIMEOUT_CLASS_PROPERTY,
                    "timeout_seconds": TIMEOUT_SECONDS_PROPERTY,
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "Delete",
            "description": "Delete one file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path to delete"},
                    "timeout_class": TIMEOUT_CLASS_PROPERTY,
                    "timeout_seconds": TIMEOUT_SECONDS_PROPERTY,
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "Grep",
            "description": "Locate regex matches by file and line; use Read for surrounding context.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Regex pattern to search for"},
                    "path": {
                        "type": "string",
                        "description": "File or directory to search in",
                    },
                    "include": {
                        "type": "string",
                        "description": "Glob pattern to filter files, e.g. '*.py'",
                    },
                    "timeout_class": TIMEOUT_CLASS_PROPERTY,
                    "timeout_seconds": TIMEOUT_SECONDS_PROPERTY,
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "Glob",
            "description": "Find file paths by glob.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {
                        "type": "string",
                        "description": "Glob pattern, e.g. '**/*.py'",
                    },
                    "path": {
                        "type": "string",
                        "description": "Base directory to search from",
                    },
                    "timeout_class": TIMEOUT_CLASS_PROPERTY,
                    "timeout_seconds": TIMEOUT_SECONDS_PROPERTY,
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "WebSearch",
            "description": "Search the web with source URLs.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "SemanticSearch",
            "description": "Search code by meaning.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Natural-language code search query",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max results to return (default: 10)",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "Task",
            "description": (
                "Run an explicit subagent for separable work. "
                "Coding-capable subagents automatically receive an isolated Git "
                "worktree and task branch. Keep a narrow known change with the current "
                "agent; isolation alone does not require delegation. Inspect a paused "
                "owner's evidence before deciding to resume, narrow, or cancel and take over."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "subagent_type": {
                        "type": "string",
                        "description": (
                            "Which sub-agent type to invoke. Built-ins: explore, shell, "
                            "general, best_of_n. Also supports custom profile names "
                            "from .tars/subagents.json or ~/.tars/subagents.json."
                        ),
                    },
                    "prompt": {
                        "type": "string",
                        "description": "One separable outcome, known source anchors, and applicable "
                        "restrictions. Delegate the remaining gap, not the whole project lifecycle.",
                    },
                    "attempts": {
                        "type": "integer",
                        "description": "Attempts for best_of_n (default 3, max 4).",
                    },
                    "base_ref": {
                        "type": "string",
                        "description": (
                            "For explore, shell, or general, an existing commit or Git ref "
                            "to use for an isolated worktree. Omit to explore the current "
                            "workspace, or to base coding work on its HEAD. Isolated "
                            "worktrees do not include uncommitted changes."
                        ),
                    },
                    "model": {
                        "type": "string",
                        "description": (
                            "Optional model for explore, shell, or general. Omit or use "
                            "'default' for the configured profile or session model."
                        ),
                    },
                    "run_in_background": {
                        "type": "boolean",
                        "description": "If true, return a task_id instead of blocking.",
                    },
                },
                "required": ["subagent_type", "prompt"],
            },
        },
    },
    AWAIT_TASK_TOOL,
    {
        "type": "function",
        "function": {
            "name": "SaveRule",
            "description": "Save durable workspace guidance in `.tars/rules.md`.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": (
                            "Short title. Log-retrieval recipes: 'How to read logs: <stack>' "
                            "(e.g. 'How to read logs: api-prod (Kudu)'). "
                            "Incident playbooks: symptom-based."
                        ),
                    },
                    "rule": {
                        "type": "string",
                        "description": (
                            "Markdown rule content: pattern, diagnosis steps, commands, "
                            "and what to look for."
                        ),
                    },
                    "supersedes": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Existing `.tars/rules.md` section titles to delete before "
                            "writing this rule; use for consolidation."
                        ),
                    },
                },
                "required": ["title", "rule"],
            },
        },
    },
]
