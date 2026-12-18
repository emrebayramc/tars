"""Commit the primary answer's explicit scope declaration without another model call."""
from __future__ import annotations

from pydantic import Field

from tars.agentic.objective.objective_state import Record
from tars.agentic.objective.objective_tool_contract import (
    Description,
    Identifier,
    RetirementReason,
    SourceRestriction,
    _schema,
)


class TerminalConstraintSelection(Record):
    expected_revision: int = Field(
        ge=0, strict=True, description="Committed revision (must match nonempty work_selection).",
    )
    constraints: list[SourceRestriction] = Field(default_factory=list, max_length=16)
    retired_constraint_ids: list[Identifier] = Field(default_factory=list, max_length=32)
    retirement_quote: Description | None = Field(
        default=None, description="Optional exact current user quote.",
    )
    retirement_reason: RetirementReason | None = Field(
        default=None, description="Why retired restrictions are mistaken, expired, or superseded (or null).",
    )


def nullable_record_schema(model):
    validation_only = {
        "minimum", "maximum", "minLength", "maxLength", "pattern", "minItems", "maxItems",
        "title", "default",
    }

    def strict(value):
        if isinstance(value, list):
            return [strict(item) for item in value]
        if not isinstance(value, dict):
            return value
        result = {
            key: strict(item) for key, item in value.items() if key not in validation_only
        }
        if result.get("type") == "object":
            result["required"] = list(result.get("properties") or {})
            result["additionalProperties"] = False
        return result

    return {"anyOf": [strict(_schema(model)), {"type": "null"}]}


def constraint_selection_schema():
    return nullable_record_schema(TerminalConstraintSelection)
