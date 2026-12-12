"""Validate model-authored arguments before normalization, approval, or dispatch."""
from __future__ import annotations

import json
from functools import lru_cache
from hashlib import sha256

from jsonschema import Draft202012Validator


@lru_cache(maxsize=128)
def _validator(schema_json):
    return Draft202012Validator(json.loads(schema_json))


def _relevant_errors(error):
    if error.validator not in {"anyOf", "oneOf"} or not isinstance(error.instance, dict):
        return [error]
    # Select defined protocol discriminators, not a guess about natural-language intent.
    choices = error.validator_value
    matching = [
        index for index, choice in enumerate(choices)
        if any(isinstance(prop, dict) and "const" in prop
               and key in error.instance and error.instance[key] == prop["const"]
               for key, prop in choice.get("properties", {}).items())
    ]
    if len(matching) != 1:
        return [error]
    nested = [child for child in error.context if child.schema_path and child.schema_path[0] == matching[0]]
    return [item for child in nested for item in _relevant_errors(child)] or [error]


def _issue(error):
    result = {"path": list(error.absolute_path), "rule": error.validator}
    if error.validator == "required":
        result["missing_fields"] = [key for key in error.validator_value if key not in error.instance]
    elif error.validator == "additionalProperties":
        result["unexpected_fields"] = [
            key for key in error.instance if key not in error.schema.get("properties", {})
        ]
    elif error.validator in {
        "type", "enum", "const", "minLength", "maxLength", "minimum", "maximum",
        "minItems", "maxItems", "pattern",
    }:
        result["expected"] = error.validator_value
    elif error.validator in {"anyOf", "oneOf"}:
        result["allowed_variants"] = [
            {key: value["const"] for key, value in choice.get("properties", {}).items()
             if isinstance(value, dict) and "const" in value}
            for choice in error.validator_value
        ]
    return result


def invalid_tool_argument_results(batch, tools, state=None):
    """Return source-bound nonexecution receipts; never alter arguments or invoke a retry."""
    from tars.agentic.tools.tool_execution_status import mark_server_nonexecuted
    from tars.execution_approval import nonexecuted_result

    schemas = {tool["name"]: tool["parameters"] for tool in tools
               if tool.get("type") == "function"}
    invalid = {}
    for call_id, name, args in batch:
        schema = schemas.get(name) if isinstance(name, str) else None
        if schema is None:
            invalid[call_id] = {"code": "tool_not_advertised", "tool": name}
            continue
        schema_json = json.dumps(schema, sort_keys=True, separators=(",", ":"))
        issues = [_issue(item) for error in _validator(schema_json).iter_errors(args)
                  for item in _relevant_errors(error)]
        if issues:
            invalid[call_id] = {
                "code": "invalid_tool_arguments", "tool": name,
                "schema_sha256": sha256(schema_json.encode()).hexdigest(),
                "issues": issues[:8], "omitted_issues": max(0, len(issues) - 8),
            }
    if not invalid:
        return None
    results = []
    for call_id, name, args in batch:
        error = invalid.get(call_id) or {
            "code": "batch_not_executed", "invalid_call_ids": list(invalid),
        }
        content = "ERROR: " + json.dumps({
            **error, "call_id": call_id, "execution_status": "not_executed",
            "arguments_sha256": sha256(json.dumps(
                args, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            ).encode()).hexdigest(),
            "instruction": "Correct the indicated arguments using the advertised schema. No batch tool executed.",
        }, ensure_ascii=False)
        result = nonexecuted_result(state, call_id, name, args, content)
        result["argument_validation_failed"] = True
        results.append(mark_server_nonexecuted(state, result))
    return results


def prepare_model_tool_batch(state, batch, tools):
    from tars.agentic.evidence.tool_evidence import (
        _evidence_decision_block_results,
        _extract_tool_result_context_requests,
    )
    from tars.agentic.tools.tool_batch_mutation import reject_browser_selection_batch

    invalid = invalid_tool_argument_results(batch, tools, state)
    if invalid is not None:
        return invalid
    blocked = reject_browser_selection_batch(batch, state)
    if blocked is not None:
        return blocked
    decision = _extract_tool_result_context_requests(state, batch)
    return _evidence_decision_block_results(batch, decision)
