# Qwen and local-model terminal decisions

## Background

This contract covers `qwencloud/` and `local/` models
(`uses_terminal_tool` in `src/tars/agentic/terminal/terminal_transport.py`).
Local servers (Ollama, LM Studio, vLLM) apply a text schema as a grammar over
the whole output, which leaves no room for a tool call, so they use the same
transport.

TARS requires a complete structured decision before admitting continuation or
approval controls. Qwen can return prose followed by fenced JSON even when the
request sends `text.format.type=json_schema` with `strict=true`; its
structured-output documentation says multimodal input does not enforce JSON
schemas. Changing the schema nesting or extracting JSON from prose would not
repair the required runtime contract, so Qwen terminal decisions travel as
function-call arguments instead.

## Contract

- Qwen and local primary turns use `FinishTurn` function arguments for the existing
  terminal schema instead of text-schema enforcement.
- The tool is selected before the request, not as a retry or a parser fallback.
  Other providers retain their structured-text transport.
- Ordinary text remains commentary. The complete answer comes from the
  decision's `answer` field, without shortening or regenerating it.
- A terminal call must be alone, identified, and complete. Its arguments pass
  through the same decision, planning, approval, and rendering code.
  An unambiguous answer is retained even when the call envelope is rejected;
  no sibling tools or rejected control updates are executed.
- A `working` decision retains the existing full-replay continuation behavior.
  PR snapshot acquisition retains its existing behavior as well.
- Raw terminal function calls and response IDs are retained in turn exports.
- Successful terminal publication saves an accepted function-call receipt
  with the current response candidate. The next cross-turn request sends
  that receipt before the user message; a replacement candidate clears it.
  Rejected or superseded terminal publications do not acknowledge the call.
- The readiness check, run when a session changes to a Qwen model, exercises
  an observation call followed by
  local replay of that call and its result, then a terminal decision.
  Optional provider-side response history is not a readiness prerequisite.
  It uses the existing non-streaming provider call so no stream-drainer thread
  can outlive a failed readiness request. It does not execute workspace tools
  or choose a different model. Streaming remains a separate runtime path.
## Primary Sources

- Qwen structured output:
  https://docs.qwencloud.com/developer-guides/text-generation/structured-output
- Qwen Responses function calling:
  https://docs.qwencloud.com/api-reference/chat/openai-responses
- Anthropic harness research on premature completion and end-to-end evidence:
  https://www.anthropic.com/engineering/effective-harnesses-for-long-running-agents
