"""Fire the on message, on calendar and on drive hooks from the items a
change probe read, by fixed rules, no model.

The probe reads each connected mail, chat, calendar or drive account whenever
it runs; it hands the items since the start of the period it read to
``record_messages``, which owns everything after that: messages someone else
sent, and events of the calendar and files of the drive in each form they
took, whoever changed them. An item fires each listening hook it matches once,
and only if it came after that hook started listening (migration 0168); the
periods of two probes overlap, so the items that fired are kept until they are
older than any period a probe reads. A file fires a hook again only once the
hook's again_after has passed since it last did. A message whose author the
service cannot tell yet is left unrecorded, for a later probe whose period
still covers it.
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
    ProbedFileChange,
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
from .events import CalendarChanged, FileChanged, MessageArrived
from .inbox import record_event_for

logger = logging.getLogger(__name__)

# The event each kind of probe result fires.
WATCHED_EVENT: Final[Mapping[MessageFormat, str]] = {
    "gmail_messages": MessageArrived.NAME,
    "slack_search": MessageArrived.NAME,
    "google_calendar_events": CalendarChanged.NAME,
    "google_drive_files": FileChanged.NAME,
}
# Past the furthest a probe reads back (a calendar's week, and a day more), so
# an item is forgotten only once no probe can read it again.
DELIVERY_FORGET_AFTER: Final = timedelta(days=8)
# An event's last seen form is kept this long after the event ends: a late
# reply or cancellation to it still compares against it.
STATE_KEPT_AFTER_END: Final = timedelta(days=7)
# For an event whose end the calendar did not say, such as a cancelled one
# first seen bare: about as far ahead as appointments are usually made.
STATE_KEPT_UNKNOWN_END: Final = timedelta(days=366)
# How far a service's own time of a change may lie from Pantaray's clock and
# still count as made within a write call of Pantaray's. Design limit: someone
# else's change to the same account this close to one of Pantaray's writes
# fires nothing; match the written event's id when that is seen to happen.
OWN_WRITE_SLACK: Final = timedelta(seconds=30)
# What a file's delivery keys start with in place of an account's.
_FILE_KEY_PREFIX: Final = "file:"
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
    again_after: timedelta | None


def record_messages(
    *,
    db_path: Path,
    busy_timeout_ms: int,
    user_id: str,
    service: str,
    account: str,
    messages: Sequence[ProbedItem],
    read_from: datetime,
    read_through: datetime | None,
    now: datetime,
) -> None:
    """Put each item of ``account`` of ``service`` that fires one, a message
    someone else sent or any change to an event or a file, in the inbox of
    each listening hook it matches, once per hook.

    ``read_from`` is the start of the period the read covered: an event or a
    file first seen then and created since is new. ``read_through`` is when the
    read that found them started, when it went through the whole of its
    period, and the next read may start from there; None says it read only
    part of it, which the turns are told.
    """

    with closing(sqlite3.connect(db_path)) as connection:
        configure_connection(connection, busy_timeout_ms)
        with immediate_transaction(connection):
            connection.execute(
                """DELETE FROM message_hook_deliveries
                   WHERE user_id = ? AND arrived_at < ?""",
                (user_id, format_utc_iso(now - DELIVERY_FORGET_AFTER)),
            )
            connection.execute(
                """DELETE FROM calendar_event_states
                   WHERE user_id = ? AND keep_until < ?""",
                (user_id, format_utc_iso(now)),
            )
            connection.execute(
                """DELETE FROM watch_own_writes
                   WHERE user_id = ? AND finished_at < ?""",
                (user_id, format_utc_iso(now - DELIVERY_FORGET_AFTER)),
            )
            hooks = _listening(connection, user_id=user_id, now=now)
            writes = _own_writes(connection, user_id=user_id, account=account)
            note = None if read_through is not None else PARTLY_READ_NOTE
            for message in messages:
                if isinstance(message, ProbedFileChange):
                    # A change Pantaray made fires nothing; anyone else's
                    # fires each hook as that hook last saw the file. Design
                    # limit: another editor's save to the account within a
                    # write's slack fires nothing either, and a write through
                    # one connected account fires through another that sees
                    # the file; match the written file's id when either is
                    # seen to happen, as on a shared drive.
                    if not any(start <= message.at <= end for start, end in writes):
                        _deliver_file(
                            connection,
                            user_id=user_id,
                            hooks=hooks,
                            change=message,
                            read_from=read_from,
                            writes=writes,
                            note=note,
                        )
                    continue
                event: MessageArrived | CalendarChanged | None
                if isinstance(message, ProbedMessage):
                    event = (
                        _message_event(message, service=service, note=note)
                        if message.by_user is False
                        else None
                    )
                else:
                    # A change Pantaray made fires nothing; anyone else's does.
                    # One the service did not stamp is Pantaray's when Pantaray
                    # wrote to the account at all in the period read.
                    own = any(
                        start <= message.at <= end
                        if message.stamped
                        else end >= read_from and start <= now
                        for start, end in writes
                    )
                    event = (
                        None
                        if own
                        else _calendar_event(
                            connection,
                            user_id=user_id,
                            account=account,
                            change=message,
                            read_from=read_from,
                            note=note,
                        )
                    )
                    # Seen, whether it fires or not, so a reply to it later
                    # is no new form.
                    _observe(
                        connection,
                        user_id=user_id,
                        account=account,
                        change=message,
                        now=now,
                    )
                if event is not None:
                    _deliver(
                        connection,
                        user_id=user_id,
                        hooks=hooks,
                        key=f"{account}:{message.key}",
                        at=message.at,
                        event=event,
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


def record_own_write(
    *,
    db_path: Path,
    busy_timeout_ms: int,
    user_id: str,
    account: str,
    started_at: datetime,
    finished_at: datetime,
) -> None:
    """Note a write call Pantaray made to ``account``, so the changes it made
    fire no hook."""

    with closing(sqlite3.connect(db_path)) as connection:
        configure_connection(connection, busy_timeout_ms)
        with immediate_transaction(connection):
            ensure_user_row(connection, user_id=user_id)
            connection.execute(
                """INSERT INTO watch_own_writes(user_id, account, started_at,
                     finished_at)
                   VALUES (?, ?, ?, ?)""",
                (
                    user_id,
                    account,
                    format_utc_iso(started_at),
                    format_utc_iso(finished_at),
                ),
            )


def _own_writes(
    connection: sqlite3.Connection, *, user_id: str, account: str
) -> tuple[tuple[datetime, datetime], ...]:
    """The account's write calls, each widened by the clocks' slack."""

    return tuple(
        (
            parse_utc_iso(str(started)) - OWN_WRITE_SLACK,
            parse_utc_iso(str(finished)) + OWN_WRITE_SLACK,
        )
        for started, finished in connection.execute(
            """SELECT started_at, finished_at FROM watch_own_writes
               WHERE user_id = ? AND account = ?""",
            (user_id, account),
        )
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
            again_after=row.task.schedule.again_after,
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
    key: str,
    at: datetime,
    event: MessageArrived | CalendarChanged | FileChanged,
) -> None:
    arrived_at = format_utc_iso(at)
    for hook in hooks:
        if (
            hook.on != event.NAME
            or at < hook.listening_since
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


def _deliver_file(
    connection: sqlite3.Connection,
    *,
    user_id: str,
    hooks: Sequence[_Hook],
    change: ProbedFileChange,
    read_from: datetime,
    writes: Sequence[tuple[datetime, datetime]],
    note: str | None,
) -> None:
    """Fire each drive hook the file's change matches, unless the file fired
    that hook within its again_after: a file saved again and again as it is
    edited fires it once in that time.

    A file is keyed by its id alone, not the account it was read from: a
    file shared with two connected accounts is one file to the user."""

    file_key = f"{_FILE_KEY_PREFIX}{change.file_id}:"
    for hook in hooks:
        if hook.on != FileChanged.NAME or hook.again_after is None:
            continue
        # Any of the file's forms that fired the hook counts, an earlier or a
        # later one.
        (last,) = connection.execute(
            """SELECT MAX(arrived_at) FROM message_hook_deliveries
               WHERE user_id = ? AND hook_id = ?
                 AND substr(message_key, 1, ?) = ?""",
            (user_id, hook.hook_id, len(file_key), file_key),
        ).fetchone()
        if last is not None and parse_utc_iso(str(last)) >= (
            change.at - hook.again_after
        ):
            continue
        # Made within the period read, by someone other than Pantaray, and not
        # yet known to the hook: periods overlap, so an earlier read may have
        # seen it made.
        made = (
            last is None
            and change.created_at >= read_from
            and not any(start <= change.created_at <= end for start, end in writes)
        )
        _deliver(
            connection,
            user_id=user_id,
            hooks=(hook,),
            key=f"{_FILE_KEY_PREFIX}{change.key}",
            at=change.at,
            event=FileChanged(
                file_name=change.name,
                editor=change.editor,
                change="created" if made else "updated",
                edited_by="me" if change.edited_by_user else "someone_else",
                file_id=change.file_id,
                link=change.link,
                note=note,
            ),
        )


def _message_event(
    message: ProbedMessage, *, service: str, note: str | None
) -> MessageArrived:
    return MessageArrived(
        service=service,
        sender=message.sender,
        subject=message.subject,
        text=message.text,
        # A direct message has no channel; its other person is the sender.
        channel=None if message.direct else message.channel,
        note=note,
    )


def _calendar_event(
    connection: sqlite3.Connection,
    *,
    user_id: str,
    account: str,
    change: ProbedCalendarChange,
    read_from: datetime,
    note: str | None,
) -> CalendarChanged | None:
    """The event the change fires against the event's last seen form; None
    when the form is as last seen.

    First seen, it is new if created within the period read, else changed.
    """

    seen = connection.execute(
        """SELECT form, cancelled, title, organizer, organized_by_user
           FROM calendar_event_states
           WHERE user_id = ? AND account = ? AND event_id = ?""",
        (user_id, account, change.event_id),
    ).fetchone()
    kind: str
    if change.cancelled:
        if seen is not None and seen[1]:
            return None
        kind = "cancelled"
    elif seen is None:
        created = change.created
        kind = "created" if created is not None and created >= read_from else "updated"
    elif seen[0] == change.form and not seen[1]:
        return None
    else:
        kind = "updated"
    organized_by_user = (
        change.organized_by_user
        if change.organized_by_user is not None or seen is None
        else None
        if seen[4] is None
        else bool(seen[4])
    )
    return CalendarChanged(
        title=change.title if change.title is not None or seen is None else seen[2],
        organizer=change.organizer
        if change.organizer is not None or seen is None
        else seen[3],
        change=kind,
        organized_by=None
        if organized_by_user is None
        else "me"
        if organized_by_user
        else "someone_else",
        start=change.start,
        end=change.end,
        location=change.location,
        note=note,
    )


def _observe(
    connection: sqlite3.Connection,
    *,
    user_id: str,
    account: str,
    change: ProbedCalendarChange,
    now: datetime,
) -> None:
    """Keep the change as the event's last seen form; what a bare cancelled
    event leaves out keeps its last seen value."""

    ensure_user_row(connection, user_id=user_id)
    connection.execute(
        """INSERT INTO calendar_event_states(user_id, account, event_id, form,
             cancelled, title, organizer, organized_by_user, observed_at,
             keep_until)
           VALUES (:user_id, :account, :event_id, :form, :cancelled, :title,
             :organizer, :organized_by_user, :now,
             COALESCE(:keep_until, :keep_unknown))
           ON CONFLICT(user_id, account, event_id) DO UPDATE SET
             form = excluded.form, cancelled = excluded.cancelled,
             title = COALESCE(excluded.title, title),
             organizer = COALESCE(excluded.organizer, organizer),
             organized_by_user = COALESCE(excluded.organized_by_user,
               organized_by_user),
             observed_at = excluded.observed_at,
             keep_until = COALESCE(:keep_until, keep_until)""",
        {
            "user_id": user_id,
            "account": account,
            "event_id": change.event_id,
            "form": change.form,
            "cancelled": int(change.cancelled),
            "title": change.title,
            "organizer": change.organizer,
            "organized_by_user": None
            if change.organized_by_user is None
            else int(change.organized_by_user),
            "now": format_utc_iso(now),
            "keep_until": None
            if change.ends_at is None
            else format_utc_iso(max(change.ends_at, now) + STATE_KEPT_AFTER_END),
            "keep_unknown": format_utc_iso(now + STATE_KEPT_UNKNOWN_END),
        },
    )
