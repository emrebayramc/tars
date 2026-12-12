"""The versioned tool-availability receipt shared by runtime and analysis."""

import json
import logging

_log = logging.getLogger(__name__)


def parse_tool_availability(content, tool):
    if not isinstance(content, str) or not content.startswith("ERROR: {"):
        return None
    try:
        receipt = json.loads(content[len("ERROR: "):])
    except json.JSONDecodeError as error:
        _log.debug("Error output is not an availability receipt: %s", error)
        return None
    if (not isinstance(receipt, dict)
            or receipt.get("type") != "tars.tool_availability.v1"
            or receipt.get("tool") != tool or receipt.get("status") != "unavailable"):
        return None
    if not all(isinstance(receipt.get(key), str) and receipt[key]
               for key in ("tool", "reason", "message")):
        _log.warning("Invalid tool availability receipt for %s", tool)
        return None
    result = {key: receipt[key] for key in ("type", "tool", "status", "reason", "message")}
    if isinstance(receipt.get("diagnostics"), dict):
        result["diagnostics"] = receipt["diagnostics"]
    return result


def availability_message(tool, reason, diagnostics=None):
    label = "Web search" if tool == "WebSearch" else tool
    causes = diagnostics.get("causes", []) if isinstance(diagnostics, dict) else []
    codes = list(dict.fromkeys(
        cause["code"] for cause in (causes if isinstance(causes, list) else [])
        if isinstance(cause, dict) and isinstance(cause.get("code"), str) and cause["code"]
    ))
    detail = {
        "connection_failed": (
            f"The configured service could not be reached. Connection error: {', '.join(codes)}."
            if codes else
            "The configured service could not be reached; the network cause is unknown."
        ),
        "not_configured": "Its required configuration is missing.",
        "startup_failed": "Its local search service could not start.",
        "startup_pending": "Its local search service is still starting.",
        "incomplete_search": "Search coverage is incomplete because upstream providers reported failures.",
        "invalid_configuration": "Its configuration is invalid.",
        "http_error": "Its service returned an unsuccessful HTTP response.",
        "invalid_response": "Its service did not return a usable response.",
    }.get(reason, "This tool returned no usable evidence.")
    return (
        f"{label} was unavailable for this call. {detail} "
        "This failure is not evidence that no matching information exists."
    )
