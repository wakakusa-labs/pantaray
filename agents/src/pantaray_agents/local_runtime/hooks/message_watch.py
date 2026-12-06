"""Fire the on message and on calendar hooks from the items a change probe
read, by fixed rules, no model.

The probe reads each connected mail, chat or calendar account whenever it
runs; it hands the items since the start of the period it read to
``record_messages``, which owns everything after that: messages someone else
sent, and events of the calendar in each form they took, whoever changed them.
An item fires each listening hook it matches once, and only if it came after
that hook started listening (migration 0168); the periods of two probes
overlap, so the items that fired are kept until they are older than any period
a probe reads. A message whose author the service cannot tell yet is left
unrecorded, for a later probe whose period still covers it.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final

from pantaray_agents.hooks.definitions import FieldMatch, fields_match, hook_has_ended
from pantaray_agents.local_runtime.integrations.contracts import MessageFormat
from pantaray_agents.local_runtime.integrations.probe_messages import (
    ProbedCalendarChange,
    ProbedItem,
    ProbedMessage,
)
from pantaray_agents.local_runtime.integrations.registry import get_integration_gateway
from pantaray_agents.local_runtime.runtime.utc_timestamps import (
    format_utc_iso,
    parse_utc_iso,
)
from pantaray_agents.local_runtime.storage.migrations.connection import (
    configure_connection,
)
from pantaray_agents.local_runtime.storage.transactions import immediate_transaction
from pantaray_agents.local_runtime.storage.users import ensure_user_row

from .controls import read_tasks
from .events import CalendarChanged, MessageArrived
from .inbox import record_event_for

logger = logging.getLogger(__name__)

# The event each kind of probe result fires.
WATCHED_EVENT: Final[Mapping[MessageFormat, str]] = {
    "gmail_messages": MessageArrived.NAME,
    "slack_search": MessageArrived.NAME,
    "google_calendar_events": CalendarChanged.NAME,
}
# Past the furthest a probe reads back (a calendar's week, and a day more), so
# an item is forgotten only once no probe can read it again.
DELIVERY_FORGET_AFTER: Final = timedelta(days=8)
PARTLY_READ_NOTE: Final = (
    "Pantaray read only part of the period this one came in, so another may "
    "have matched too and not been handed here."
)


@dataclass(frozen=True, slots=True)
class _Hook:
    hook_id: str
    on: str
    match: tuple[FieldMatch, ...]
    listening_since: datetime


def record_messages(
    *,
    db_path: Path,
    busy_timeout_ms: int,
    user_id: str,
    service: str,
    account: str,
    messages: Sequence[ProbedItem],
    read_through: datetime | None,
    now: datetime,
) -> None:
    """Put each item of ``account`` of ``service`` that fires one, a message
    someone else sent or any change to an event, in the inbox of each
    listening hook it matches, once per hook.

    ``read_through`` is when the read that found them started, when it went
    through the whole of its period, and the next read may start from there;
    None says it read only the period's newest, which the turns are told.
    """

    with closing(sqlite3.connect(db_path)) as connection:
        configure_connection(connection, busy_timeout_ms)
        with immediate_transaction(connection):
            connection.execute(
                """DELETE FROM message_hook_deliveries
                   WHERE user_id = ? AND arrived_at < ?""",
                (user_id, format_utc_iso(now - DELIVERY_FORGET_AFTER)),
            )
            hooks = _listening(connection, user_id=user_id, now=now)
            for message in messages:
                if not isinstance(message, ProbedMessage) or message.by_user is False:
                    _deliver(
                        connection,
                        user_id=user_id,
                        hooks=hooks,
                        service=service,
                        key=f"{account}:{message.key}",
                        message=message,
                        note=None if read_through is not None else PARTLY_READ_NOTE,
                    )
            # A message whose author is not known yet waits for a later read,
            # which must reach back to it.
            if read_through is not None and all(
                not isinstance(message, ProbedMessage) or message.by_user is not None
                for message in messages
            ):
                ensure_user_row(connection, user_id=user_id)
                connection.execute(
                    """INSERT INTO message_watch_reads(user_id, account, read_through)
                       VALUES (?, ?, ?)
                       ON CONFLICT(user_id, account)
                       DO UPDATE SET read_through = excluded.read_through""",
                    (user_id, account, format_utc_iso(read_through)),
                )


def message_read_from(
    *,
    db_path: Path,
    busy_timeout_ms: int,
    user_id: str,
    account: str,
    event: str,
    now: datetime,
) -> datetime | None:
    """Where the hooks' reading of the account left off: when its last read
    that went through its whole period began, or, before the first, when the
    earliest hook listening on ``event`` began to listen; None with none."""

    with closing(sqlite3.connect(db_path)) as connection:
        configure_connection(connection, busy_timeout_ms)
        row = connection.execute(
            """SELECT read_through FROM message_watch_reads
               WHERE user_id = ? AND account = ?""",
            (user_id, account),
        ).fetchone()
        if row is not None:
            return parse_utc_iso(str(row[0]))
        hooks = _listening(connection, user_id=user_id, now=now)
    return min(
        (hook.listening_since for hook in hooks if hook.on == event), default=None
    )


def record_message_service(
    *,
    db_path: Path,
    busy_timeout_ms: int,
    user_id: str,
    service: str,
    readable: bool,
    now: datetime,
) -> None:
    """Note whether the check just made read any account of ``service``."""

    with closing(sqlite3.connect(db_path)) as connection:
        configure_connection(connection, busy_timeout_ms)
        with immediate_transaction(connection):
            ensure_user_row(connection, user_id=user_id)
            connection.execute(
                """INSERT INTO message_watch_services(user_id, service, readable,
                     checked_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(user_id, service) DO UPDATE SET
                     readable = excluded.readable, checked_at = excluded.checked_at""",
                (user_id, service, int(readable), format_utc_iso(now)),
            )


def watched_message_services(
    *, db_path: Path, busy_timeout_ms: int, user_id: str
) -> tuple[str, ...] | None:
    """The services the message hooks hear now, from what the checks noted:
    none without a connection method that can run tools, else those whose
    last check read an account; None before any check."""

    gateway = get_integration_gateway()
    if gateway is None or not gateway.limits().can_execute:
        return ()
    with closing(sqlite3.connect(db_path)) as connection:
        configure_connection(connection, busy_timeout_ms)
        rows = connection.execute(
            """SELECT service, readable FROM message_watch_services
               WHERE user_id = ? ORDER BY service""",
            (user_id,),
        ).fetchall()
    if not rows:
        return None
    return tuple(str(service) for service, readable in rows if readable)


def listening_events(
    *, db_path: Path, busy_timeout_ms: int, user_id: str, now: datetime
) -> frozenset[str]:
    """The events of WATCHED_EVENT a hook may fire on now."""

    with closing(sqlite3.connect(db_path)) as connection:
        configure_connection(connection, busy_timeout_ms)
        return frozenset(
            hook.on for hook in _listening(connection, user_id=user_id, now=now)
        )


def _listening(
    connection: sqlite3.Connection, *, user_id: str, now: datetime
) -> tuple[_Hook, ...]:
    """The hooks on a watched event that may fire: on, not stopped, not past
    until."""

    watched = frozenset(WATCHED_EVENT.values())
    # One read, so a hook saved or deleted meanwhile is either whole or absent.
    return tuple(
        _Hook(
            hook_id=row.task.hook_id,
            on=str(row.task.schedule.on),
            match=row.task.schedule.match,
            listening_since=row.listening_since,
        )
        for row in read_tasks(connection, user_id=user_id)
        if row.task.schedule.on in watched
        and row.enabled
        and row.run.stopped_reason is None
        and not hook_has_ended(row.hook, now)
    )


def _deliver(
    connection: sqlite3.Connection,
    *,
    user_id: str,
    hooks: Sequence[_Hook],
    service: str,
    key: str,
    message: ProbedItem,
    note: str | None,
) -> None:
    event = _event(message, service=service, note=note)
    arrived_at = format_utc_iso(message.at)
    for hook in hooks:
        if (
            hook.on != event.NAME
            or message.at < hook.listening_since
            or not fields_match(hook.match, event.payload())
        ):
            continue
        delivered = connection.execute(
            """INSERT INTO message_hook_deliveries(user_id, hook_id, message_key,
                 arrived_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(user_id, hook_id, message_key) DO NOTHING""",
            (user_id, hook.hook_id, key, arrived_at),
        )
        if delivered.rowcount == 1:
            logger.info("message hook matched: hook=%s", hook.hook_id)
            record_event_for(
                connection,
                user_id=user_id,
                hook_ids=(hook.hook_id,),
                event=event,
                occurred_at=arrived_at,
            )


def _event(
    item: ProbedItem, *, service: str, note: str | None
) -> MessageArrived | CalendarChanged:
    match item:
        case ProbedMessage():
            return MessageArrived(
                service=service,
                sender=item.sender,
                subject=item.subject,
                text=item.text,
                # A direct message has no channel; its other person is the sender.
                channel=None if item.direct else item.channel,
                note=note,
            )
        case ProbedCalendarChange():
            return CalendarChanged(
                title=item.title,
                organizer=item.organizer,
                change=item.change,
                organized_by="me" if item.organized_by_user else "someone_else",
                start=item.start,
                end=item.end,
                location=item.location,
                note=note,
            )
