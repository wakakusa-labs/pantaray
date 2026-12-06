"""Send a task's message as a turn of its target conversation, or as the first
turn of a new TODO's conversation when it has none, and count how turns go.

A turn goes through ``submit_action_message`` as an ordinary turn. Its message
id derives from the task, its version and the occurrence, or for an on task
from the event it hands alone (for a new conversation, through the TODO's id,
as every TODO's conversation opens), and is recorded as the task's latest turn
before it is sent, in the transaction that stores the TODO; so a fire repeated
after a crash finds its turn, and one occurrence makes one TODO and one
conversation.
An on task's events leave its inbox once their turn is sent: a crash before
that hands the same event, and so the same turn, again. A task fires only once
its latest turn has ended and been counted, and while its target conversation
is not running or waiting for the user's approval. Three failures in a row
stop the task.
"""

from __future__ import annotations

import logging
import sqlite3
import uuid
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from pydantic import ValidationError

from pantaray_agents.hooks.engine import Fire, FireOutcome
from pantaray_agents.local_runtime.runtime.action_message_models import (
    ActionHookTurn,
    ActionMessageSubmissionError,
    ExistingActionTarget,
    ExpectedProcessConflictError,
    HookTurnWithdrawnError,
    NewActionTarget,
    SubmitActionMessageCommand,
)
from pantaray_agents.local_runtime.runtime.action_message_process_disposition import (
    classify_action_process_disposition_in_connection,
)
from pantaray_agents.local_runtime.runtime.action_messages import (
    submit_action_message,
)
from pantaray_agents.local_runtime.runtime.utc_timestamps import now_utc_iso
from pantaray_agents.local_runtime.storage.migrations.connection import (
    configure_connection,
)
from pantaray_agents.local_runtime.storage.transactions import immediate_transaction
from pantaray_agents.local_runtime.todos import core
from pantaray_agents.local_runtime.todos.conversation import (
    resolve_todo_conversations,
    todo_message_id,
)
from pantaray_agents.local_runtime.todos.db import read_todo_row
from pantaray_agents.local_runtime.todos.model import (
    ActionConversation,
    HookOrigin,
    SuggestionConversation,
    Todo,
)
from pantaray_agents.local_runtime.todos.pickup import todo_handoff
from pantaray_agents.local_runtime.todos.writes import insert_todo
from pantaray_agents.local_runtime.tooling.repository.workspace_settings import (
    list_workspace_settings,
)
from pantaray_agents.schema.agent.action_message import (
    ActionUserMessageInput,
    TodoHandoffInput,
)

from .controls import (
    NewConversation,
    RunState,
    StoppedReason,
    TaskRow,
    TodoTarget,
    TurnResult,
)
from .inbox import consume_in_connection

logger = logging.getLogger(__name__)

# Failures in a row that stop a task, so it does not keep failing unseen.
TASK_FAILURE_LIMIT: Final = 3
# A task deleted since its row was read.
_NO_RUN: Final = RunState(
    last_message_id=None, last_result=None, failure_count=0, stopped_reason=None
)
_NAMESPACE: Final = uuid.uuid5(uuid.NAMESPACE_URL, "pantaray:hook_turn_message:v1")
_TODO_NAMESPACE: Final = uuid.uuid5(uuid.NAMESPACE_URL, "pantaray:hook_todo:v1")
# A run's terminal status, as a turn result.
_ENDED: Final[dict[str, TurnResult]] = {
    "completed": "completed",
    "failed": "failed",
    "canceled": "canceled",
}


def _connect(db_path: Path, busy_timeout_ms: int) -> closing[sqlite3.Connection]:
    connection = sqlite3.connect(db_path)
    # The Action process classifier reads its rows by column name.
    connection.row_factory = sqlite3.Row
    configure_connection(connection, busy_timeout_ms)
    return closing(connection)


@dataclass(frozen=True, slots=True)
class _OpenSuggestion:
    """Open the conversation of a TODO's Suggestion, with no reply from the user."""

    suggestion_id: str


@dataclass(frozen=True, slots=True)
class _Send:
    """Send the turn to this conversation, open this TODO's, or open the
    conversation of this Suggestion."""

    target: str | Todo | _OpenSuggestion


def fire_task(
    fire: Fire,
    task: TaskRow,
    *,
    db_path: Path,
    busy_timeout_ms: int,
    user_id: str,
) -> FireOutcome:
    hook_id = task.task.hook_id
    handed = fire.events[-1] if fire.events else None
    # An event's turn is the event's, whatever version hands it: a retry after
    # the task was replaced finds the turn sent before.
    key = (
        f"{hook_id}\n{task.version}\n{fire.occurrence.isoformat()}"
        if handed is None
        else f"{hook_id}\nevent:{handed.delivery_id}"
    )
    consumed = (*fire.superseded, *(event.delivery_id for event in fire.events))
    target: str | Todo | TodoTarget
    if isinstance(task.target, str | TodoTarget):
        target, message_id = task.target, str(uuid.uuid5(_NAMESPACE, key))
    else:
        # Only a conversation's task starts a new conversation on each fire.
        assert task.origin_action_id is not None
        target = _new_todo(
            task.target,
            todo_id=str(uuid.uuid5(_TODO_NAMESPACE, key)),
            origin_action_id=task.origin_action_id,
        )
        message_id = todo_message_id(target.todo_id)
    with _connect(db_path, busy_timeout_ms) as connection:
        with immediate_transaction(connection):
            claim = _claim_turn(
                connection,
                user_id=user_id,
                hook_id=hook_id,
                version=task.version,
                target=target,
                message_id=message_id,
            )
            if claim in ("sent", "dropped"):
                consume_in_connection(
                    connection, hook_id=hook_id, delivery_ids=consumed
                )
    if claim == "wait":
        return "retry"
    if isinstance(claim, _Send):
        try:
            submit_action_message(
                SubmitActionMessageCommand(
                    user_id=user_id,
                    origin="hook",
                    hook_turn=ActionHookTurn(hook_id=hook_id, version=task.version),
                    target=_action_target(claim.target),
                    message=ActionUserMessageInput(
                        message_id=message_id,
                        # Oldest first by when each happened: the inbox holds
                        # them as written, newest first from some services.
                        content=task.task.text(
                            tuple(
                                event.payload
                                for event in sorted(
                                    fire.events, key=lambda event: event.occurred_at
                                )
                            )
                        ),
                        todo_handoff=None
                        if not isinstance(claim.target, Todo)
                        else _handoff(
                            claim.target,
                            db_path=db_path,
                            busy_timeout_ms=busy_timeout_ms,
                            user_id=user_id,
                        ),
                    ),
                )
            )
        # Started by the user since the claim: wait for it.
        except ExpectedProcessConflictError:
            return "retry"
        # Switched off, changed or deleted since the claim: this occurrence is
        # not sent, and that is no failure of the task.
        except HookTurnWithdrawnError:
            pass
        except (ValidationError, ActionMessageSubmissionError, sqlite3.Error) as exc:
            logger.warning(
                "task turn not started: hook=%s error=%s",
                hook_id,
                type(exc).__name__,
            )
            _record_result(
                db_path,
                busy_timeout_ms,
                user_id=user_id,
                hook_id=hook_id,
                result="not_started",
            )
            return "retry"
        with _connect(db_path, busy_timeout_ms) as connection, connection:
            consume_in_connection(connection, hook_id=hook_id, delivery_ids=consumed)
    return "done"


def _claim_turn(
    connection: sqlite3.Connection,
    *,
    user_id: str,
    hook_id: str,
    version: int,
    target: str | Todo | TodoTarget,
    message_id: str,
) -> Literal["wait", "sent", "dropped"] | _Send:
    """Make ``message_id`` the task's latest turn, once the one before it has
    ended and been counted, while the task is still on and the version read;
    in the caller's immediate transaction.

    The turn is recorded before it is sent, so a crash after the send finds
    it on the next fire. The task is read again here because the tick read it
    earlier: a task stopped or deleted with its conversation since must not
    send a turn, least of all to a new conversation. A new conversation's
    TODO is stored here, with the turn that opens it.
    """

    # The target's reference keeps that conversation while the task of this
    # version exists: deleting it deletes the task, so a lost target never
    # turns into a new conversation.
    if (
        connection.execute(
            """SELECT 1 FROM user_hooks
               WHERE user_id = ? AND hook_id = ? AND version = ? AND enabled = 1""",
            (user_id, hook_id, version),
        ).fetchone()
        is None
    ):
        return "wait"
    conversation, unresolved = _settle_in_connection(
        connection, user_id=user_id, hook_id=hook_id
    )
    if conversation.stopped_reason is not None or unresolved:
        return "wait"
    if _turn_of_message(connection, user_id=user_id, message_id=message_id) is not None:
        return "sent"
    send: str | Todo | _OpenSuggestion = (
        _todo_conversation(connection, user_id=user_id, todo_id=target.todo_id)
        if isinstance(target, TodoTarget)
        else target
    )
    if isinstance(send, str):
        if _is_busy(connection, user_id=user_id, action_id=send):
            return "wait"
    elif isinstance(send, Todo):
        stored = read_todo_row(connection, user_id=user_id, todo_id=send.todo_id)
        if stored is None:
            # No start date: the TODO pickup never opens it, only this turn does.
            insert_todo(connection, user_id=user_id, todo=send, client_todo_id=None)
        elif stored.deletion is not None or stored.deletion_request is not None:
            # Deleted after a send that failed: the user dropped this occurrence.
            return "dropped"
        send = stored or send
    connection.execute(
        """UPDATE user_hooks SET last_message_id = ?, last_result = NULL
           WHERE user_id = ? AND hook_id = ?""",
        (message_id, user_id, hook_id),
    )
    return _Send(target=send)


def _todo_conversation(
    connection: sqlite3.Connection, *, user_id: str, todo_id: str
) -> str | _OpenSuggestion:
    """Where a TODO's task sends its turn: the TODO's conversation, or its
    Suggestion's to open. Its TODO is not deleted (deleting one deletes its
    tasks), and a Suggestion goes only with a deleted TODO's conversation."""

    todo = read_todo_row(connection, user_id=user_id, todo_id=todo_id)
    assert todo is not None
    conversation = resolve_todo_conversations(
        connection, user_id=user_id, todos=[todo]
    )[todo_id]
    if isinstance(conversation, ActionConversation):
        return conversation.action_id
    assert isinstance(conversation, SuggestionConversation)
    return _OpenSuggestion(suggestion_id=conversation.suggestion_id)


def _action_target(
    target: str | Todo | _OpenSuggestion,
) -> ExistingActionTarget | NewActionTarget:
    if isinstance(target, str):
        return ExistingActionTarget(action_id=target, expected_process_id=None)
    if isinstance(target, _OpenSuggestion):
        # Opened as the user's reply would open it; the turn is the task's.
        return NewActionTarget(reply_to_suggestion_id=target.suggestion_id)
    return NewActionTarget()


def _new_todo(new: NewConversation, *, todo_id: str, origin_action_id: str) -> Todo:
    created = core.create_todo(
        todo_id=todo_id,
        text=new.title,
        author="ai",
        origin=HookOrigin(origin_action_id=origin_action_id),
        project_id=new.project_id,
        organization_id=new.organization_id,
        starts_on=None,
        due=None,
        now=now_utc_iso(),
    )
    assert isinstance(created, Todo)  # The writer checks the title the same way.
    return created


def _handoff(
    todo: Todo, *, db_path: Path, busy_timeout_ms: int, user_id: str
) -> TodoHandoffInput:
    return todo_handoff(
        todo,
        list_workspace_settings(
            db_path=db_path, busy_timeout_ms=busy_timeout_ms, user_id=user_id
        ),
    )


def record_turn_results(connection: sqlite3.Connection, *, user_id: str) -> None:
    """Count each task's latest turn once it has ended."""

    for (hook_id,) in connection.execute(
        """SELECT hook_id FROM user_hooks
           WHERE user_id = ? AND last_message_id IS NOT NULL
             AND last_result IS NULL""",
        (user_id,),
    ).fetchall():
        with immediate_transaction(connection):
            _settle_in_connection(connection, user_id=user_id, hook_id=str(hook_id))


def _settle_in_connection(
    connection: sqlite3.Connection, *, user_id: str, hook_id: str
) -> tuple[RunState, bool]:
    """The task's state once its latest turn, if it ended, is counted
    (exactly once); and whether that turn is still unresolved.

    A latest turn with no message was never sent: a crash came before the
    send, or the send was refused and counted then.
    """

    conversation = _conversation(connection, user_id=user_id, hook_id=hook_id)
    if conversation.last_message_id is None or conversation.last_result is not None:
        return conversation, False
    status = _turn_of_message(
        connection, user_id=user_id, message_id=conversation.last_message_id
    )
    if status is None:
        return conversation, False
    result = _ENDED.get(status)
    if result is None:
        return _conversation(connection, user_id=user_id, hook_id=hook_id), True
    _record_in_connection(connection, user_id=user_id, hook_id=hook_id, result=result)
    return _conversation(connection, user_id=user_id, hook_id=hook_id), False


def _record_result(
    db_path: Path,
    busy_timeout_ms: int,
    *,
    user_id: str,
    hook_id: str,
    result: TurnResult,
) -> None:
    with _connect(db_path, busy_timeout_ms) as connection, connection:
        _record_in_connection(
            connection, user_id=user_id, hook_id=hook_id, result=result
        )


def _failures_after(failure_count: int, result: TurnResult) -> int:
    """A success clears the failures; a turn the user canceled leaves them."""

    if result == "completed":
        return 0
    if result == "canceled":
        return failure_count
    return failure_count + 1


def _record_in_connection(
    connection: sqlite3.Connection, *, user_id: str, hook_id: str, result: TurnResult
) -> None:
    row = connection.execute(
        "SELECT failure_count FROM user_hooks WHERE user_id = ? AND hook_id = ?",
        (user_id, hook_id),
    ).fetchone()
    # Deleted since: nothing is left to count on.
    if row is None:
        return
    failure_count = _failures_after(int(row[0]), result)
    reason: StoppedReason | None = None
    if failure_count >= TASK_FAILURE_LIMIT:
        reason = "start_failed" if result == "not_started" else "turn_failed"
        logger.warning(
            "task stopped after %d failures: hook=%s reason=%s",
            failure_count,
            hook_id,
            reason,
        )
    connection.execute(
        """UPDATE user_hooks SET last_result = ?, failure_count = ?,
             stopped_reason = ? WHERE user_id = ? AND hook_id = ?""",
        (result, failure_count, reason, user_id, hook_id),
    )


def _conversation(
    connection: sqlite3.Connection, *, user_id: str, hook_id: str
) -> RunState:
    row = connection.execute(
        """SELECT last_message_id, last_result, failure_count, stopped_reason
           FROM user_hooks WHERE user_id = ? AND hook_id = ?""",
        (user_id, hook_id),
    ).fetchone()
    if row is None:
        return _NO_RUN
    return RunState(
        last_message_id=row[0],
        last_result=row[1],
        failure_count=int(row[2]),
        stopped_reason=row[3],
    )


def _turn_of_message(
    connection: sqlite3.Connection, *, user_id: str, message_id: str
) -> str | None:
    """The status of the run a message started; None when it was never sent."""

    row = connection.execute(
        """SELECT turn.status FROM agent_action_steps AS step
           JOIN processes AS turn
             ON turn.user_id = step.user_id
            AND turn.process_id = step.adopted_process_id
           WHERE step.user_id = ? AND step.user_message_id = ? LIMIT 1""",
        (user_id, message_id),
    ).fetchone()
    return None if row is None else str(row[0])


def _is_busy(connection: sqlite3.Connection, *, user_id: str, action_id: str) -> bool:
    """Whether a run of the Action is queued, running or waiting for approval."""

    return (
        classify_action_process_disposition_in_connection(
            connection=connection,
            user_id=user_id,
            action_id=action_id,
            expected_process_id=None,
        ).disposition
        == "stale"
    )
