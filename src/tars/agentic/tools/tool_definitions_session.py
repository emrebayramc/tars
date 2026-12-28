"""Session tool definitions: project context, todos, questions, MCP, usage, and mode.

Also holds WebFetch and ReadLints. Follows `tool_definitions_workspace.py` in
the assembled `TOOL_DEFINITIONS` list.
"""
from __future__ import annotations

from tars.agentic.tools.tool_timeout import TIMEOUT_CLASS_PROPERTY, TIMEOUT_SECONDS_PROPERTY

SESSION_TOOL_DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": "ReadProjectContext",
            "description": (
                "Read a saved project note with its scope, paths and source; omit id for a short metadata catalog. "
                "Notes are reference evidence, not user restrictions or current prerequisites."
            ),
            "parameters": {
                "type": "object",
                "properties": {"id": {"type": "string", "description": "Note id from the catalog."}},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "SaveProjectContext",
            "description": (
                "Save scoped observations/proposals in `.tars/context.json`, not user "
                "restrictions. Upserts require kind and scope; source identity is recorded."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "operation": {
                        "type": "string",
                        "enum": ["upsert", "deprecate", "delete"],
                        "description": "Whether to add/update, deprecate, or delete a note.",
                    },
                    "id": {
                        "type": "string",
                        "description": "Stable short id, e.g. kitup_prediction_semantics.",
                    },
                    "text": {
                        "type": "string",
                        "description": "Evidence or proposal, including uncertainty and conditions.",
                    },
                    "kind": {
                        "type": "string",
                        "enum": ["observation", "proposal"],
                        "description": "Required for upsert; proposals are not established facts.",
                    },
                    "scope": {
                        "type": "string",
                        "description": (
                            "Required for upsert: the specific activity/conditions "
                            "this note applies to."
                        ),
                    },
                    "paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Relevant file or directory paths for this note.",
                    },
                    "supersedes": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional note ids this note replaces; they are removed.",
                    },
                },
                "required": ["operation", "id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "TodoWrite",
            "description": (
                "Manage the visible task list for multi-step work. Mark each task completed "
                "when you move to the next; a completed final answer closes the active one."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "tasks": {
                        "type": "array",
                        "description": (
                            "Complete current plan. Default replaces the widget; "
                            "include every task that should remain visible. Omit tasks, "
                            "including deferred tasks, when they are stale or out of scope."
                        ),
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {
                                    "type": "string",
                                    "description": "Unique task identifier",
                                },
                                "description": {
                                    "type": "string",
                                    "description": "What the task involves",
                                },
                                "status": {
                                    "type": "string",
                                    "enum": [
                                        "pending",
                                        "in_progress",
                                        "completed",
                                        "cancelled",
                                        "deferred",
                                    ],
                                },
                                "exploration_justification": {
                                    "type": "string",
                                    "description": (
                                        "Concrete blocker requiring discovery after the soft "
                                        "execution target; use only on the in-progress task."
                                    ),
                                },
                            },
                            "required": ["id", "status"],
                        },
                    },
                    "replace": {
                        "type": "boolean",
                        "description": (
                            "Default true. Set false only to merge by id."
                        ),
                    },
                },
                "required": ["tasks"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "WebFetch",
            "description": "Fetch one public URL as text.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "The URL to fetch"},
                    "timeout_class": TIMEOUT_CLASS_PROPERTY,
                    "timeout_seconds": TIMEOUT_SECONDS_PROPERTY,
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ReadLints",
            "description": "Lint changed files.",
            "parameters": {
                "type": "object",
                "properties": {
                    "paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "File paths to lint",
                    },
                    "timeout_class": TIMEOUT_CLASS_PROPERTY,
                    "timeout_seconds": TIMEOUT_SECONDS_PROPERTY,
                },
                "required": ["paths"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "AskQuestion",
            "description": (
                "Ask only when a decision blocks safe progress or an explicit requirement. "
                "For a requested draft, state a reversible assumption instead of asking "
                "whether to propose one."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "questions": {
                        "type": "array",
                        "description": "Questions to present to the user",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {
                                    "type": "string",
                                    "description": "Unique question identifier",
                                },
                                "prompt": {"type": "string", "description": "The question text"},
                                "options": {
                                    "type": "array",
                                    "items": {
                                        "type": "object",
                                        "properties": {
                                            "id": {"type": "string"},
                                            "label": {
                                                "type": "string",
                                                "description": "Display text",
                                            },
                                            "scope": {
                                                "type": "string",
                                                "enum": ["continuation", "correction", "new_goal"],
                                                "description": "Goal relationship.",
                                            },
                                        },
                                        "required": ["id", "label", "scope"],
                                    },
                                },
                                "allow_multiple": {
                                    "type": "boolean",
                                    "description": "Allow multi-select",
                                },
                            },
                            "required": ["id", "prompt", "options"],
                        },
                    },
                },
                "required": ["questions"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "MCPListTools",
            "description": "Discover MCP tools by name and short description; "
            "request one exact tool_name for its full schema.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Optional words to search tool names and descriptions; best matches come first.",
                    },
                    "tool_name": {
                        "type": "string",
                        "description": "Exact tool name to retrieve its full schema.",
                    },
                    "cursor": {
                        "type": "string",
                        "description": "Pagination cursor returned by an earlier catalog listing.",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "MCPCallTool",
            "description": "Call an MCP tool listed by MCPListTools.",
            "parameters": {
                "type": "object",
                "properties": {
                    "tool_name": {
                        "type": "string",
                        "description": "Exact MCP tool name from MCPListTools.",
                    },
                    "arguments": {
                        "type": "object",
                        "description": "Arguments object for the MCP tool.",
                    },
                },
                "required": ["tool_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ManageMCPServers",
            "description": "Manage workspace MCP servers in `.tars/mcp.json`.",
            "parameters": {
                "type": "object",
                "properties": {
                    "operation": {
                        "type": "string",
                        "enum": ["list", "add", "remove"],
                        "description": "MCP config operation.",
                    },
                    "name": {
                        "type": "string",
                        "description": "Stable server name for add/remove.",
                    },
                    "transport": {
                        "type": "string",
                        "enum": ["stdio", "http", "sse", "streamable-http"],
                        "description": "Transport type. Defaults to stdio.",
                    },
                    "command": {
                        "type": "string",
                        "description": "Command for stdio MCP servers.",
                    },
                    "args": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Command args for stdio MCP servers.",
                    },
                    "env": {
                        "type": "object",
                        "additionalProperties": {"type": "string"},
                        "description": "Environment variables; output is redacted.",
                    },
                    "cwd": {
                        "type": "string",
                        "description": "Optional stdio working directory.",
                    },
                    "url": {"type": "string", "description": "Endpoint URL."},
                    "headers": {
                        "type": "object",
                        "additionalProperties": {"type": "string"},
                        "description": (
                            "Optional headers; output is redacted. The TARS app resolves "
                            "${file:/absolute/or/workspace/path} values at runtime."
                        ),
                    },
                },
                "required": ["operation"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "GetUsageStats",
            "description": "Return session usage since the previous PR footer.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "SwitchMode",
            "description": "Request a mode switch; returning to Agent requires user approval.",
            "parameters": {
                "type": "object",
                "properties": {
                    "target_mode_id": {
                        "type": "string",
                        "enum": ["plan", "agent"],
                        "description": "The mode to switch to.",
                    },
                    "explanation": {
                        "type": "string",
                        "description": "Brief reason for the switch.",
                    },
                },
                "required": ["target_mode_id"],
            },
        },
    },
]
