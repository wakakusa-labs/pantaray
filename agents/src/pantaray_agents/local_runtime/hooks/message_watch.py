"""Fire the on message hooks from the messages a change probe read, by fixed
rules, no model.

The probe reads each connected mail or chat account whenever it runs; it hands
the messages someone else sent since the start of the period it read to
``record_messages``, which owns everything after that. A message fires each
listening hook it matches once, and only if it arrived after that hook started
listening (migration 0168); the periods of two probes overlap, so the messages
that fired are kept until they are older than any period a probe reads. A
message whose author the service cannot tell yet is left unrecorded, for a
later probe whose period still covers it.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final

from pantaray_agents.hooks.definitions import FieldMatch, fields_match, hook_has_ended
from pantaray_agents.local_runtime.integrations.probe_messages import ProbedMessage
from pantaray_agents.local_runtime.runtime.utc_timestamps import (
    format_utc_iso,
    parse_utc_iso,
)
from pantaray_agents.local_runtime.storage.migrations.connection import (
    configure_connection,
)
from pantaray_agents.local_runtime.storage.transactions import immediate_transaction

from .controls import read_tasks
from .events import MessageArrived
from .inbox import record_event_for

logger = logging.getLogger(__name__)

# Past the furthest a probe reads back (a day, and one window of overlap), so a
# message is forgotten only once no probe can read it again.
DELIVERY_FORGET_AFTER: Final = timedelta(days=2)


@dataclass(frozen=True, slots=True)
class _Hook:
    hook_id: str
    match: tuple[FieldMatch, ...]
    listening_since: datetime


def record_messages(
    *,
    db_path: Path,
    busy_timeout_ms: int,
    user_id: str,
    service: str,
    account: str,
    messages: Sequence[ProbedMessage],
    now: datetime,
) -> None:
    """Put each message someone else sent from ``account`` of ``service`` in
    the inbox of each listening on message hook it matches, once per hook."""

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
                if message.by_user is False:
                    _deliver(
                        connection,
                        user_id=user_id,
                        hooks=hooks,
                        service=service,
                        key=f"{account}:{message.key}",
                        message=message,
                    )


def _listening(
    connection: sqlite3.Connection, *, user_id: str, now: datetime
) -> tuple[_Hook, ...]:
    """The on message hooks that may fire: on, not stopped, not past until."""

    since = {
        str(hook_id): parse_utc_iso(str(at))
        for hook_id, at in connection.execute(
            "SELECT hook_id, listening_since FROM user_hooks WHERE user_id = ?",
            (user_id,),
        )
    }
    return tuple(
        _Hook(
            hook_id=row.task.hook_id,
            match=row.task.schedule.match,
            listening_since=since[row.task.hook_id],
        )
        for row in read_tasks(connection, user_id=user_id)
        if row.task.schedule.on == MessageArrived.NAME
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
    message: ProbedMessage,
) -> None:
    event = MessageArrived(
        service=service,
        sender=message.sender,
        subject=message.subject,
        text=message.text,
        # A direct message has no channel; its other person is the sender.
        channel=None if message.direct else message.channel,
    )
    arrived_at = format_utc_iso(message.at)
    for hook in hooks:
        if message.at < hook.listening_since or not fields_match(
            hook.match, event.payload()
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
