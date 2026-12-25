from tars.agentic.terminal.terminal_repair_tools import cache_preserving_tools


def _tool(name):
    return {"type": "function", "name": name, "parameters": {"type": "object", "properties": {}}}


FULL = [_tool("Read"), _tool("Write"), _tool("Shell")]


def test_dropping_all_tools_keeps_the_schema_and_disables_calls():
    tools, choice = cache_preserving_tools("azure/gpt-6.2-sol", [], FULL)
    assert tools is FULL and choice == "none"


def test_a_subset_moves_into_allowed_tools():
    tools, choice = cache_preserving_tools("openai/gpt-6.2-sol", [_tool("Read")], FULL)
    assert tools is FULL
    assert choice == {"type": "allowed_tools", "mode": "auto",
                      "tools": [{"type": "function", "name": "Read"}]}


def test_unchanged_or_grown_schema_is_sent_as_is():
    same = [_tool("Read"), _tool("Write"), _tool("Shell")]
    assert cache_preserving_tools("azure/gpt-6.2-sol", same, FULL) == (same, None)
    grown = [*FULL, _tool("WebSearch")]
    assert cache_preserving_tools("azure/gpt-6.2-sol", grown, FULL) == (grown, None)


def test_first_step_and_other_providers_are_untouched():
    assert cache_preserving_tools("azure/gpt-6.2-sol", [], None) == ([], None)
    assert cache_preserving_tools("anthropic/claude-opus-5-5", [], FULL) == ([], None)
    assert cache_preserving_tools("local/qwen", [], FULL) == ([], None)
