"""Whole-history omission for the Supervisor's model input."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from pantaray_agents.agents.action_agent.runtime.state import (
    ActionAgentState,
    HistoryEntry,
)
from pantaray_agents.schema.agent.action import SHORT_STEP_SUFFIX_PATTERN, StepType
from pantaray_agents.schema.agent.action_history import (
    SUPERVISOR_SCOPE_HANDLE,
    build_short_step_id_regex,
)

_HISTORY_REF = build_short_step_id_regex(suffix_pattern=SHORT_STEP_SUFFIX_PATTERN)


@dataclass(frozen=True, slots=True)
class _OmissibleStep:
    boundary: int
    scope: str
    position: int


@dataclass(frozen=True, slots=True)
class HistoryWindow:
    entries: Sequence[HistoryEntry]
    omissions: dict[str, _OmissibleStep]
    boundaries: tuple[int, ...]

    @classmethod
    def from_entries(cls, entries: Sequence[HistoryEntry]) -> HistoryWindow:
        """Keep whole provider turns and protect entries without a retrieval ref."""

        groups: dict[str, list[HistoryEntry]] = {
            entry["step_id"]: []
            for entry in entries
            if entry["step_type"] == StepType.LLM_OUTPUT
        }
        commentary: list[HistoryEntry] = []
        preceding_think: str | None = None
        latest_batch: str | None = None
        for entry in entries:
            match entry["step_type"]:
                case StepType.USER_REQUEST:
                    # Commentary before a USER belongs to the prior exchange.
                    commentary.clear()
                    preceding_think = None
                case StepType.ASSISTANT_MESSAGE:
                    commentary.append(entry)
                case StepType.LLM_OUTPUT:
                    preceding_think = entry["step_id"]
                    groups[preceding_think].extend(commentary)
                    groups[preceding_think].append(entry)
                    commentary.clear()
                case StepType.TOOL_EXECUTION:
                    # Older checkpoints lack the declaring THINK id. Their
                    # contiguous results still belong to the preceding THINK.
                    owner = entry.get("llm_step_id", preceding_think)
                    if owner is not None and owner in groups:
                        groups[owner].append(entry)
                        latest_batch = owner

        last_execution = next(reversed(groups), None)
        omissions: dict[str, _OmissibleStep] = {}
        boundaries: set[int] = set()
        for think_id, group in groups.items():
            if think_id in (latest_batch, last_execution):
                continue
            if any(entry.get("agents_md") for entry in group):
                continue
            refs = [
                _HISTORY_REF.fullmatch(entry.get("short_step_id", ""))
                for entry in group
            ]
            if any(ref is None for ref in refs):
                continue
            boundary = max(entry["step_number"] for entry in group) + 1
            boundaries.add(boundary)
            for entry, ref in zip(group, refs, strict=True):
                assert ref is not None
                scope, position, _suffix = ref.groups()
                omissions[entry["step_id"]] = _OmissibleStep(
                    boundary, scope, int(position)
                )

        return cls(entries, omissions, tuple(sorted(boundaries)))

    def view(
        self, state: ActionAgentState, *, before: int
    ) -> tuple[ActionAgentState, str]:
        """Project the model input without changing the durable history."""

        kept: list[HistoryEntry] = []
        ranges: dict[str, tuple[int, int]] = {}
        for entry in self.entries:
            omission = self.omissions.get(entry["step_id"])
            if omission is None or omission.boundary > before:
                kept.append(entry)
                continue
            first, last = ranges.get(
                omission.scope, (omission.position, omission.position)
            )
            ranges[omission.scope] = (
                min(first, omission.position),
                max(last, omission.position),
            )
        if not ranges:
            return state, ""
        positions = ", ".join(
            f"{scope} positions {first}–{last}"
            for scope, (first, last) in ranges.items()
        )
        notice = (
            f"Older Action history was omitted within {positions}. "
            "Use history_fetch with range {scope, start, end} for the positions you need. "
            "Split wider ranges at the tool's limit."
        )
        return {
            **state,
            "history_by_scope": {
                **state["history_by_scope"],
                SUPERVISOR_SCOPE_HANDLE: kept,
            },
        }, notice
