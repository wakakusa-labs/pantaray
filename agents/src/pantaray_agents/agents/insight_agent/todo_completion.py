"""Judge which open TODOs one short Insight run's evidence shows are done.

A separate model call from the run that wrote the evidence: it sees the open
TODOs and what the run observed, and names the TODOs whose finishing act the
evidence shows, each with a reason for the user and the excerpts it rests on.
The host keeps an excerpt only when it appears verbatim in the evidence it sent,
and a TODO left with no excerpt stays open, so the model cannot complete a TODO
on text it wrote itself.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, assert_never

from pydantic import BaseModel, ConfigDict, Field

from pantaray_agents.agents.core.mixins.llm_usage import TokenSink
from pantaray_agents.agents.core.tool_llm_runner import ToolLlmRunner
from pantaray_agents.local_runtime.todos.core import auto_completable, quote_identity
from pantaray_agents.local_runtime.todos.display import (
    Done,
    HandedOver,
    NotStarted,
    Partial,
    Stopped,
    Waiting,
    Working,
    display_state,
)
from pantaray_agents.local_runtime.todos.model import AutoCompletion, LocalDate, TodoId
from pantaray_agents.local_runtime.todos.reads import TodoEntry, TodoList
from pantaray_agents.local_runtime.tooling.suggestion_research.snapshot import (
    OPEN_TODO_TEXT_MAX_CHARS,
    OPEN_TODOS_MAX,
)
from pantaray_agents.schema.agent.base import JSONValue
from pantaray_agents.utils.prompt_loader import prompt_loader

from .record_verification import VerifiedRecord

TODO_COMPLETION_PROMPT_NAME: Final = "insight_todo_completion"
# The proposal's opening states its target; the rest (where to work, why, how)
# would multiply the request by the number of open TODOs. Replays put a TODO
# with this much at about 170 input tokens, so `OPEN_TODOS_MAX` of them stay
# near 12k with the evidence.
PROPOSAL_START_MAX_CHARS: Final = 200
# A finishing act is one message or line; more excerpts only argue weaker cases.
MAX_QUOTES_PER_TODO: Final = 3


@dataclass(frozen=True, slots=True)
class JudgedTodo:
    """One open TODO as the judge sees it."""

    todo_id: TodoId
    text: str
    project_name: str | None
    # The row's display state kind, and the AI's note on it when it has one.
    state: str
    note: str | None
    # The start of the Suggestion's summary, for a TODO a Suggestion wrote.
    proposal: str | None
    # Earlier completions of it the user took back: it was not done then.
    undone: tuple[AutoCompletion, ...]


@dataclass(frozen=True, slots=True)
class CompletionEvidence:
    """What one short Insight run observed: its activity log, the screen
    records the host verified, and the connected services' change block; and
    the user's own message on the TODO when the judgement answers one."""

    # None before the first short Insight is saved.
    activity: str | None
    records: tuple[VerifiedRecord, ...]
    external_changes: str | None
    user_message: str | None


@dataclass(frozen=True, slots=True)
class TodoCompletion:
    todo_id: TodoId
    # Shown to the user as Pantaray's comment on the TODO.
    reason: str
    quotes: tuple[str, ...]


class CompletionClaim(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    todo: str = Field(description="The TODO's key from `todos`.")
    reason: str = Field(min_length=1)
    quotes: list[str] = Field(
        description="Excerpts copied character for character from `evidence`."
    )


class _CompletionVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    done: list[CompletionClaim]


def todos_to_judge(
    todo_list: TodoList,
    *,
    project_names: Mapping[str, str],
    proposals: Mapping[str, str],
) -> tuple[JudgedTodo, ...]:
    """The TODOs the judge may complete, newest last, at most `OPEN_TODOS_MAX`.

    `todo_list` is `read_todo_list` over every project, sorted by date added;
    `proposals` maps a suggestion id to its summary.
    """

    judged = (
        judged_todo(
            item,
            today=todo_list.today,
            project_names=project_names,
            proposals=proposals,
            started_action_id=None,
        )
        for item in todo_list.items
    )
    return tuple([todo for todo in judged if todo is not None][-OPEN_TODOS_MAX:])


def judged_todo(
    entry: TodoEntry,
    *,
    today: LocalDate,
    project_names: Mapping[str, str],
    proposals: Mapping[str, str],
    started_action_id: str | None,
) -> JudgedTodo | None:
    """The TODO as the judge sees it, or None when it may not complete it.

    It is one `auto_completable`, whose text can be sent whole: a condition
    cut off its end would be judged met.
    """

    todo, conversation = entry.todo, entry.conversation
    if len(todo.text) > OPEN_TODO_TEXT_MAX_CHARS or not auto_completable(
        todo, conversation, started_action_id=started_action_id
    ):
        return None
    state = display_state(todo, conversation, today)
    match state:
        case Working() | Waiting() | Partial():
            note = state.note
        case Stopped() | HandedOver() | NotStarted() | Done():
            note = None
        case _:
            assert_never(state)
    proposal = (
        proposals.get(todo.origin.suggestion_id)
        if todo.origin.kind == "suggestion"
        else None
    )
    return JudgedTodo(
        todo_id=todo.todo_id,
        text=todo.text,
        project_name=(
            None if todo.project_id is None else project_names.get(todo.project_id)
        ),
        state=state.kind,
        note=note,
        proposal=(
            None if not proposal else _clip(proposal.strip(), PROPOSAL_START_MAX_CHARS)
        ),
        undone=tuple(c for c in entry.auto_completions if c.undone_at is not None),
    )


def build_todo_completion_request(
    todos: Sequence[JudgedTodo], evidence: CompletionEvidence
) -> str:
    """The judge's input as one JSON document, so no field can pose as another.

    TODOs are keyed by position: a short key is cheaper and harder to miscopy
    than an id, and the host maps it back.
    """

    payload: dict[str, JSONValue] = {
        "todos": [
            {
                "key": _key(index),
                "text": todo.text,
                "project": todo.project_name,
                "state": todo.state,
                "pantaray_note": todo.note,
                "proposal": todo.proposal,
                "undone": [
                    {"reason": completion.reason, "quotes": list(completion.quotes)}
                    for completion in todo.undone
                ],
            }
            for index, todo in enumerate(todos)
        ],
        "evidence": {
            "activity": evidence.activity,
            "records": [
                {
                    "app": record.app_name,
                    "source": record.source,
                    "speaker": record.speaker,
                    "shown_time": record.shown_time,
                    "quote": record.quote,
                }
                for record in evidence.records
            ],
            "external_changes": evidence.external_changes,
            "user_message": evidence.user_message,
        },
    }
    return json.dumps(payload, ensure_ascii=False, indent=1)


async def judge_todo_completions(
    runner: ToolLlmRunner,
    *,
    todos: Sequence[JudgedTodo],
    evidence: CompletionEvidence,
    sink: TokenSink,
) -> tuple[TodoCompletion, ...]:
    """The TODOs the evidence shows are done, each with verified excerpts.

    An upstream failure or an answer outside the schema raises; the caller
    owns that boundary, and no TODO is completed by a failed judge.
    """

    if not todos:
        return ()
    config = prompt_loader.load_config(TODO_COMPLETION_PROMPT_NAME)
    result = await runner.generate_structured(
        sink=sink,
        prompt=config.prompt.format(
            request=build_todo_completion_request(todos, evidence)
        ),
        response_model=_CompletionVerdict,
        system_instruction=config.system_instruction,
        stage=TODO_COMPLETION_PROMPT_NAME,
    )
    return verify_completions(result.parsed.done, todos=todos, evidence=evidence)


def verify_completions(
    claims: Sequence[CompletionClaim],
    *,
    todos: Sequence[JudgedTodo],
    evidence: CompletionEvidence,
) -> tuple[TodoCompletion, ...]:
    """Keep each claim's excerpts found verbatim in the evidence, and the
    claims left with at least one; an unknown or repeated key is dropped.

    Whitespace is ignored on both sides, as the record check does: a screen
    wraps what a person reads as one line. Nothing else is normalized.
    """

    by_key = {_key(index): todo for index, todo in enumerate(todos)}
    haystacks = tuple(
        quote_identity(text)
        for text in (
            evidence.activity or "",
            evidence.external_changes or "",
            evidence.user_message or "",
            *(record.quote for record in evidence.records),
        )
    )
    completions: list[TodoCompletion] = []
    seen: set[TodoId] = set()
    for claim in claims:
        todo = by_key.get(claim.todo)
        if todo is None or todo.todo_id in seen:
            continue
        quotes = tuple(
            quote
            for quote in dict.fromkeys(claim.quotes[:MAX_QUOTES_PER_TODO])
            if (body := quote_identity(quote))
            and any(body in haystack for haystack in haystacks)
        )
        if not quotes or not claim.reason.strip():
            continue
        seen.add(todo.todo_id)
        completions.append(
            TodoCompletion(
                todo_id=todo.todo_id, reason=claim.reason.strip(), quotes=quotes
            )
        )
    return tuple(completions)


def _key(index: int) -> str:
    return f"t{index + 1}"


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + " [truncated]"


__all__ = [
    "MAX_QUOTES_PER_TODO",
    "PROPOSAL_START_MAX_CHARS",
    "TODO_COMPLETION_PROMPT_NAME",
    "CompletionClaim",
    "CompletionEvidence",
    "JudgedTodo",
    "TodoCompletion",
    "build_todo_completion_request",
    "judge_todo_completions",
    "judged_todo",
    "todos_to_judge",
    "verify_completions",
]
