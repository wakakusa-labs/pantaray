"""Prepare Suggestion deliveries with their existing TODO and process state."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from pydantic import ValidationError

from pantaray_agents import todo_ux_feature
from pantaray_agents.local_runtime.todos.clock import read_todo_clock
from pantaray_agents.local_runtime.todos.core import Rejected
from pantaray_agents.local_runtime.todos.model import Todo
from pantaray_agents.local_runtime.todos.writes import build_suggestion_todo
from pantaray_agents.repositories.runtime_ports import OtherGoalSuggestion
from pantaray_agents.schema.agent.suggestion import (
    SUGGESTION_ARTIFACTS_ADAPTER,
    SuggestionAgentResponse,
    SuggestionTodoAppend,
)

from .shared import encode_json_column


@dataclass(frozen=True, slots=True)
class PreparedSuggestion:
    suggestion: SuggestionAgentResponse
    artifacts: list[str]
    todo: Todo | None
    append: SuggestionTodoAppend | None


def prepare_suggestion(suggestion: SuggestionAgentResponse) -> PreparedSuggestion | str:
    """What saving the Suggestion writes beside its row, or why it cannot be saved."""

    # The model does not revalidate on mutation, and a stored invalid list
    # would make every later read of the row fail.
    try:
        artifacts = SUGGESTION_ARTIFACTS_ADAPTER.validate_python(suggestion.artifacts)
    except ValidationError:
        return "artifacts must be valid artifact paths"
    # Every shown Suggestion is a TODO, or part of the open TODO it continues,
    # while the TODO list is on; off, the Suggestion is saved as it was before
    # the TODO list.
    if not (todo_ux_feature.TODO_UX_ENABLED and suggestion.shown):
        return PreparedSuggestion(suggestion, artifacts, None, None)
    if suggestion.todo is None:
        return "a shown Suggestion needs its TODO"
    if isinstance(suggestion.todo, SuggestionTodoAppend):
        return PreparedSuggestion(suggestion, artifacts, None, suggestion.todo)
    todo = build_suggestion_todo(
        suggestion_id=str(suggestion.suggestion_id),
        todo=suggestion.todo,
        clock=read_todo_clock(),
    )
    if isinstance(todo, Rejected):
        return f"the Suggestion's TODO is {todo.reason}"
    return PreparedSuggestion(suggestion, artifacts, todo, None)


def deliver_suggestion(
    connection: sqlite3.Connection, *, other: OtherGoalSuggestion, now: str
) -> None:
    """Record the lens that found the goal, where the recent-Suggestion history
    reads it, and the finished process the relay delivers it by and the help
    look-back dates it by."""

    suggestion_id = str(other.suggestion.suggestion_id)
    connection.execute(
        """
        INSERT INTO agent_suggestion_run_steps(
            suggestion_id, step_number, step_kind, status, tool_output_json,
            created_at
        ) VALUES (?, 1, 'llm', 'success', ?, ?)
        """,
        (suggestion_id, encode_json_column({"selected_lens": other.lens}), now),
    )
    connection.execute(
        """
        INSERT INTO processes(
            process_id, user_id, kind, status, suggestion_id, started_at,
            updated_at, completed_at, heartbeat_at, next_event_seq
        ) VALUES (?, ?, 'suggestion', 'success', ?, ?, ?, ?, ?, 1)
        """,
        (
            other.process_id,
            str(other.suggestion.user_id),
            suggestion_id,
            now,
            now,
            now,
            now,
        ),
    )
