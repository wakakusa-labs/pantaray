from __future__ import annotations

import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import timedelta

from pydantic import ValidationError

from pantaray_agents import todo_ux_feature
from pantaray_agents.local_runtime.hooks.events import SuggestionDismissed
from pantaray_agents.local_runtime.hooks.inbox import record_event
from pantaray_agents.local_runtime.hooks.tasks import stored_task
from pantaray_agents.local_runtime.hooks.todo_tasks import (
    save_todo_task_in_connection,
    todo_task_id,
)
from pantaray_agents.local_runtime.memory_catalog.domain_registration import (
    register_inline_domain_memory,
)
from pantaray_agents.local_runtime.runtime.utc_timestamps import (
    format_utc_iso,
    now_utc_iso,
    utc_now,
)
from pantaray_agents.local_runtime.runtime.welcome_suggestion import (
    WELCOME_SUGGESTION_PROMPT_NAME,
)
from pantaray_agents.local_runtime.storage.transactions import (
    immediate_transaction,
)
from pantaray_agents.local_runtime.todos.clock import read_todo_clock
from pantaray_agents.local_runtime.todos.core import Rejected
from pantaray_agents.local_runtime.todos.model import Todo
from pantaray_agents.local_runtime.todos.suggestion_appends import (
    append_suggestion_to_todo,
)
from pantaray_agents.local_runtime.todos.writes import (
    build_suggestion_todo,
    insert_suggestion_todo,
)
from pantaray_agents.repositories.runtime_ports import (
    ActivityRepositoryPort,
    OtherGoalSuggestion,
    PatchRunStepKind,
    PatchRunStepStatus,
    SuggestionRepositoryPort,
)
from pantaray_agents.schema.agent.base import JSONValue
from pantaray_agents.schema.agent.suggestion import (
    SUGGESTION_ARTIFACTS_ADAPTER,
    SuggestionAgentResponse,
    SuggestionTodo,
    SuggestionTodoAppend,
)
from pantaray_agents.schema.repositories.repository import DBRow, RepositoryResult
from pantaray_agents.suggestion_reactions import (
    normalize_public_suggestion_reaction_for_write,
)
from pantaray_agents.utils.timestamps import parse_iso_z

from .recent_suggestion_history import load_recent_suggestion_history
from .shared import build_audit_timestamps, encode_json_column
from .suggestion_termination import LocalSuggestionTerminationMixin

MESSAGE_ONLY_INTERACTION_CONTRACT = "message_only"


def _normalize_interaction_contract(value: object) -> str | None:
    normalized = str(value or "").strip().lower()
    return normalized or None


class LocalSuggestionRepository(
    LocalSuggestionTerminationMixin,
    SuggestionRepositoryPort,
):
    def __init__(
        self,
        *,
        db_path: str,
        busy_timeout_ms: int,
        activity_repository: ActivityRepositoryPort,
    ) -> None:
        super().__init__(db_path=db_path, busy_timeout_ms=busy_timeout_ms)
        self._activity_repository = activity_repository

    async def create_processing_suggestion_row(
        self,
        *,
        user_id: str,
        suggestion_id: str,
        created_at: str | None = None,
    ) -> RepositoryResult[DBRow]:
        row_created_at, row_updated_at = build_audit_timestamps(created_at=created_at)
        with self._connect() as connection:
            with immediate_transaction(connection):
                connection.execute(
                    """
                    INSERT INTO agent_suggestions(
                        suggestion_id,
                        user_id,
                        status,
                        answer,
                        thinking,
                        suggestion_summary,
                        target_context_json,
                        error,
                        prompt_text,
                        response_text,
                        prompt_name,
                        prompt_version,
                        has_suggestion,
                        interaction_contract,
                        action_request_payload,
                        created_at,
                        updated_at
                    ) VALUES (?, ?, 'processing', NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, ?, ?)
                    ON CONFLICT(suggestion_id) DO NOTHING
                    """,
                    (suggestion_id, user_id, row_created_at, row_updated_at),
                )
            row = connection.execute(
                """
                SELECT *
                FROM agent_suggestions
                WHERE user_id = ? AND suggestion_id = ?
                LIMIT 1
                """,
                (user_id, suggestion_id),
            ).fetchone()
        if row is None:
            return RepositoryResult(error="suggestion row not found after create")
        return await self.get_suggestion(user_id=user_id, suggestion_id=suggestion_id)

    async def save_suggestion(
        self,
        suggestion: SuggestionAgentResponse,
        prompt_name: str,
        prompt_version: str,
        prompt_text: str | None = None,
        response_text: str | None = None,
        request_images_count: int = 0,
        used_images_count: int = 0,
        on_committed: Callable[[], None] | None = None,
        others: Sequence[OtherGoalSuggestion] = (),
    ) -> RepositoryResult[DBRow]:
        """``on_committed`` runs once the row is committed, before it is read back.

        A shown Suggestion is saved together with its TODO, or added to the
        open TODO whose work it continues, or not at all. The other goals its
        generation made are created and delivered in the same transaction, so a
        retry finds either all of them or none.

        Raises:
            TodoNotOpenError: the TODO it continues was checked or deleted
                during its run.
        """
        prepared: list[_Prepared] = []
        for each in (suggestion, *(other.suggestion for other in others)):
            result = _prepare(each)
            if isinstance(result, str):
                return RepositoryResult(error=result)
            prepared.append(result)
        own, *rest = prepared
        now = now_utc_iso()
        common = (prompt_name, prompt_version, prompt_text)
        with self._connect() as connection:
            with immediate_transaction(connection):
                saved = _write(
                    connection,
                    own,
                    common=common,
                    response_text=response_text,
                    images=(request_images_count, used_images_count),
                    now=now,
                )
                # A save replayed after the row finished writes none of them again.
                for item, other in zip(rest, others, strict=True) if saved else ():
                    connection.execute(
                        """
                        INSERT INTO agent_suggestions(
                            suggestion_id, user_id, status, created_at, updated_at
                        ) VALUES (?, ?, 'processing', ?, ?)
                        ON CONFLICT(suggestion_id) DO NOTHING
                        """,
                        (
                            item.suggestion.suggestion_id,
                            item.suggestion.user_id,
                            now,
                            now,
                        ),
                    )
                    if _write(
                        connection,
                        item,
                        common=common,
                        response_text=other.response_text,
                        images=(0, 0),
                        now=now,
                    ):
                        _deliver(connection, other=other, now=now)
        if saved and on_committed is not None:
            on_committed()
        return await self.get_suggestion(
            user_id=str(suggestion.user_id),
            suggestion_id=str(suggestion.suggestion_id),
        )

    async def save_suggestion_run_step(
        self,
        *,
        suggestion_id: str,
        step_number: int,
        step_kind: PatchRunStepKind,
        status: PatchRunStepStatus,
        llm_prompt_text: str | None = None,
        llm_response_text: str | None = None,
        tool_name: str | None = None,
        tool_call_envelope: JSONValue = None,
        tool_output: JSONValue = None,
        error_code: str | None = None,
        error_message: str | None = None,
        created_at: str | None = None,
    ) -> RepositoryResult[DBRow]:
        row_created_at, _ = build_audit_timestamps(created_at=created_at)
        with self._connect() as connection:
            with connection:
                connection.execute(
                    """
                    INSERT INTO agent_suggestion_run_steps(
                        suggestion_id,
                        step_number,
                        step_kind,
                        status,
                        llm_prompt_text,
                        llm_response_text,
                        tool_name,
                        tool_input_json,
                        tool_output_json,
                        error_code,
                        error_message,
                        created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(suggestion_id, step_number) DO UPDATE SET
                        step_kind = excluded.step_kind,
                        status = excluded.status,
                        llm_prompt_text = excluded.llm_prompt_text,
                        llm_response_text = excluded.llm_response_text,
                        tool_name = excluded.tool_name,
                        tool_input_json = excluded.tool_input_json,
                        tool_output_json = excluded.tool_output_json,
                        error_code = excluded.error_code,
                        error_message = excluded.error_message
                    """,
                    (
                        suggestion_id,
                        step_number,
                        step_kind,
                        status,
                        llm_prompt_text,
                        llm_response_text,
                        tool_name,
                        encode_json_column(tool_call_envelope),
                        encode_json_column(tool_output),
                        error_code,
                        error_message,
                        row_created_at,
                    ),
                )
                row = connection.execute(
                    """
                    SELECT *
                    FROM agent_suggestion_run_steps
                    WHERE suggestion_id = ? AND step_number = ?
                    """,
                    (suggestion_id, step_number),
                ).fetchone()
        if row is None:
            return RepositoryResult(error="suggestion run step not found")
        return RepositoryResult(data=dict(row))

    async def get_recent_suggestions(
        self,
        user_id: str,
        days: int = 7,
        limit: int = 20,
    ) -> RepositoryResult[list[DBRow]]:
        cutoff_iso = format_utc_iso(utc_now() - timedelta(days=days))
        with self._connect() as connection:
            history = load_recent_suggestion_history(
                connection,
                user_id=user_id,
                excluded_prompt_name=WELCOME_SUGGESTION_PROMPT_NAME,
                cutoff_iso=cutoff_iso,
                limit=limit,
            )
        return RepositoryResult(data=history)

    async def get_recent_activity_descriptions(
        self,
        user_id: str,
        limit: int = 3,
    ) -> RepositoryResult[list[DBRow]]:
        result = await self._activity_repository.get_recent_activity_logs(
            user_id=user_id,
            limit=limit,
        )
        return result

    async def mark_user_reaction(
        self,
        *,
        user_id: str,
        suggestion_id: str,
        user_reaction: str,
        action_status: str | None = None,
        action_failure_code: str | None = None,
        update_action_failure_code: bool = False,
        accepted_at: str | None = None,
        rejected_at: str | None = None,
        dismiss_reason: str | None = None,
    ) -> RepositoryResult[DBRow]:
        try:
            stored_user_reaction = normalize_public_suggestion_reaction_for_write(
                user_reaction
            )
        except ValueError:
            return RepositoryResult(error="user_reaction must be accepted or dismiss")
        update_columns: list[str] = ["user_reaction = ?", "updated_at = ?"]
        params: list[object] = [stored_user_reaction, now_utc_iso()]
        if stored_user_reaction == "accepted":
            update_columns.extend(["accepted_at = ?", "rejected_at = NULL"])
            params.append(accepted_at or now_utc_iso())
        elif stored_user_reaction == "rejected":
            update_columns.extend(
                ["rejected_at = ?", "accepted_at = NULL", "dismiss_reason = ?"]
            )
            params.extend([rejected_at or now_utc_iso(), dismiss_reason])
        if action_status is not None:
            update_columns.append("action_status = ?")
            params.append(action_status)
        if update_action_failure_code:
            update_columns.append("action_failure_code = ?")
            params.append(action_failure_code)
        with self._connect() as connection:
            with connection:
                mutation_guard = _reject_message_only_action_lane_mutation(
                    connection=connection,
                    user_id=user_id,
                    suggestion_id=suggestion_id,
                    operation_name="mark_user_reaction",
                )
                if mutation_guard is not None:
                    return RepositoryResult(error=mutation_guard)
                updated = connection.execute(
                    f"""
                    UPDATE agent_suggestions
                    SET {", ".join(update_columns)}
                    WHERE user_id = ? AND suggestion_id = ?
                    RETURNING rejected_at
                    """,
                    (*params, user_id, suggestion_id),
                ).fetchone()
                if updated is not None and stored_user_reaction == "rejected":
                    record_event(
                        connection,
                        user_id=user_id,
                        event=SuggestionDismissed(suggestion_id=suggestion_id),
                        occurred_at=str(updated[0]),
                    )
        return await self.get_suggestion(user_id=user_id, suggestion_id=suggestion_id)

    async def update_action_status(
        self,
        *,
        user_id: str,
        suggestion_id: str,
        action_status: str,
        action_failure_code: str | None = None,
        update_action_failure_code: bool = False,
    ) -> RepositoryResult[DBRow]:
        update_columns: list[str] = ["action_status = ?", "updated_at = ?"]
        params: list[object] = [action_status, now_utc_iso()]
        if update_action_failure_code:
            update_columns.append("action_failure_code = ?")
            params.append(action_failure_code)
        with self._connect() as connection:
            with connection:
                mutation_guard = _reject_message_only_action_lane_mutation(
                    connection=connection,
                    user_id=user_id,
                    suggestion_id=suggestion_id,
                    operation_name="update_action_status",
                )
                if mutation_guard is not None:
                    return RepositoryResult(error=mutation_guard)
                connection.execute(
                    f"""
                    UPDATE agent_suggestions
                    SET {", ".join(update_columns)}
                    WHERE user_id = ? AND suggestion_id = ?
                    """,
                    (*params, user_id, suggestion_id),
                )
        return await self.get_suggestion(user_id=user_id, suggestion_id=suggestion_id)


@dataclass(frozen=True, slots=True)
class _Prepared:
    suggestion: SuggestionAgentResponse
    artifacts: list[str]
    todo: Todo | None
    append: SuggestionTodoAppend | None


def _prepare(suggestion: SuggestionAgentResponse) -> _Prepared | str:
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
        return _Prepared(suggestion, artifacts, None, None)
    if suggestion.todo is None:
        return "a shown Suggestion needs its TODO"
    if isinstance(suggestion.todo, SuggestionTodoAppend):
        return _Prepared(suggestion, artifacts, None, suggestion.todo)
    todo = build_suggestion_todo(
        suggestion_id=str(suggestion.suggestion_id),
        todo=suggestion.todo,
        clock=read_todo_clock(),
    )
    if isinstance(todo, Rejected):
        return f"the Suggestion's TODO is {todo.reason}"
    return _Prepared(suggestion, artifacts, todo, None)


def _write(
    connection: sqlite3.Connection,
    item: _Prepared,
    *,
    common: tuple[str, str, str | None],
    response_text: str | None,
    images: tuple[int, int],
    now: str,
) -> bool:
    """Finish the processing row with its TODO; False when it had finished."""

    suggestion = item.suggestion
    prompt_name, prompt_version, prompt_text = common
    error_payload = (
        suggestion.error.model_dump() if suggestion.error is not None else None
    )
    updated = connection.execute(
        """
        UPDATE agent_suggestions
        SET status = ?,
            answer = ?,
            thinking = ?,
            suggestion_summary = ?,
            target_context_json = ?,
            artifacts_json = ?,
            error = ?,
            prompt_text = ?,
            response_text = ?,
            prompt_name = ?,
            prompt_version = ?,
            has_suggestion = ?,
            request_images_count = ?,
            used_images_count = ?,
            interaction_contract = ?,
            updated_at = ?
        WHERE user_id = ? AND suggestion_id = ? AND status = 'processing'
        """,
        (
            str(suggestion.status),
            suggestion.answer,
            suggestion.thinking,
            suggestion.suggestion_summary,
            encode_json_column(
                suggestion.target_context.model_dump()
                if suggestion.target_context is not None
                else None
            ),
            encode_json_column(item.artifacts),
            encode_json_column(error_payload),
            prompt_text,
            response_text,
            prompt_name,
            prompt_version,
            1 if suggestion.has_suggestion else 0,
            *images,
            suggestion.interaction_contract,
            now,
            suggestion.user_id,
            suggestion.suggestion_id,
        ),
    )
    if str(suggestion.status) == "success" and suggestion.answer:
        register_inline_domain_memory(
            connection=connection,
            user_id=str(suggestion.user_id),
            source="suggestion",
            source_record_id=str(suggestion.suggestion_id),
            content=suggestion.answer,
        )
    if updated.rowcount != 1:
        return False
    if item.append is not None:
        append_suggestion_to_todo(
            connection,
            user_id=str(suggestion.user_id),
            todo_id=item.append.todo_id,
            suggestion_id=str(suggestion.suggestion_id),
            notify=item.append.notify,
            now=now,
        )
    if item.todo is not None:
        target = suggestion.target_context
        insert_suggestion_todo(
            connection,
            user_id=str(suggestion.user_id),
            todo=item.todo,
            project_name=None if target is None else target.project_name,
        )
        assert isinstance(suggestion.todo, SuggestionTodo)  # As _prepare built it.
        for index, followup in enumerate(suggestion.todo.followups):
            hook_id = todo_task_id(item.todo.todo_id, index)
            # One whose end passed while the Suggestion was made never runs,
            # so it is left out ("ended").
            save_todo_task_in_connection(
                connection,
                user_id=str(suggestion.user_id),
                todo_id=item.todo.todo_id,
                task=stored_task(
                    hook_id, followup.trigger_json, followup.until, followup.message
                ),
                now=parse_iso_z(now),
            )
    return True


def _deliver(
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


def _reject_message_only_action_lane_mutation(
    *,
    connection: sqlite3.Connection,
    user_id: str,
    suggestion_id: str,
    operation_name: str,
) -> str | None:
    row = connection.execute(
        """
        SELECT interaction_contract
        FROM agent_suggestions
        WHERE user_id = ? AND suggestion_id = ?
        LIMIT 1
        """,
        (user_id, suggestion_id),
    ).fetchone()
    if row is None:
        return "Suggestion not found"
    interaction_contract = _normalize_interaction_contract(row["interaction_contract"])
    if interaction_contract == MESSAGE_ONLY_INTERACTION_CONTRACT:
        return f"{operation_name} is not allowed for message_only suggestions"
    return None
