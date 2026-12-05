"""The Suggestion a Memory update asks for: queued by `builtin.suggestion`
from the request the update recorded, and started by its job."""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final, Literal

from pantaray_agents.hooks.engine import InboxEvent
from pantaray_agents.local_runtime.context import store
from pantaray_agents.local_runtime.hooks.events import SuggestionRequested
from pantaray_agents.local_runtime.hooks.inbox import (
    consume_in_connection,
    has_pending_event,
    record_event,
)
from pantaray_agents.local_runtime.memory_catalog.connection import (
    open_memory_catalog_connection,
)
from pantaray_agents.local_runtime.storage.transactions import immediate_transaction
from pantaray_agents.tasks.types import SuggestionJobPayload

from .job_enqueue import LocalJobEnqueueResult, enqueue_local_job
from .process_events import append_process_event_in_connection
from .suggestion_queue import build_local_suggestion_enqueue_request
from .utc_timestamps import format_utc_iso, parse_utc_iso

# uuidv5(uuid.NAMESPACE_URL, "pantaray:suggestion_from_insight:v1")
NAMESPACE_SUGGESTION_FROM_INSIGHT: Final[uuid.UUID] = uuid.uuid5(
    uuid.NAMESPACE_URL, "pantaray:suggestion_from_insight:v1"
)

# The gap from one generation start to the earliest next one. A generation
# proposes every goal it finds at once, so twice a day keeps up with the user's
# work without a stream of interruptions.
SUGGESTION_GAP: Final = timedelta(hours=12)
_GENERATION_STARTED: Final = "suggestion_generation_started"


class MissingReconsideredInsight(LookupError):
    """The Suggestion job outlived the short Insight that asked for it."""


@dataclass(frozen=True, slots=True)
class ReconsideredInsight:
    """The whole short-term Insight plus the reason it asks to reconsider."""

    short_term_insight: str
    reconsideration_reason: str
    # The context-read cursor committed with this Insight; None for a row
    # written before the cursor was stored.
    source_cursor: str | None


def _derived_id(kind: str, *, insight_id: str) -> str:
    return str(uuid.uuid5(NAMESPACE_SUGGESTION_FROM_INSIGHT, f"{kind}:{insight_id}"))


def suggestion_id_for_insight(insight_id: str) -> str:
    return _derived_id("suggestion", insight_id=insight_id)


def process_id_for_goal(suggestion_id: str) -> str:
    """The process that delivers a goal the generation made beside its own."""
    return str(uuid.uuid5(NAMESPACE_SUGGESTION_FROM_INSIGHT, f"goal:{suggestion_id}"))


def enqueue_suggestion_for_insight(
    *,
    connection: sqlite3.Connection,
    user_id: str,
    insight_id: str,
    now: str,
) -> LocalJobEnqueueResult:
    """Queue one Suggestion and its processing row in the caller's transaction.

    Every identity is derived from `insight_id`, so one Insight never queues a
    second job nor creates a second Suggestion row.
    """
    suggestion_id = suggestion_id_for_insight(insight_id)
    payload: SuggestionJobPayload = {
        "job_id": _derived_id("job", insight_id=insight_id),
        "process_id": _derived_id("process", insight_id=insight_id),
        "suggestion_id": suggestion_id,
        "user_id": user_id,
        "insight_id": insight_id,
        "enqueued_at": now,
    }
    result = enqueue_local_job(
        connection=connection,
        request=build_local_suggestion_enqueue_request(payload),
    )
    connection.execute(
        """
        INSERT INTO agent_suggestions(
            suggestion_id, user_id, status, created_at, updated_at
        ) VALUES (?, ?, 'processing', ?, ?)
        ON CONFLICT(suggestion_id) DO NOTHING
        """,
        (suggestion_id, user_id, now, now),
    )
    return result


def request_suggestion_in_connection(
    connection: sqlite3.Connection,
    *,
    user_id: str,
    insight_ids: Sequence[str],
    requested_at: str,
) -> None:
    """Ask for a Suggestion from a finished Memory update, in its completion
    transaction: from the newest Insight it took, unless it took none or
    recording is off."""
    if insight_ids and not store.is_capture_paused(connection, user_id):
        record_event(
            connection,
            user_id=user_id,
            event=SuggestionRequested(insight_id=insight_ids[-1]),
            occurred_at=requested_at,
        )


def enqueue_suggestion_from_inbox(
    *,
    db_path: Path,
    busy_timeout_ms: int,
    user_id: str,
    hook_id: str,
    request: InboxEvent,
    superseded: Sequence[int],
    enqueued_at: str,
) -> None:
    """Queue the newest request's Suggestion and consume it with the older
    ones it supersedes, in one transaction."""
    with (
        open_memory_catalog_connection(
            db_path=db_path, busy_timeout_ms=busy_timeout_ms
        ) as connection,
        immediate_transaction(connection),
    ):
        enqueue_suggestion_for_insight(
            connection=connection,
            user_id=user_id,
            insight_id=str(request.payload["insight_id"]),
            now=enqueued_at,
        )
        consume_in_connection(
            connection,
            hook_id=hook_id,
            delivery_ids=[request.delivery_id, *superseded],
        )


def capture_paused_for_user(
    *,
    db_path: Path,
    busy_timeout_ms: int,
    user_id: str,
) -> bool:
    """Whether recording is off for this user, read fresh from the source store."""
    with open_memory_catalog_connection(
        db_path=db_path, busy_timeout_ms=busy_timeout_ms
    ) as connection:
        return store.is_capture_paused(connection, user_id)


def read_reconsidered_insight(
    *,
    db_path: Path,
    busy_timeout_ms: int,
    user_id: str,
    insight_id: str,
) -> ReconsideredInsight:
    """Load the Insight; an unchanged situation still permits a periodic review."""
    with open_memory_catalog_connection(
        db_path=db_path, busy_timeout_ms=busy_timeout_ms
    ) as connection:
        row = connection.execute(
            """
            SELECT short_term_insight_data, reconsideration_reason, source_cursor
            FROM agent_insights
            WHERE user_id = ? AND insight_id = ?
            """,
            (user_id, insight_id),
        ).fetchone()
    if row is None:
        raise MissingReconsideredInsight(f"short Insight not found: {insight_id}")
    insight, reason, cursor = row[0], row[1], row[2]
    if not insight:
        raise MissingReconsideredInsight(f"short Insight is empty: {insight_id}")
    return ReconsideredInsight(
        short_term_insight=str(insight),
        reconsideration_reason=(
            str(reason)
            if reason
            else "Periodic review of open work and long-term direction after Memory updated."
        ),
        source_cursor=None if cursor is None else str(cursor),
    )


def _next_start_at(connection: sqlite3.Connection, user_id: str) -> datetime | None:
    """The earliest next generation start, stored when the latest one was
    recorded; None before any start, or after one recorded without it."""
    row = connection.execute(
        """
        SELECT json_extract(events.payload_json, '$.next_start_at')
        FROM process_events AS events
        JOIN processes ON processes.process_id = events.process_id
        WHERE processes.user_id = ? AND events.event_name = ?
        ORDER BY events.rowid DESC LIMIT 1
        """,
        (user_id, _GENERATION_STARTED),
    ).fetchone()
    return None if row is None or row[0] is None else parse_utc_iso(str(row[0]))


def suggestion_start_is_due(
    *, db_path: Path, busy_timeout_ms: int, user_id: str, now: datetime
) -> bool:
    """Whether a generation may start now: `builtin.suggestion` waits for it
    before it queues a job."""
    with open_memory_catalog_connection(
        db_path=db_path, busy_timeout_ms=busy_timeout_ms
    ) as connection:
        next_start = _next_start_at(connection, user_id)
    return next_start is None or now >= next_start


def reserve_suggestion_start(
    *,
    db_path: Path,
    busy_timeout_ms: int,
    user_id: str,
    process_id: str,
    now: datetime,
) -> Literal["start", "superseded"] | datetime:
    """Give way to a newer request, or reserve a generation start once the gap
    after the previous one has passed, and store when the next may start.

    A claim is not a generation: preflight can fail or drop the job. Record the
    start only when the worker is about to enter the agent, and count retries
    too. `builtin.suggestion` waits for the same moment before it queues a job,
    but only this check sees a retry, and only this one sees a request recorded
    while the job is queued or retrying: the hook queues it once this job ends.
    The process event survives restarts and the transaction keeps two workers
    from reserving the same start.
    """
    with open_memory_catalog_connection(
        db_path=db_path, busy_timeout_ms=busy_timeout_ms
    ) as connection:
        with immediate_transaction(connection):
            if has_pending_event(
                connection, user_id=user_id, event_name=SuggestionRequested.NAME
            ):
                return "superseded"
            next_start = _next_start_at(connection, user_id)
            if next_start is not None and now < next_start:
                return next_start
            append_process_event_in_connection(
                connection=connection,
                process_id=process_id,
                event_name=_GENERATION_STARTED,
                payload={"next_start_at": format_utc_iso(now + SUGGESTION_GAP)},
                created_at=format_utc_iso(now),
            )
    return "start"
