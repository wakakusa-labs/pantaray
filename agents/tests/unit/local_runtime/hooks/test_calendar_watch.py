"""An on calendar task: which changes to the calendar fire it, once per form."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest

from pantaray_agents.hooks.definitions import FieldMatch
from pantaray_agents.local_runtime.hooks.message_watch import (
    record_own_write,
    watched_message_services,
)
from pantaray_agents.local_runtime.hooks.tasks import TaskSchedule
from pantaray_agents.local_runtime.integrations import registry
from pantaray_agents.local_runtime.integrations.calls import (
    ResolvedIntegrationCall,
    execute_integration_call,
)
from pantaray_agents.local_runtime.integrations.composio.toolkits import (
    TOOLKITS_BY_SLUG,
)
from pantaray_agents.local_runtime.integrations.contracts import (
    IntegrationTool,
    ToolOutcome,
    ToolSucceeded,
)
from pantaray_agents.schema.agent.base import JSONValue
from pantaray_agents.utils.timestamps import iso_z, parse_iso_z

from ..test_integration_change_probe import _account, _allow, _FakeGateway
from . import test_tasks
from .test_message_watch import _inbox, _probe
from .test_tasks import USER, _World

world = test_tasks.world

PROMPT = "Prepare the material for this appointment."


def _schedule(*match: FieldMatch) -> TaskSchedule:
    return TaskSchedule(
        at=None, every=None, offset=None, until=None, on="calendar", match=match
    )


FAIR = _schedule(FieldMatch(field="title", op="contains", values=("fair",)))


def _event(
    key: str,
    updated: datetime,
    title: str,
    *,
    start: str = "2030-01-10T10:00:00+09:00",
    status: str = "confirmed",
    mine: bool = True,
    created: datetime | None = None,
) -> dict[str, JSONValue]:
    # The fields of a Google Calendar event, as events.list gives them, among
    # others; made up for the test.
    return {
        "id": key,
        "status": status,
        "summary": title,
        "location": "Hall B",
        "created": iso_z(created or updated),
        "updated": iso_z(updated),
        "start": {"dateTime": start},
        "end": {"dateTime": start.replace("10:00", "11:00")},
        "organizer": {
            "email": "me@example.com" if mine else "buyer@example.com",
            "displayName": "Me" if mine else "Buyer",
            **({"self": True} if mine else {}),
        },
        "attendees": [{"email": "buyer@example.com", "responseStatus": "accepted"}],
    }


@dataclass
class _CalendarGateway(_FakeGateway):
    """Answers the calendar probe with the events changed since its updatedMin."""

    events: list[dict[str, JSONValue]] = field(default_factory=list)
    shape_changed: bool = False

    async def execute(
        self,
        *,
        slug: str,
        account: str,
        arguments: dict[str, JSONValue],
        tool_request_id: str,
    ) -> ToolOutcome:
        self.executed[account] += 1
        if slug != "GOOGLECALENDAR_EVENTS_LIST":
            return ToolSucceeded(data={"id": "written"})
        updated_min = parse_iso_z(str(arguments["updatedMin"]))
        items: list[JSONValue] = [
            event
            for event in self.events
            # A cancelled event the service leaves bare has no stamp to compare.
            if "updated" not in event
            or parse_iso_z(str(event["updated"])) >= updated_min
        ]
        if self.shape_changed:
            return ToolSucceeded(data={"events": items})
        return ToolSucceeded(data={"items": items, "kind": "calendar#events"})


@pytest.fixture(autouse=True)
def _no_gateway_after_test() -> Iterator[None]:
    yield
    registry.set_integration_gateway(None)


def _calendar(world: _World) -> _CalendarGateway:
    gateway = _CalendarGateway(
        entries=[TOOLKITS_BY_SLUG["googlecalendar"]],
        accounts={"googlecalendar": [_account("cal", "googlecalendar")]},
    )
    _allow(world.db, "cal", toolkit="googlecalendar")
    registry.set_integration_gateway(gateway)
    return gateway


def test_each_form_of_an_event_fires_once_whoever_made_it(world: _World) -> None:
    # Catches the user's own appointment left out, an attendee's reply firing
    # again, and a moved or cancelled event not firing.
    world.save(FAIR, PROMPT, now=datetime.now(UTC))
    saved = datetime.now(UTC)
    gateway = _calendar(world)
    added = saved + timedelta(minutes=1)
    gateway.events = [_event("e1", added, "Trade fair follow-up")]
    _probe(world, saved - timedelta(minutes=15))

    replied = {**_event("e1", added + timedelta(minutes=5), "Trade fair follow-up")}
    replied["attendees"] = [
        {"email": "buyer@example.com", "responseStatus": "declined"}
    ]
    replied["created"] = iso_z(added)
    gateway.events = [replied]
    _probe(world, saved)

    moved = _event(
        "e1",
        added + timedelta(minutes=10),
        "Trade fair follow-up",
        start="2030-01-11T10:00:00+09:00",
        created=added,
    )
    gateway.events = [moved]
    _probe(world, saved + timedelta(minutes=5))
    gateway.events = [
        _event(
            "e1",
            added + timedelta(minutes=20),
            "Trade fair follow-up",
            start="2030-01-11T10:00:00+09:00",
            status="cancelled",
            created=added,
        ),
        _event("e2", added + timedelta(minutes=20), "Lunch", mine=False),
    ]
    _probe(world, saved + timedelta(minutes=15))

    events = _inbox(world)
    assert len(events) == 3
    assert ['"change": "created"' in e for e in events] == [True, False, False]
    assert '"change": "updated"' in events[1] and "2030-01-11" in events[1]
    assert '"change": "cancelled"' in events[2]
    assert all('"organized_by": "me"' in e for e in events)


def test_a_new_event_alone_fires_on_any_title_and_organizer(world: _World) -> None:
    # Catches change equals created refused, or firing on later changes.
    world.save(
        _schedule(FieldMatch(field="change", op="equals", values=("created",))),
        PROMPT,
        now=datetime.now(UTC),
    )
    saved = datetime.now(UTC)
    gateway = _calendar(world)
    added = saved + timedelta(minutes=1)
    gateway.events = [_event("e3", added, "Call with a buyer", mine=False)]
    _probe(world, saved - timedelta(minutes=15))
    gateway.events = [
        _event("e3", added + timedelta(hours=1), "Call with Acme", created=added)
    ]
    _probe(world, saved)

    (event,) = _inbox(world)
    assert '"organized_by": "someone_else"' in event


def test_a_week_away_is_read_back_after_the_last_whole_read(world: _World) -> None:
    # Catches the calendar read back only a day, as messages are, so an
    # appointment made on the second day of a trade fair never fires.
    world.save(FAIR, PROMPT, now=datetime.now(UTC))
    now = datetime.now(UTC)
    with closing(sqlite3.connect(world.db)) as connection, connection:
        connection.execute(
            "UPDATE user_hooks SET listening_since = ?",
            (iso_z(now - timedelta(days=4)),),
        )
        connection.execute(
            """INSERT INTO message_watch_reads(user_id, account, read_through)
               VALUES (?, 'cal', ?)""",
            (USER, iso_z(now - timedelta(days=3))),
        )
    gateway = _calendar(world)
    gateway.events = [_event("e4", now - timedelta(days=2), "Trade fair meeting")]

    _probe(world, now - timedelta(minutes=15))

    (event,) = _inbox(world)
    assert "Trade fair meeting" in event


def test_a_result_of_another_shape_is_a_failure_not_an_empty_calendar(
    world: _World, caplog: pytest.LogCaptureFixture
) -> None:
    # Catches a calendar result without its items read as no change: the hook
    # would say it watches while it never fires.
    world.save(FAIR, PROMPT, now=datetime.now(UTC))
    saved = datetime.now(UTC)
    gateway = _calendar(world)
    gateway.shape_changed = True
    gateway.events = [_event("e5", saved + timedelta(minutes=1), "Trade fair")]

    with caplog.at_level(logging.WARNING):
        _probe(world, saved - timedelta(minutes=15))

    assert _inbox(world) == []
    assert [record.__dict__.get("reason") for record in caplog.records] == [
        "unreadable_result"
    ]
    assert (
        watched_message_services(db_path=world.db, busy_timeout_ms=1_000, user_id=USER)
        == ()
    )
    with closing(sqlite3.connect(world.db)) as connection:
        (reads,) = connection.execute(
            "SELECT COUNT(*) FROM message_watch_reads"
        ).fetchone()
    assert reads == 0


def _changes(events: list[str]) -> list[str]:
    return [event.split('"change": "', 1)[1].split('"', 1)[0] for event in events]


def test_what_changed_is_judged_against_the_form_last_seen(world: _World) -> None:
    # Catches a new event first seen after an edit read as a change, so "a new
    # event" never fires; a title fixed right after creating read as created
    # again; and a change back to an earlier form taken for a repeat.
    world.save(FAIR, PROMPT, now=datetime.now(UTC))
    saved = datetime.now(UTC)
    gateway = _calendar(world)
    created = saved + timedelta(minutes=1)
    gateway.events = [
        _event("e6", created + timedelta(minutes=3), "Trade fair prep", created=created)
    ]
    _probe(world, saved - timedelta(minutes=15))
    for minutes, title in ((4, "Trade fair prep: Acme"), (8, "Trade fair prep")):
        gateway.events = [
            _event("e6", created + timedelta(minutes=minutes), title, created=created)
        ]
        _probe(world, saved)

    assert _changes(_inbox(world)) == ["created", "updated", "updated"]


def test_a_bare_cancelled_event_is_read_with_its_last_seen_form(world: _World) -> None:
    # Catches a cancelled event that carries only its id and status making
    # the whole page unreadable, so the events beside it never fire, and a
    # cancellation that cannot be matched by the title it last had.
    world.save(FAIR, PROMPT, now=datetime.now(UTC))
    saved = datetime.now(UTC)
    gateway = _calendar(world)
    gateway.events = [_event("e7", saved + timedelta(minutes=1), "Trade fair booth")]
    _probe(world, saved - timedelta(minutes=15))

    gateway.events = [
        {"id": "e7", "status": "cancelled"},
        {"id": "never-seen", "status": "cancelled"},
        _event("e8", saved + timedelta(minutes=6), "Trade fair dinner"),
    ]
    _probe(world, saved)

    events = _inbox(world)
    assert _changes(events) == ["created", "cancelled", "created"]
    assert "Trade fair booth" in events[1] and "Trade fair dinner" in events[2]


def test_a_change_pantaray_made_itself_fires_nothing(world: _World) -> None:
    # Catches a hook whose turn writes to the calendar setting itself off,
    # turn after turn, and a write call that went unnoted.
    world.save(FAIR, PROMPT, now=datetime.now(UTC))
    saved = datetime.now(UTC)
    gateway = _calendar(world)
    tool = IntegrationTool(
        slug="GOOGLECALENDAR_CREATE_EVENT",
        toolkit="googlecalendar",
        name="Create event",
        description="Create an event.",
        input_schema={"type": "object"},
        tool_class="write",
    )
    asyncio.run(
        execute_integration_call(
            ResolvedIntegrationCall(
                gateway=gateway,
                tool=tool,
                toolkit_name="Google Calendar",
                account=_account("cal", "googlecalendar"),
                db_path=world.db,
                busy_timeout_ms=1_000,
                user_id=USER,
                arguments={},
            ),
            tool_request_id="write-1",
        )
    )
    written = datetime.now(UTC)
    gateway.events = [
        _event("mine", written, "Trade fair prep"),
        _event("theirs", written + timedelta(minutes=5), "Trade fair call"),
    ]

    _probe(world, saved - timedelta(minutes=15))

    (event,) = _inbox(world)
    assert "Trade fair call" in event


def test_an_event_pantaray_wrote_is_seen_so_a_later_reply_fires_nothing(
    world: _World,
) -> None:
    # Catches Pantaray's own change skipped without being seen, so an
    # attendee's reply to that event minutes later fires as if it were new.
    world.save(FAIR, PROMPT, now=datetime.now(UTC))
    saved = datetime.now(UTC)
    gateway = _calendar(world)
    record_own_write(
        db_path=world.db,
        busy_timeout_ms=1_000,
        user_id=USER,
        account="cal",
        started_at=saved,
        finished_at=saved,
    )
    gateway.events = [_event("mine", saved, "Trade fair prep")]
    _probe(world, saved - timedelta(minutes=15))
    replied = _event("mine", saved + timedelta(minutes=5), "Trade fair prep")
    replied["created"] = iso_z(saved)
    replied["attendees"] = [
        {"email": "buyer@example.com", "responseStatus": "declined"}
    ]
    gateway.events = [replied]
    _probe(world, saved)

    assert _inbox(world) == []


def test_a_write_cut_off_mid_call_is_noted(world: _World) -> None:
    # Catches a write whose call was cancelled left unnoted, so the change it
    # may have made fires its own hook.
    gateway = _calendar(world)

    async def cancelled(**_kwargs: object) -> ToolOutcome:
        raise asyncio.CancelledError

    gateway.execute = cancelled  # type: ignore[method-assign]
    tool = IntegrationTool(
        slug="GOOGLECALENDAR_PATCH_EVENT",
        toolkit="googlecalendar",
        name="Patch event",
        description="Patch an event.",
        input_schema={"type": "object"},
        tool_class="write",
    )
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            execute_integration_call(
                ResolvedIntegrationCall(
                    gateway=gateway,
                    tool=tool,
                    toolkit_name="Google Calendar",
                    account=_account("cal", "googlecalendar"),
                    db_path=world.db,
                    busy_timeout_ms=1_000,
                    user_id=USER,
                    arguments={},
                ),
                tool_request_id="write-cut",
            )
        )

    with closing(sqlite3.connect(world.db)) as connection:
        (writes,) = connection.execute(
            "SELECT COUNT(*) FROM watch_own_writes"
        ).fetchone()
    assert writes == 1


CANCELLED = _schedule(FieldMatch(field="change", op="equals", values=("cancelled",)))


@pytest.mark.parametrize("pantaray_wrote", [True, False])
def test_a_bare_cancellation_is_pantarays_when_it_wrote_in_the_period(
    world: _World, pantaray_wrote: bool
) -> None:
    # Catches a cancellation the service left unstamped judged by when it was
    # read, so Pantaray's own deletion, read a check later, fires its hook.
    world.save(CANCELLED, PROMPT, now=datetime.now(UTC))
    saved = datetime.now(UTC)
    gateway = _calendar(world)
    if pantaray_wrote:
        record_own_write(
            db_path=world.db,
            busy_timeout_ms=1_000,
            user_id=USER,
            account="cal",
            started_at=saved - timedelta(minutes=10),
            finished_at=saved - timedelta(minutes=10),
        )
    gateway.events = [{"id": "gone", "status": "cancelled"}]

    _probe(world, saved - timedelta(minutes=15))

    assert len(_inbox(world)) == (0 if pantaray_wrote else 1)


def test_an_event_unchanged_for_weeks_is_still_known(world: _World) -> None:
    # Catches an event's last seen form forgotten with the deliveries, so a
    # reply to a meeting weeks ahead fires as new, and its cancellation no
    # longer matches the title it had.
    world.save(FAIR, PROMPT, now=datetime.now(UTC))
    saved = datetime.now(UTC)
    gateway = _calendar(world)
    gateway.events = [_event("far", saved + timedelta(minutes=1), "Trade fair review")]
    _probe(world, saved - timedelta(minutes=15))
    with closing(sqlite3.connect(world.db)) as connection, connection:
        connection.execute(
            "UPDATE calendar_event_states SET observed_at = ?",
            (iso_z(saved - timedelta(days=9)),),
        )

    replied = _event("far", saved + timedelta(minutes=5), "Trade fair review")
    replied["created"] = iso_z(saved + timedelta(minutes=1))
    replied["attendees"] = [
        {"email": "buyer@example.com", "responseStatus": "declined"}
    ]
    gateway.events = [replied]
    _probe(world, saved)
    gateway.events = [{"id": "far", "status": "cancelled"}]
    _probe(world, saved + timedelta(minutes=5))

    assert _changes(_inbox(world)) == ["created", "cancelled"]
