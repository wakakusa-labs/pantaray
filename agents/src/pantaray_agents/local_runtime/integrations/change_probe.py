"""Ask each connected account what changed before one short Insight run.

The short Insight runs once per 15-minute window while the user records and is
the only Suggestion trigger, so calling each account's probe tool once here
bounds the external calls by construction. The arguments come from the start
of the period to look at alone, which the caller derives from the last Insight
that ran, so no read position is stored here; a window whose run is skipped is
never probed, and the next run that proceeds reaches back over it.

The items a mail, chat, calendar or drive service's probe reads also go to
the on message, on calendar and on drive hooks (`hooks.message_watch`), so
those hooks see an item when a probe runs.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final

from pantaray_agents.local_runtime.hooks.message_watch import (
    WATCHED_EVENT,
    listening_events,
    message_read_from,
    record_message_service,
    record_messages,
)
from pantaray_agents.local_runtime.tooling.repository.integration_permissions import (
    resolve_integration_tool,
)
from pantaray_agents.schema.agent.base import JSONValue
from pantaray_agents.utils.timestamps import iso_z

from .contracts import (
    ChangeProbe,
    IntegrationGateway,
    MessageFormat,
    ToolFailed,
    ToolSucceeded,
)
from .probe_messages import MessagePage, ProbedItem, read_messages, result_since
from .registry import get_integration_gateway

logger = logging.getLogger(__name__)

# Per account, so one busy inbox cannot crowd the others or the Zanei budget.
PROBE_RESULT_MAX_CHARS: Final = 3_000
# While a hook waits on a service's items, the pages read per account and
# probe, so a busy period's earlier items are read too. Design limit: past
# this many (250 calendar changes in a week, 50 mails) a period's remaining
# items go unread, which the turns they would fire are told and the log
# records; raise it when that shows up.
MESSAGE_PAGES_MAX: Final = 5
# Further pages stop this long before the budget, so what they read is still
# recorded, and the run keeps the first page.
PAGES_MARGIN_SECONDS: Final = 2.0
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
    # Per mail, chat, calendar or drive service checked for the hooks: whether
    # an account of it was read. Noted below, so a check out of time counts too.
    read_services: dict[str, bool] = {}
    deadline = asyncio.get_running_loop().time() + PROBE_BUDGET_SECONDS
    try:
        async with asyncio.timeout_at(deadline):
            await _collect_sections(
                gateway,
                sections,
                db_path=db_path,
                busy_timeout_ms=busy_timeout_ms,
                user_id=user_id,
                run_id=run_id,
                since=since,
                pages_deadline=deadline - PAGES_MARGIN_SECONDS,
                read_services=read_services,
            )
    except TimeoutError:
        logger.warning(
            "External change probes ran out of time",
            extra={"budget_seconds": PROBE_BUDGET_SECONDS, "sections": len(sections)},
        )
    for service, readable in read_services.items():
        _note_service(
            db_path=db_path,
            busy_timeout_ms=busy_timeout_ms,
            user_id=user_id,
            service=service,
            readable=readable,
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
    pages_deadline: float,
    read_services: dict[str, bool],
) -> None:
    # Only while a hook waits on a service's items are they read for hooks.
    listening = listening_events(
        db_path=db_path,
        busy_timeout_ms=busy_timeout_ms,
        user_id=user_id,
        now=datetime.now(UTC),
    )
    # Every service to check starts unread, before any wait, so one that time
    # runs out before is noted as unread, not left at its last note.
    read_services.update(
        (entry.display_name, False)
        for entry in gateway.toolkits()
        if entry.probe is not None
        and entry.probe.messages is not None
        and WATCHED_EVENT[entry.probe.messages] in listening
    )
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
            accounts = []
        for account in accounts:
            if not _may_probe(
                gateway,
                toolkit=entry.toolkit,
                slug=probe.tool_slug,
                account=account.account,
                db_path=db_path,
                busy_timeout_ms=busy_timeout_ms,
                user_id=user_id,
            ):
                continue
            read_at = datetime.now(UTC)
            event = None if probe.messages is None else WATCHED_EVENT[probe.messages]
            watched = event is not None and event in listening
            # While a hook waits on the service's items, the one read reaches
            # back to where the account's last whole read began, so a period
            # whose read failed or fell short is read again.
            start = (
                _read_start(
                    message_read_from(
                        db_path=db_path,
                        busy_timeout_ms=busy_timeout_ms,
                        user_id=user_id,
                        account=account.account,
                        event=event,
                        now=read_at,
                    ),
                    since=since,
                    read_at=read_at,
                    read_back=probe.read_back,
                )
                if watched and event is not None
                else since
            )
            arguments = substitute_window(probe.arguments, start)
            outcome = await _probe(
                gateway,
                toolkit=entry.toolkit,
                slug=probe.tool_slug,
                account=account.account,
                arguments=arguments,
                request=f"{run_id}:{account.account}",
            )
            if outcome is None:
                continue
            # Read as items only where a hook waits on them or the run needs
            # them, so a result of an unexpected shape stops nothing else.
            page = (
                _read_page(probe, outcome, toolkit=entry.toolkit, now=read_at)
                if watched or not probe.query_bounds_window
                else None
            )
            # A result the service says may lack items is no read of the
            # account: the hooks' next read reaches back over it.
            if page is not None and not page.complete:
                _warn(toolkit=entry.toolkit, reason="incomplete_result")
            elif page is not None and entry.display_name in read_services:
                read_services[entry.display_name] = True
            # The run sees its own period of the first page, as before any
            # hook listened, kept before more pages are read.
            if probe.messages is None:
                data = outcome.data
            elif page is not None:
                data = result_since(probe.messages, outcome, since)
            else:
                # Not read as items: whole, where it holds the run's period
                # alone.
                data = (
                    outcome.data
                    if probe.query_bounds_window and start == since
                    else None
                )
            if _has_content(data):
                sections.append(
                    f"### {entry.display_name} ({account.label})\n{_compact(data)}"
                )
            if page is None or probe.messages is None or not watched:
                continue
            messages, whole = await _read_period(
                gateway,
                db_path=db_path,
                busy_timeout_ms=busy_timeout_ms,
                user_id=user_id,
                format=probe.messages,
                toolkit=entry.toolkit,
                slug=probe.tool_slug,
                account=account.account,
                arguments=arguments,
                first=page,
                request=f"{run_id}:{account.account}",
                since=start,
                deadline=pages_deadline,
            )
            _record_messages(
                db_path=db_path,
                busy_timeout_ms=busy_timeout_ms,
                user_id=user_id,
                service=entry.display_name,
                account=account.account,
                messages=messages,
                read_from=start,
                read_through=read_at if whole else None,
            )


def _note_service(
    *, db_path: Path, busy_timeout_ms: int, user_id: str, service: str, readable: bool
) -> None:
    try:
        record_message_service(
            db_path=db_path,
            busy_timeout_ms=busy_timeout_ms,
            user_id=user_id,
            service=service,
            readable=readable,
            now=datetime.now(UTC),
        )
    # As for the deliveries: the probe must not stop the run it enriches.
    except sqlite3.Error:
        logger.exception("Message service was not noted", extra={"toolkit": service})


def _read_start(
    read_from: datetime | None,
    *,
    since: datetime,
    read_at: datetime,
    read_back: timedelta,
) -> datetime:
    """Where the read starts: the run's period, or earlier where the hooks'
    reading of the account left off; never past the probe's reach back."""

    start = since if read_from is None else min(since, read_from)
    return max(start, read_at - read_back)


def _may_probe(
    gateway: IntegrationGateway,
    *,
    toolkit: str,
    slug: str,
    account: str,
    db_path: Path,
    busy_timeout_ms: int,
    user_id: str,
) -> bool:
    """Whether the probe may read the account now: connected and healthy,
    granted the tool's scopes, and allowed to run it without asking. Asked
    right before each call, so a change the user makes meanwhile holds."""

    return (
        gateway.health(account) == "ok"
        and gateway.api_denied_reason(slug=slug, account=account) is None
        and resolve_integration_tool(
            db_path=db_path,
            busy_timeout_ms=busy_timeout_ms,
            user_id=user_id,
            toolkit=toolkit,
            account=account,
            slug=slug,
            tool_class="read",
        )
        == "allow"
    )


async def _probe(
    gateway: IntegrationGateway,
    *,
    toolkit: str,
    slug: str,
    account: str,
    arguments: dict[str, JSONValue],
    request: str,
) -> ToolSucceeded | None:
    """Return the probe's result; a failure is logged and reads as nothing new."""
    try:
        outcome = await gateway.execute(
            slug=slug,
            account=account,
            arguments=arguments,
            tool_request_id=str(uuid.uuid5(_NAMESPACE_PROBE_REQUEST, request)),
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


def _read_page(
    probe: ChangeProbe, outcome: ToolSucceeded, *, toolkit: str, now: datetime
) -> MessagePage | None:
    """The result as a page of messages; None for a probe that reads none, or
    a result that is not of its format."""

    if probe.messages is None:
        return None
    try:
        return read_messages(probe.messages, outcome, now=now)
    except ValueError:
        _warn(toolkit=toolkit, reason="unreadable_result")
        return None


async def _read_period(
    gateway: IntegrationGateway,
    *,
    db_path: Path,
    busy_timeout_ms: int,
    user_id: str,
    format: MessageFormat,
    toolkit: str,
    slug: str,
    account: str,
    arguments: dict[str, JSONValue],
    first: MessagePage,
    request: str,
    since: datetime,
    deadline: float,
) -> tuple[tuple[ProbedItem, ...], bool]:
    """The messages since ``since`` over as many pages as reach back to it, up
    to ``MESSAGE_PAGES_MAX``, after ``first``, and whether they are all of
    the period's: not where a page says it may lack some. A page not read in
    time, failed or unreadable ends the read with what came before it.

    A page holding an earlier message is the last one needed: the services
    return their newest first, or only what the query's period holds.
    """

    pages = [first]
    next_page = first.next_page
    while next_page is not None and all(item.at >= since for item in pages[-1].items):
        if len(pages) == MESSAGE_PAGES_MAX:
            logger.warning(
                "Change probe stopped at its page limit",
                extra={"toolkit": toolkit, "pages": MESSAGE_PAGES_MAX},
            )
            return _since(pages, since), False
        if not _may_probe(
            gateway,
            toolkit=toolkit,
            slug=slug,
            account=account,
            db_path=db_path,
            busy_timeout_ms=busy_timeout_ms,
            user_id=user_id,
        ):
            return _since(pages, since), False
        try:
            async with asyncio.timeout_at(deadline):
                outcome = await _probe(
                    gateway,
                    toolkit=toolkit,
                    slug=slug,
                    account=account,
                    arguments={**arguments, **next_page},
                    request=f"{request}:{len(pages) + 1}",
                )
        except TimeoutError:
            _warn(toolkit=toolkit, reason="out_of_time")
            return _since(pages, since), False
        if outcome is None:
            return _since(pages, since), False
        try:
            page = read_messages(format, outcome, now=datetime.now(UTC))
        except ValueError:
            _warn(toolkit=toolkit, reason="unreadable_result")
            return _since(pages, since), False
        if not page.complete:
            _warn(toolkit=toolkit, reason="incomplete_result")
        pages.append(page)
        next_page = page.next_page
    return _since(pages, since), all(page.complete for page in pages)


def _since(pages: Sequence[MessagePage], since: datetime) -> tuple[ProbedItem, ...]:
    return tuple(item for page in pages for item in page.items if item.at >= since)


def _record_messages(
    *,
    db_path: Path,
    busy_timeout_ms: int,
    user_id: str,
    service: str,
    account: str,
    messages: tuple[ProbedItem, ...],
    read_from: datetime,
    read_through: datetime | None,
) -> None:
    try:
        record_messages(
            db_path=db_path,
            busy_timeout_ms=busy_timeout_ms,
            user_id=user_id,
            service=service,
            account=account,
            messages=messages,
            read_from=read_from,
            read_through=read_through,
            now=datetime.now(UTC),
        )
    # Firing the message hooks rides on the probe, which must not stop the run
    # it enriches; what failed is logged, and the next probe reads the
    # messages again.
    except sqlite3.Error:
        logger.exception("Message hooks were not recorded", extra={"toolkit": service})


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
