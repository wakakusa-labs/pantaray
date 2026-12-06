"""An on drive task: which changes to the drive's files fire it, and how often
the same file does."""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest

from pantaray_agents.hooks.definitions import FieldMatch, HookDefinitionError
from pantaray_agents.local_runtime.hooks.message_watch import watched_message_services
from pantaray_agents.local_runtime.hooks.tasks import TaskSchedule, build_task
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

PROMPT = "Check the quote against the price list."
HOUR = timedelta(hours=1)


def _schedule(*match: FieldMatch, again_after: timedelta = HOUR) -> TaskSchedule:
    return TaskSchedule(
        at=None,
        every=None,
        offset=None,
        until=None,
        on="drive",
        match=match,
        again_after=again_after,
    )


QUOTES = _schedule(FieldMatch(field="file_name", op="contains", values=("quote",)))


def _file(
    file_id: str,
    modified: datetime,
    name: str,
    *,
    created: datetime | None = None,
    mine: bool = True,
) -> dict[str, JSONValue]:
    # The fields the probe asks of a Google Drive file; made up for the test.
    return {
        "id": file_id,
        "name": name,
        "mimeType": "application/vnd.google-apps.document",
        "webViewLink": f"https://docs.google.com/document/d/{file_id}/edit",
        "createdTime": iso_z(created or modified - timedelta(days=30)),
        "modifiedTime": iso_z(modified),
        "modifiedByMe": mine,
        "lastModifyingUser": {
            "displayName": "Me" if mine else "Buyer",
            "emailAddress": "me@example.com" if mine else "buyer@example.com",
            "me": mine,
        },
    }


@dataclass
class _DriveGateway(_FakeGateway):
    """Answers the drive probe with the files changed or made since its
    query's time."""

    files: list[dict[str, JSONValue]] = field(default_factory=list)
    shape_changed: bool = False
    incomplete: bool = False
    # The one account that sees the files, when only one does.
    seen_by: str | None = None

    async def execute(
        self,
        *,
        slug: str,
        account: str,
        arguments: dict[str, JSONValue],
        tool_request_id: str,
    ) -> ToolOutcome:
        self.executed[account] += 1
        if slug != "GOOGLEDRIVE_FIND_FILE":
            return ToolSucceeded(data={"id": "written"})
        found = re.search(r"modifiedTime > '([^']+)'", str(arguments["q"]))
        assert found is not None and f"createdTime > '{found[1]}'" in arguments["q"]
        files: list[JSONValue] = [
            file
            for file in self.files
            if self.seen_by in (None, account)
            and max(
                parse_iso_z(str(file["modifiedTime"])),
                parse_iso_z(str(file["createdTime"])),
            )
            > parse_iso_z(found[1])
        ]
        if self.shape_changed:
            return ToolSucceeded(data={"items": files})
        return ToolSucceeded(data={"files": files, "incompleteSearch": self.incomplete})


@pytest.fixture(autouse=True)
def _no_gateway_after_test() -> Iterator[None]:
    yield
    registry.set_integration_gateway(None)


def _drive(
    world: _World,
    *,
    listening_since: datetime | None = None,
    accounts: tuple[str, ...] = ("drive",),
) -> _DriveGateway:
    if listening_since is not None:
        with closing(sqlite3.connect(world.db)) as connection, connection:
            connection.execute(
                "UPDATE user_hooks SET listening_since = ?", (iso_z(listening_since),)
            )
    gateway = _DriveGateway(
        entries=[TOOLKITS_BY_SLUG["googledrive"]],
        accounts={
            "googledrive": [_account(account, "googledrive") for account in accounts]
        },
    )
    for account in accounts:
        _allow(world.db, account, toolkit="googledrive")
    registry.set_integration_gateway(gateway)
    return gateway


def test_a_file_saved_again_and_again_fires_once_per_again_after(
    world: _World,
) -> None:
    # Catches every save of a file being edited firing a turn, again_after
    # holding the file back for good, and the user's own edit left out.
    world.save(QUOTES, PROMPT, now=datetime.now(UTC))
    now = datetime.now(UTC)
    gateway = _drive(world, listening_since=now - 3 * HOUR)
    first = now - timedelta(hours=2, minutes=50)
    gateway.files = [_file("f1", first, "Quote for Acme"), _file("f2", first, "Menu")]
    _probe(world, now - 3 * HOUR)
    gateway.files = [_file("f1", first + timedelta(minutes=30), "Quote for Acme")]
    _probe(world, now - 3 * HOUR)
    gateway.files = [
        _file("f1", first + timedelta(minutes=70), "Quote for Acme", mine=False)
    ]
    _probe(world, now - 3 * HOUR)

    events = _inbox(world)
    assert len(events) == 2
    assert '"edited_by": "me"' in events[0]
    assert '"edited_by": "someone_else"' in events[1]
    assert '"editor": "Buyer <buyer@example.com>"' in events[1]
    assert all('"change": "updated"' in e and '"file_id": "f1"' in e for e in events)


def test_a_file_made_since_the_last_check_is_new_though_edited_since(
    world: _World,
) -> None:
    # Catches a document written for minutes after it was made counted as a
    # change, not a new file, and a later edit of it counted as new again,
    # where the next check's period reaches back over its making.
    world.save(
        _schedule(
            FieldMatch(field="change", op="equals", values=("created",)),
            again_after=timedelta(0),
        ),
        PROMPT,
        now=datetime.now(UTC),
    )
    now = datetime.now(UTC)
    gateway = _drive(world, listening_since=now - 3 * HOUR)
    made = now - 2 * HOUR
    gateway.files = [
        _file("f3", made + timedelta(minutes=10), "Visit report", created=made),
        _file("f4", made, "Price list"),
    ]
    _probe(world, now - 3 * HOUR)
    gateway.files = [
        _file("f3", now - timedelta(minutes=10), "Visit report", created=made)
    ]
    _probe(world, made - timedelta(minutes=5))

    (event,) = _inbox(world)
    assert '"file_name": "Visit report"' in event


def test_an_upload_that_keeps_an_old_modified_time_is_a_new_file(
    world: _World,
) -> None:
    # Catches a PDF edited long ago and uploaded now missed, since Drive
    # keeps its own modified time and only its created time is new.
    world.save(
        _schedule(
            FieldMatch(field="change", op="equals", values=("created",)),
            again_after=timedelta(0),
        ),
        PROMPT,
        now=datetime.now(UTC),
    )
    now = datetime.now(UTC)
    gateway = _drive(world, listening_since=now - HOUR)
    gateway.files = [
        _file(
            "f6",
            now - timedelta(days=10),
            "Signed quote.pdf",
            created=now - timedelta(minutes=5),
        )
    ]

    _probe(world, now - timedelta(minutes=15))

    (event,) = _inbox(world)
    assert '"file_name": "Signed quote.pdf"' in event


def test_a_file_two_connected_accounts_see_is_one_file(world: _World) -> None:
    # Catches a file shared with both of the user's accounts firing the hook
    # twice, or once through each account within again_after.
    world.save(QUOTES, PROMPT, now=datetime.now(UTC))
    now = datetime.now(UTC)
    gateway = _drive(world, listening_since=now - 3 * HOUR, accounts=("a", "b"))
    first = now - 2 * HOUR
    gateway.files = [_file("shared", first, "Quote for Acme", mine=False)]
    _probe(world, now - 3 * HOUR)
    gateway.seen_by = "b"
    gateway.files = [
        _file("shared", first + timedelta(minutes=30), "Quote for Acme", mine=False)
    ]
    _probe(world, now - 3 * HOUR)

    assert len(_inbox(world)) == 1


def test_a_search_drive_says_may_lack_files_is_no_read(
    world: _World, caplog: pytest.LogCaptureFixture
) -> None:
    # Catches an incomplete search read as a drive with no changes: the read
    # would move past files it never saw, and the schedule say it watches.
    world.save(QUOTES, PROMPT, now=datetime.now(UTC))
    now = datetime.now(UTC)
    gateway = _drive(world, listening_since=now - HOUR)
    gateway.incomplete = True

    with caplog.at_level(logging.WARNING):
        _probe(world, now - timedelta(minutes=15))

    assert [record.__dict__.get("reason") for record in caplog.records] == [
        "incomplete_result"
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


def test_a_result_of_another_shape_is_a_failure_not_an_empty_drive(
    world: _World, caplog: pytest.LogCaptureFixture
) -> None:
    # Catches a drive result without its files read as no change: the hook
    # would say it watches while it never fires.
    world.save(QUOTES, PROMPT, now=datetime.now(UTC))
    now = datetime.now(UTC)
    gateway = _drive(world, listening_since=now - HOUR)
    gateway.shape_changed = True
    gateway.files = [_file("f5", now - timedelta(minutes=5), "Quote")]

    with caplog.at_level(logging.WARNING):
        _probe(world, now - timedelta(minutes=15))

    assert _inbox(world) == []
    assert [record.__dict__.get("reason") for record in caplog.records] == [
        "unreadable_result"
    ]
    assert (
        watched_message_services(db_path=world.db, busy_timeout_ms=1_000, user_id=USER)
        == ()
    )


def test_a_file_pantaray_wrote_itself_fires_nothing(world: _World) -> None:
    # Catches a hook whose turn saves a file to the drive setting itself off,
    # and someone's edit of that file then fired as a file they added.
    world.save(QUOTES, PROMPT, now=datetime.now(UTC))
    saved = datetime.now(UTC)
    gateway = _drive(world)
    tool = IntegrationTool(
        slug="GOOGLEDRIVE_CREATE_FILE_FROM_TEXT",
        toolkit="googledrive",
        name="Create file from text",
        description="Create a file.",
        input_schema={"type": "object"},
        tool_class="write",
    )
    asyncio.run(
        execute_integration_call(
            ResolvedIntegrationCall(
                gateway=gateway,
                tool=tool,
                toolkit_name="Google Drive",
                account=_account("drive", "googledrive"),
                db_path=world.db,
                busy_timeout_ms=1_000,
                user_id=USER,
                arguments={},
            ),
            tool_request_id="write-1",
        )
    )
    written = datetime.now(UTC)
    gateway.files = [
        _file("mine", written, "Quote checked", created=written),
        _file(
            "edited",
            written + timedelta(minutes=5),
            "Quote revised",
            created=written,
            mine=False,
        ),
    ]

    _probe(world, saved - timedelta(minutes=15))

    (event,) = _inbox(world)
    assert "Quote revised" in event and '"change": "updated"' in event


@pytest.mark.parametrize(
    "schedule",
    [
        _schedule(again_after=timedelta(days=8)),
        TaskSchedule(at=None, every=None, offset=None, until=None, on="drive"),
        TaskSchedule(
            at=None,
            every=None,
            offset=None,
            until=None,
            on="calendar",
            match=(FieldMatch(field="title", op="contains", values=("fair",)),),
            again_after=HOUR,
        ),
    ],
)
def test_again_after_goes_with_drive_alone_and_within_what_is_kept(
    schedule: TaskSchedule,
) -> None:
    # Catches a drive task saved without again_after, which would never fire,
    # one held back longer than a fired file is remembered, and again_after
    # on an event that never reads it.
    with pytest.raises(HookDefinitionError):
        build_task("task.drive", schedule, PROMPT)
