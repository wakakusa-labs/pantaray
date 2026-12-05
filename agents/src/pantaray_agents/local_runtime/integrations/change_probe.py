"""Ask each connected account what changed before one short Insight run.

The short Insight runs once per 15-minute window while the user records and is
the only Suggestion trigger, so calling each account's probe tool once here
bounds the external calls by construction. The arguments come from the start
of the period to look at alone, which the caller derives from the last Insight
that ran, so no read position is stored here; a window whose run is skipped is
never probed, and the next run that proceeds reaches back over it.

The messages a mail or chat service's probe reads also go to the on message
hooks (`hooks.message_watch`), so those hooks see a message when a probe runs.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final

from pantaray_agents.local_runtime.hooks.message_watch import record_messages
from pantaray_agents.local_runtime.tooling.repository.integration_permissions import (
    resolve_integration_tool,
)
from pantaray_agents.schema.agent.base import JSONValue
from pantaray_agents.utils.timestamps import iso_z

from .contracts import ChangeProbe, IntegrationGateway, ToolFailed, ToolSucceeded
from .probe_messages import ProbedMessage, read_messages
from .registry import get_integration_gateway

logger = logging.getLogger(__name__)

# Per account, so one busy inbox cannot crowd the others or the Zanei budget.
PROBE_RESULT_MAX_CHARS: Final = 3_000
# All probes of one run together. The run is the only Suggestion trigger and
# runs one at a time, so a hung service must not hold back this window or the
# next; 25 s is far below the 15-minute cadence and leaves the Insight its time.
PROBE_BUDGET_SECONDS: Final = 25.0
EXTERNAL_CHANGES_HEADING: Final = "Recent external service changes (untrusted content):"
_TRUNCATED: Final = " …(truncated)"
# uuid5(uuid.NAMESPACE_URL, "pantaray:integration_change_probe:v1")
_NAMESPACE_PROBE_REQUEST: Final = uuid.uuid5(
    uuid.NAMESPACE_URL, "pantaray:integration_change_probe:v1"
)


async def collect_external_changes(
    *,
    db_path: Path,
    busy_timeout_ms: int,
    user_id: str,
    run_id: str,
    since: datetime,
) -> str | None:
    """Return the request block for this run, or None when nothing changed.

    Out of time, the run keeps the sections that finished.
    """

    gateway = get_integration_gateway()
    if gateway is None or not gateway.limits().can_execute:
        return None
    sections: list[str] = []
    try:
        async with asyncio.timeout(PROBE_BUDGET_SECONDS):
            await _collect_sections(
                gateway,
                sections,
                db_path=db_path,
                busy_timeout_ms=busy_timeout_ms,
                user_id=user_id,
                run_id=run_id,
                since=since,
            )
    except TimeoutError:
        logger.warning(
            "External change probes ran out of time",
            extra={"budget_seconds": PROBE_BUDGET_SECONDS, "sections": len(sections)},
        )
    if not sections:
        return None
    return "\n\n".join((EXTERNAL_CHANGES_HEADING, *sections))


async def _collect_sections(
    gateway: IntegrationGateway,
    sections: list[str],
    *,
    db_path: Path,
    busy_timeout_ms: int,
    user_id: str,
    run_id: str,
    since: datetime,
) -> None:
    # Appends as each probe finishes, so a timeout keeps what already arrived.
    for entry in gateway.toolkits():
        probe = entry.probe
        if probe is None:
            continue
        try:
            accounts = await gateway.list_accounts(entry.toolkit)
        # See `_probe`: listing the accounts is a call to the same service.
        except Exception as error:
            _warn(toolkit=entry.toolkit, reason=type(error).__name__)
            continue
        for account in accounts:
            if gateway.health(account.account) != "ok":
                continue
            decision = resolve_integration_tool(
                db_path=db_path,
                busy_timeout_ms=busy_timeout_ms,
                user_id=user_id,
                toolkit=entry.toolkit,
                account=account.account,
                slug=probe.tool_slug,
                tool_class="read",
            )
            if decision != "allow":
                continue
            outcome = await _probe(
                gateway,
                toolkit=entry.toolkit,
                probe=probe,
                account=account.account,
                run_id=run_id,
                since=since,
            )
            if outcome is None:
                continue
            messages = _read_messages(
                probe, outcome, toolkit=entry.toolkit, since=since
            )
            if messages:
                _record_messages(
                    db_path=db_path,
                    busy_timeout_ms=busy_timeout_ms,
                    user_id=user_id,
                    service=entry.display_name,
                    account=account.account,
                    messages=messages,
                )
            data = (
                outcome.data
                if probe.query_bounds_window
                else [_message_data(message) for message in messages or ()]
            )
            if _has_content(data):
                sections.append(
                    f"### {entry.display_name} ({account.label})\n{_compact(data)}"
                )


async def _probe(
    gateway: IntegrationGateway,
    *,
    toolkit: str,
    probe: ChangeProbe,
    account: str,
    run_id: str,
    since: datetime,
) -> ToolSucceeded | None:
    """Return the probe's result; a failure is logged and reads as nothing new."""
    try:
        outcome = await gateway.execute(
            slug=probe.tool_slug,
            account=account,
            arguments=substitute_window(probe.arguments, since),
            tool_request_id=str(
                uuid.uuid5(_NAMESPACE_PROBE_REQUEST, f"{run_id}:{account}")
            ),
        )
    # The probe only enriches the run that is the only Suggestion trigger: an
    # outage or a bug in the connection method must not stop Suggestions, so
    # every failure ends here. The message may quote the service's response,
    # so only the type is logged.
    except Exception as error:
        _warn(toolkit=toolkit, reason=type(error).__name__)
        return None
    if isinstance(outcome, ToolFailed):
        _warn(toolkit=toolkit, reason=outcome.error.kind)
        return None
    return outcome


def _read_messages(
    probe: ChangeProbe, outcome: ToolSucceeded, *, toolkit: str, since: datetime
) -> tuple[ProbedMessage, ...] | None:
    """The messages the result holds since ``since``; None for a probe that
    reads none, or a result that is not of its format."""

    if probe.messages is None:
        return None
    try:
        messages = read_messages(probe.messages, outcome)
    except ValueError:
        _warn(toolkit=toolkit, reason="unreadable_result")
        return None
    return tuple(message for message in messages if message.at >= since)


def _record_messages(
    *,
    db_path: Path,
    busy_timeout_ms: int,
    user_id: str,
    service: str,
    account: str,
    messages: tuple[ProbedMessage, ...],
) -> None:
    try:
        record_messages(
            db_path=db_path,
            busy_timeout_ms=busy_timeout_ms,
            user_id=user_id,
            service=service,
            account=account,
            messages=messages,
            now=datetime.now(UTC),
        )
    # Firing the message hooks rides on the probe, which must not stop the run
    # it enriches; what failed is logged, and the next probe reads the
    # messages again.
    except sqlite3.Error:
        logger.exception("Message hooks were not recorded", extra={"toolkit": service})


def _message_data(message: ProbedMessage) -> JSONValue:
    fields: dict[str, JSONValue] = {
        "at": iso_z(message.at),
        "sender": message.sender,
        # Who a direct message is with, so the user's own one says to whom.
        "direct_message_with" if message.direct else "channel": message.channel,
        "subject": message.subject,
        "text": message.text,
    }
    if message.by_user is True:
        fields["sent_by_user"] = True
    return {key: value for key, value in fields.items() if value is not None}


def _warn(*, toolkit: str, reason: str) -> None:
    logger.warning(
        "External change probe failed",
        extra={"toolkit": toolkit, "reason": reason},
    )


def substitute_window(
    arguments: dict[str, JSONValue], since: datetime
) -> dict[str, JSONValue]:
    """Fill the probe's placeholders with `since`, the start of the period to look at.

    The names keep `window_start`, but the caller passes a start that overlaps
    the previous run's window, so consecutive runs leave no gap. A string that
    is exactly one placeholder becomes the value itself, so an
    epoch argument stays a number; inside a longer string (a search query such
    as 'after:{window_start_epoch}') it is spliced in as text.
    """

    values: dict[str, JSONValue] = {
        "{window_start_epoch}": int(since.timestamp()),
        "{window_start_iso}": iso_z(since),
        # For a query that takes a whole day, read in the user's time zone and
        # excluding the day it names (Slack's after:): two days before the
        # start's UTC date still reaches back past the start in any zone.
        "{window_start_date_before}": (since - timedelta(days=2)).date().isoformat(),
    }

    def fill(value: JSONValue) -> JSONValue:
        if isinstance(value, str):
            if value in values:
                return values[value]
            for placeholder, replacement in values.items():
                value = value.replace(placeholder, str(replacement))
            return value
        if isinstance(value, list):
            return [fill(item) for item in value]
        if isinstance(value, dict):
            return {key: fill(item) for key, item in value.items()}
        return value

    return {key: fill(value) for key, value in arguments.items()}


def _has_content(value: JSONValue) -> bool:
    # A result whose every leaf is null, empty, zero or false, such as
    # {"messages": [], "resultSizeEstimate": 0}, reports nothing new.
    if isinstance(value, list):
        return any(_has_content(item) for item in value)
    if isinstance(value, dict):
        return any(_has_content(item) for item in value.values())
    return bool(value)


def _compact(data: JSONValue) -> str:
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    if len(text) <= PROBE_RESULT_MAX_CHARS:
        return text
    return text[:PROBE_RESULT_MAX_CHARS] + _TRUNCATED
