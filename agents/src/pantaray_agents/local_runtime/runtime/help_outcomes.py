"""Which delivered suggestions and Actions a Memory update looks back on.

An item is looked back on by how the user's and the environment's state changed
since its delivery -- never by the buttons pressed on it -- until a look-back
settles it. While it is open it is due at checkpoints after its delivery, and
from the time its outcome should become known by. A run takes the checkpoints
that fell since the last Memory run whose look-back ended and up to its own
enqueue, and only the latest one per item: a checkpoint skipped while nothing
ran is not looked back on afterward, and one a run stopped before its
look-back ended is taken again by the next. A passed time stays due in every run until a
look-back records the item again, so an item left out by the cap, or by a
look-back that failed, comes back in the next run.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from pantaray_agents.local_runtime.runtime.action_message_models import (
    ACTION_LOOK_BACK_REQUEST_NOTE,
)
from pantaray_agents.local_runtime.runtime.action_suggestion_reply import (
    action_request_text_sql,
)
from pantaray_agents.local_runtime.runtime.job_types import MEMORY_PROCESS_KIND
from pantaray_agents.local_runtime.runtime.memory_update_progress import (
    MEMORY_OUTCOMES_LOOKED_BACK_EVENT,
)
from pantaray_agents.local_runtime.runtime.utc_timestamps import (
    format_utc_iso,
    parse_utc_iso,
)

# Days after delivery at which an open item's outcome is looked back on.
OUTCOME_CHECKPOINT_DAYS = (1, 7, 30)
# Days. After the last checkpoint an open item is looked back on this often, so
# an outcome that takes months gains each new reaction as it comes without the
# look-back re-reading unchanged records every few days; the time its outcome
# should become known by brings it back on that day as well.
OUTCOME_RECHECK_DAYS = 30
# Design limit: one run looks back on at most this many, earliest due first, so
# the look-back stays a bounded part of the update. A Memory update runs about
# hourly, and in replays at most nine items came due in just under three hours.
# An item beyond the cap, or in a look-back that failed (logged), is not looked
# back on at that checkpoint; one due by its passed expected time comes back in
# the next run. Raise the cap when runs regularly have more due than this, and
# carry failed items over when MEMORY_OUTCOMES_LOOK_BACK_FAILED recurs.
MAX_OUTCOMES_PER_RUN = 10

type DueKind = Literal["suggestion", "action"]


@dataclass(frozen=True, slots=True)
class DueOutcome:
    """One open suggestion or Action at a moment it is due."""

    kind: DueKind
    # The suggestion_id or the action_id.
    item_id: str
    delivered_at: str
    # What it was meant to change: a suggestion's summary, with the signs it
    # named in advance, or what the Action was asked: the user's request, or
    # the AI-written TODO Pantaray picked up.
    expectation: str
    # The suggestion an Action came from, read beside it; None otherwise.
    source_suggestion_id: str | None
    # When an earlier look-back expected its outcome to be known by; None
    # before any look-back set one.
    expected_by: str | None
    # The moment it is due at (``outcome_due_at``): the same in every run that
    # takes this checkpoint, so it names the checkpoint across runs.
    due_at: str


@dataclass(frozen=True, slots=True)
class OutcomeStatus:
    """Where a look-back left one due item."""

    kind: DueKind
    item_id: str
    # When its outcome should become known by; None once it is settled.
    expected_by: str | None


@dataclass(frozen=True, slots=True)
class NextStepHandOff:
    """The next step a look-back hands to the conversation of one due item's
    work, written so that conversation can start on it without asking."""

    item_id: str
    # What the step should achieve for the user's aim.
    goal: str
    # What whoever receives the result judges it by, with where that is from.
    criteria: str
    # The facts the work may rely on, with their sources.
    facts: str
    # Facts that are unconfirmed, outdated or must not be used, and why.
    not_to_use: str
    # What to make, and when it is complete.
    deliverable: str
    # The user's local date the step is due by.
    due: date

    def message(self) -> str:
        """The turn's text: the step first, then that Pantaray sent it."""

        return (
            f"## Next step\n{self.goal}\n\n"
            f"## What the result is judged by\n{self.criteria}\n\n"
            f"## Facts to use\n{self.facts}\n\n"
            f"## Do not use (unconfirmed or ruled out)\n{self.not_to_use}\n\n"
            f"## Make\n{self.deliverable}\n\n"
            f"## Due\n{self.due.isoformat()} (the user's local date)\n\n"
            f"{ACTION_LOOK_BACK_REQUEST_NOTE}"
        )


@dataclass(frozen=True, slots=True)
class HandedOff:
    """A next step a look-back handed a conversation: when, and its text."""

    at: str
    message: str


@dataclass(frozen=True, slots=True)
class ContinuableWork:
    """The conversation a due item's next step can be handed to."""

    action_id: str
    # The latest step a look-back handed it; None before any.
    last_hand_off: HandedOff | None


@dataclass(frozen=True, slots=True)
class LookBackResult:
    """Where a look-back left each due item, and the one next step, if any,
    it hands on."""

    statuses: tuple[OutcomeStatus, ...]
    hand_off: NextStepHandOff | None


def outcome_due_at(
    *,
    delivered_at: datetime,
    expected_by: datetime | None,
    after: datetime,
    through: datetime,
) -> datetime | None:
    """The latest moment an open item is due at, if any: a checkpoint in
    (after, through], or its expected_by once that is no later than through."""

    moments: list[datetime] = []
    if expected_by is not None and expected_by <= through:
        moments.append(expected_by)
    elapsed = (through - delivered_at) // timedelta(days=1)
    last = OUTCOME_CHECKPOINT_DAYS[-1]
    passed = [days for days in OUTCOME_CHECKPOINT_DAYS if days <= elapsed]
    if elapsed > last:
        passed.append(
            last + (elapsed - last) // OUTCOME_RECHECK_DAYS * OUTCOME_RECHECK_DAYS
        )
    if passed and delivered_at + timedelta(days=passed[-1]) > after:
        moments.append(delivered_at + timedelta(days=passed[-1]))
    return max(moments, default=None)


# The start of the last Memory run whose look-back ended, before this run was
# enqueued: a memory process starts when it is enqueued, so consecutive runs'
# ranges meet. A run that failed or stopped before then moves no boundary, and
# a retry of this job keeps the same range.
_BOUNDARY_SQL = """
SELECT MAX(processes.started_at) FROM processes
JOIN process_events AS completed
  ON completed.process_id = processes.process_id AND completed.event_name = ?
WHERE processes.user_id = ? AND processes.kind = ? AND processes.started_at < ?
"""

# A suggestion is delivered when its process completes: the terminal event the
# relay forwards to the user, after the row was committed.
_SUGGESTIONS_SQL = """
SELECT suggestions.suggestion_id, suggestions.suggestion_summary,
       state.expected_by, MAX(processes.completed_at) AS delivered_at
FROM agent_suggestions AS suggestions
JOIN processes
  ON processes.user_id = suggestions.user_id
 AND processes.suggestion_id = suggestions.suggestion_id
 AND processes.kind = 'suggestion' AND processes.completed_at IS NOT NULL
LEFT JOIN help_outcome_states AS state
  ON state.user_id = suggestions.user_id
 AND state.suggestion_id = suggestions.suggestion_id
WHERE suggestions.user_id = ? AND suggestions.status = 'success'
  AND suggestions.has_suggestion = 1 AND state.settled_at IS NULL
GROUP BY suggestions.suggestion_id
"""

# An Action is delivered when its first turn completes: the turn that answered
# the user's original request. It came from a suggestion when it took that offer
# up, or when its conversation opens with the suggestion the user replied to.
_ACTIONS_SQL = f"""
SELECT actions.action_id,
       {action_request_text_sql(action="actions", request="request")} AS asked,
       COALESCE(actions.suggestion_id, reply.source_suggestion_id)
           AS source_suggestion_id,
       state.expected_by, MIN(turns.completed_at) AS delivered_at
FROM agent_actions AS actions
JOIN processes AS turns
  ON turns.user_id = actions.user_id AND turns.action_id = actions.action_id
 AND turns.kind = 'action' AND turns.status = 'completed'
 AND turns.completed_at IS NOT NULL
JOIN agent_action_steps AS request
  ON request.user_id = actions.user_id AND request.action_id = actions.action_id
 AND request.step_type = 'user_request'
 AND request.user_message_id = actions.initial_user_message_id
LEFT JOIN agent_action_steps AS reply
  ON reply.user_id = actions.user_id AND reply.action_id = actions.action_id
 AND reply.source_suggestion_id IS NOT NULL
LEFT JOIN help_outcome_states AS state
  ON state.user_id = actions.user_id AND state.action_id = actions.action_id
WHERE actions.user_id = ? AND state.settled_at IS NULL
GROUP BY actions.action_id
"""


def load_due_outcomes(
    connection: sqlite3.Connection, *, user_id: str, enqueued_at: str
) -> tuple[DueOutcome, ...]:
    """Up to MAX_OUTCOMES_PER_RUN due items, the earliest due first."""

    through = parse_utc_iso(enqueued_at)
    (boundary,) = connection.execute(
        _BOUNDARY_SQL,
        (MEMORY_OUTCOMES_LOOKED_BACK_EVENT, user_id, MEMORY_PROCESS_KIND, enqueued_at),
    ).fetchone()
    # With no ended look-back before it, each open item's latest moment is due.
    after = (
        datetime.min.replace(tzinfo=UTC)
        if boundary is None
        else parse_utc_iso(str(boundary))
    )
    # Design limit: every open item is read and checked here, each run. Fine
    # for a few thousand delivered items; select by due time in SQL when this
    # read takes over 100 ms.
    open_items: list[tuple[DueKind, sqlite3.Row, str, str, str | None]] = [
        ("suggestion", row, "suggestion_id", "suggestion_summary", None)
        for row in connection.execute(_SUGGESTIONS_SQL, (user_id,))
    ] + [
        ("action", row, "action_id", "asked", row["source_suggestion_id"])
        for row in connection.execute(_ACTIONS_SQL, (user_id,))
    ]
    due: list[tuple[datetime, DueOutcome]] = []
    for kind, row, id_column, expectation_column, source_suggestion_id in open_items:
        expected_by = row["expected_by"]
        due_at = outcome_due_at(
            delivered_at=parse_utc_iso(str(row["delivered_at"])),
            expected_by=None if expected_by is None else parse_utc_iso(expected_by),
            after=after,
            through=through,
        )
        if due_at is None:
            continue
        item = DueOutcome(
            kind=kind,
            item_id=str(row[id_column]),
            delivered_at=str(row["delivered_at"]),
            expectation=str(row[expectation_column] or "").strip(),
            source_suggestion_id=source_suggestion_id,
            expected_by=expected_by,
            due_at=format_utc_iso(due_at),
        )
        due.append((due_at, item))
    due.sort(key=lambda entry: (entry[0], entry[1].kind, entry[1].item_id))
    return tuple(item for _, item in due[:MAX_OUTCOMES_PER_RUN])


_ITEM_TABLES: dict[DueKind, tuple[str, str]] = {
    "suggestion": ("agent_suggestions", "suggestion_id"),
    "action": ("agent_actions", "action_id"),
}


def record_outcome_statuses_in_connection(
    connection: sqlite3.Connection,
    *,
    user_id: str,
    statuses: tuple[OutcomeStatus, ...],
    recorded_at: str,
) -> None:
    """Replace each item's status; one deleted since it was due is skipped."""

    for status in statuses:
        table, column = _ITEM_TABLES[status.kind]
        connection.execute(
            f"""
            INSERT INTO help_outcome_states(
                user_id, {column}, settled_at, expected_by
            )
            SELECT ?, ?, ?, ?
            WHERE EXISTS (
                SELECT 1 FROM {table} WHERE user_id = ? AND {column} = ?
            )
            ON CONFLICT (user_id, {column}) DO UPDATE SET
                settled_at = excluded.settled_at,
                expected_by = excluded.expected_by
            """,
            (
                user_id,
                status.item_id,
                recorded_at if status.expected_by is None else None,
                status.expected_by,
                user_id,
                status.item_id,
            ),
        )


__all__ = [
    "MAX_OUTCOMES_PER_RUN",
    "OUTCOME_CHECKPOINT_DAYS",
    "OUTCOME_RECHECK_DAYS",
    "DueKind",
    "ContinuableWork",
    "DueOutcome",
    "HandedOff",
    "LookBackResult",
    "NextStepHandOff",
    "OutcomeStatus",
    "load_due_outcomes",
    "outcome_due_at",
    "record_outcome_statuses_in_connection",
]
