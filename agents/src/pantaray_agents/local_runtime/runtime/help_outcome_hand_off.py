"""Hand the next step a look-back found to the conversation of the item's work.

The code, not the look-back, names the conversation: the due Action, or the one
that accepted or replied to the due suggestion, when it may take the step
(``takes_look_back_turn``). A suggestion nobody took up has none, and a
look-back turn never opens one.

The turn goes through ``submit_action_message`` like any other: it reads that
rule again in the transaction that stores the turn, and a conversation that is
running or waiting for the user's approval refuses it. Its message id names the
conversation and the checkpoint the item was due at, which every run taking
that checkpoint shares, so a run taken again after a crash never sends it
twice. The look-back records its statuses after the send, and an item whose
step could not be sent stays due (``statuses_after_hand_off``).
"""

from __future__ import annotations

import logging
import sqlite3
import uuid
from collections.abc import Iterable
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final, Literal

from pydantic import ValidationError

from pantaray_agents.local_runtime.runtime.action_message_models import (
    ACTION_LOOK_BACK_REQUEST_NOTE,
    ACTION_LOOK_BACK_STEP_NAME,
    ActionMessageSubmissionError,
    ExistingActionTarget,
    ExpectedProcessConflictError,
    LookBackTargetClosedError,
    SubmitActionMessageCommand,
)
from pantaray_agents.local_runtime.runtime.action_messages import (
    submit_action_message,
)
from pantaray_agents.local_runtime.runtime.help_outcomes import (
    ContinuableWork,
    DueOutcome,
    HandedOff,
    NextStepHandOff,
    OutcomeStatus,
)
from pantaray_agents.local_runtime.runtime.look_back_target import (
    takes_look_back_turn,
)
from pantaray_agents.local_runtime.runtime.utc_timestamps import format_utc_iso
from pantaray_agents.local_runtime.storage.migrations import MigrationError
from pantaray_agents.local_runtime.storage.migrations.connection import (
    configure_connection,
)
from pantaray_agents.local_runtime.todos.clock import read_todo_clock
from pantaray_agents.local_runtime.todos.model import LocalDate
from pantaray_agents.schema.agent.action_message import ActionUserMessageInput

logger = logging.getLogger(__name__)

_NAMESPACE: Final = uuid.uuid5(uuid.NAMESPACE_URL, "pantaray:look_back_hand_off:v1")

# The item's conversation: the Action itself, or the one that accepted or
# replied to the suggestion.
_WORK_SQL: Final = """
SELECT COALESCE(
  CASE WHEN :kind = 'action' THEN :item_id END,
  (SELECT action_id FROM agent_actions
   WHERE user_id = :user_id AND suggestion_id = :item_id),
  (SELECT action_id FROM agent_action_steps
   WHERE user_id = :user_id AND source_suggestion_id = :item_id LIMIT 1))
"""
# Design limit: a step not sent brings its item back a day later, so a failure
# that repeats costs one look-back a day; stop retrying when
# MEMORY_OUTCOMES_HAND_OFF logs the same item failing on consecutive days.
_RETRY_AFTER: Final = timedelta(days=1)
_LAST_HAND_OFF_SQL: Final = """
SELECT created_at, user_request_text FROM agent_action_steps
WHERE user_id = ? AND action_id = ? AND step_name = ?
ORDER BY created_at DESC, rowid DESC LIMIT 1
"""

type HandOffResult = Literal[
    "sent", "already_sent", "not_continuable", "busy", "failed"
]


def continuable_work(
    connection: sqlite3.Connection,
    *,
    user_id: str,
    due: Iterable[DueOutcome],
    today: LocalDate,
) -> dict[str, ContinuableWork]:
    """The conversation each due item's next step can go to, by item id."""

    found: dict[str, ContinuableWork] = {}
    for item in due:
        action_id = _work_action_id(connection, user_id=user_id, item=item, today=today)
        if action_id is None:
            continue
        last = connection.execute(
            _LAST_HAND_OFF_SQL, (user_id, action_id, ACTION_LOOK_BACK_STEP_NAME)
        ).fetchone()
        found[item.item_id] = ContinuableWork(
            action_id=action_id,
            last_hand_off=None
            if last is None
            else HandedOff(
                at=str(last[0]),
                message=str(last[1]).removesuffix(
                    f"\n\n{ACTION_LOOK_BACK_REQUEST_NOTE}"
                ),
            ),
        )
    return found


def hand_off_next_step(
    *,
    db_path: Path,
    busy_timeout_ms: int,
    user_id: str,
    item: DueOutcome,
    hand_off: NextStepHandOff,
) -> HandOffResult:
    """Send ``hand_off`` as the next turn of ``item``'s conversation, if it still
    takes one."""

    with closing(sqlite3.connect(db_path)) as connection:
        # The TODO reads take their rows by column name.
        connection.row_factory = sqlite3.Row
        configure_connection(connection, busy_timeout_ms)
        action_id = _work_action_id(
            connection, user_id=user_id, item=item, today=read_todo_clock().today
        )
        if action_id is None:
            return "not_continuable"
        message_id = str(
            uuid.uuid5(_NAMESPACE, f"{action_id}\n{item.item_id}\n{item.due_at}")
        )
        if connection.execute(
            "SELECT 1 FROM agent_action_steps WHERE user_id = ? AND user_message_id = ?",
            (user_id, message_id),
        ).fetchone():
            return "already_sent"
    try:
        submit_action_message(
            SubmitActionMessageCommand(
                user_id=user_id,
                origin="look_back",
                target=ExistingActionTarget(
                    action_id=action_id, expected_process_id=None
                ),
                message=ActionUserMessageInput(
                    message_id=message_id, content=hand_off.message()
                ),
            )
        )
    # Closed or set aside since it was read above.
    except LookBackTargetClosedError:
        return "not_continuable"
    # Running or waiting for the user's approval: the work is not interrupted.
    except ExpectedProcessConflictError:
        return "busy"
    # Its item stays due (statuses_after_hand_off); the look-back ends normally.
    except (
        ValidationError,
        ActionMessageSubmissionError,
        MigrationError,
        sqlite3.Error,
    ) as exc:
        logger.warning("look-back hand-off not sent: error=%s", exc.__class__.__name__)
        return "failed"
    return "sent"


def statuses_after_hand_off(
    statuses: tuple[OutcomeStatus, ...],
    *,
    item: DueOutcome,
    result: HandOffResult,
    now: datetime,
) -> tuple[OutcomeStatus, ...]:
    """The statuses to record once the step was handed on or not: an item whose
    step the work refused for now, or that failed to send, stays open and comes
    due again a day later, so the step is looked at again, not lost."""

    if result not in ("busy", "failed"):
        return statuses
    retry = format_utc_iso(now + _RETRY_AFTER)
    return tuple(
        replace(status, expected_by=retry) if status.item_id == item.item_id else status
        for status in statuses
    )


def _work_action_id(
    connection: sqlite3.Connection,
    *,
    user_id: str,
    item: DueOutcome,
    today: LocalDate,
) -> str | None:
    (action_id,) = connection.execute(
        _WORK_SQL, {"user_id": user_id, "kind": item.kind, "item_id": item.item_id}
    ).fetchone()
    if action_id is None or not takes_look_back_turn(
        connection, user_id=user_id, action_id=str(action_id), today=today
    ):
        return None
    return str(action_id)


__all__ = [
    "HandOffResult",
    "continuable_work",
    "hand_off_next_step",
    "statuses_after_hand_off",
]
