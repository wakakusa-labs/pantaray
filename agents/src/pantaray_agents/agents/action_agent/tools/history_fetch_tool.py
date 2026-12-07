"""history_fetch ツール定義。"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import TypedDict, cast

from pantaray_agents.schema.agent.action import StepType
from pantaray_agents.schema.agent.action_history import (
    HISTORY_FETCH_MAX_REFS,
    HISTORY_FETCH_SHORT_STEP_PATTERN,
    SCOPE_HANDLE_PATTERN,
    history_fetch_refs_schema,
)
from pantaray_agents.schema.agent.base import JSONValue
from pantaray_agents.tools.contract import ToolConcurrency
from pantaray_agents.utils.strict_numbers import is_strict_int

from .base import (
    InputSpec,
    ToolDefinition,
    ToolGuideSpec,
    ToolPolicyValidationError,
    ToolSpec,
    field_spec,
    tool_execution_policy,
)

_MAX_RANGE_POSITIONS = 100


class HistoryFetchRange(TypedDict):
    scope: str
    start: int
    end: int


def _validate_history_fetch_args(args: Mapping[str, JSONValue]) -> None:
    selection = args.get("range")
    if selection is None:
        if "refs" not in args:
            raise ToolPolicyValidationError("Provide either refs or range.")
        return
    if "refs" in args or "cursor" in args:
        raise ToolPolicyValidationError("Use range without refs or cursor.")

    bounds = cast("dict[str, JSONValue]", selection)
    if re.fullmatch(SCOPE_HANDLE_PATTERN, cast(str, bounds["scope"])) is None:
        raise ToolPolicyValidationError("Range scope must be S or a goal such as G1.")
    start, end = bounds["start"], bounds["end"]
    if not is_strict_int(start) or not is_strict_int(end):
        raise ToolPolicyValidationError("Range start and end must be integers.")
    if not 0 <= end - start < _MAX_RANGE_POSITIONS:
        raise ToolPolicyValidationError(
            f"Range end must be at least start and span at most {_MAX_RANGE_POSITIONS} positions."
        )


HISTORY_FETCH_TOOL = ToolDefinition.from_spec(
    ToolSpec(
        tool_id="history_fetch",
        name="History Fetch",
        description=(
            "Fetch persisted steps in this Action without rerunning tools. Select "
            "displayed short step IDs or an inclusive range within one scope."
        ),
        guide=ToolGuideSpec(
            what=(
                "Retrieve stored USER, ASSISTANT, THINK, and TOOL history. "
                "Use refs to page through exact entries in the requested order, or range "
                "to get existing entries in history order, with model prompts and internal thinking omitted."
            ),
            when=(
                "Use when compressed history omits details needed for the current "
                "decision."
            ),
            pitfalls=(
                "Use only displayed IDs with refs. Continue with the same ordered refs and "
                "the returned next_cursor until it is null. Concatenate content fragments "
                "in offset order. If selected content changes, restart without a cursor. "
                "For range, use scope S or a goal such as G1, and inclusive local positions "
                f"spanning at most {_MAX_RANGE_POSITIONS}. If range content is saved to a "
                "file, use read or grep with its returned path."
            ),
        ),
        concurrency=ToolConcurrency("parallel"),
        execution_policy=tool_execution_policy(
            intent_class="read_only",
            default_timeout_ms=30_000,
        ),
        input_spec=InputSpec(
            fields=(
                field_spec(
                    name="refs",
                    schema=history_fetch_refs_schema(),
                ),
                field_spec(
                    name="range",
                    schema={
                        "type": "object",
                        "properties": {
                            "scope": {
                                "type": "string",
                                "pattern": rf"^{SCOPE_HANDLE_PATTERN}$",
                            },
                            "start": {"type": "integer", "minimum": 1},
                            "end": {"type": "integer", "minimum": 1},
                        },
                        "required": ["scope", "start", "end"],
                        "additionalProperties": False,
                    },
                    description=f"Inclusive local positions in one scope, at most {_MAX_RANGE_POSITIONS}. Use without refs or cursor.",
                ),
                field_spec(
                    name="cursor",
                    schema={
                        "type": ["string", "null"],
                        # SHA-256 hex, a colon, and at most 20 offset digits. The bound
                        # lives in the pattern: with `maxLength` beside it, the gpt-6 models
                        # stop with `max_output_tokens` before writing any token.
                        "pattern": "^[0-9a-f]{64}:[0-9]{1,20}$",
                    },
                    required=False,
                    description="Use next_cursor from the preceding page with the same refs; omit for the first page.",
                ),
            )
        ),
        pre_validate_args=_validate_history_fetch_args,
        output_schema={
            "type": "object",
            "properties": {
                "refs": {
                    **history_fetch_refs_schema(),
                    "description": "Short step IDs of the returned entries, in document order.",
                    "minItems": 0,
                    "maxItems": _MAX_RANGE_POSITIONS * len(StepType),
                },
                "content": {
                    "type": "string",
                    "description": "A refs page or the complete range serialized as JSON, including stored tool outputs.",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Zero-based character offset in the JSON document.",
                },
                "total_characters": {"type": "integer", "minimum": 1},
                "next_cursor": {"type": ["string", "null"]},
            },
            "required": [
                "refs",
                "content",
                "offset",
                "total_characters",
                "next_cursor",
            ],
            "additionalProperties": False,
        },
    )
)


__all__ = [
    "HISTORY_FETCH_MAX_REFS",
    "HISTORY_FETCH_SHORT_STEP_PATTERN",
    "HISTORY_FETCH_TOOL",
]
