"""create_hook asks the user, then saves the hook they said yes to."""

from __future__ import annotations

import itertools
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from tests.unit.local_runtime.action_seed import insert_agent_action
from tests.unit.local_runtime.broker_test_support import (
    BROKER_ACTOR_PROCESS_ID,
    BROKER_ALLOWED_TOOL_IDS,
    _bootstrap_runtime_db,
)

from pantaray_agents.agents.action_agent.runtime.handlers.tool_runtime import hooks
from pantaray_agents.agents.action_agent.runtime.handlers.tool_runtime.shared import (
    ApprovalDeniedToolControl,
    ApprovalRequiredToolControl,
    CompletedToolControl,
    FailedToolControl,
    ToolValidationError,
)
from pantaray_agents.agents.action_agent.runtime.handlers.tool_runtime.validation import (
    validate_tool_args,
)
from pantaray_agents.agents.action_agent.runtime.state import create_initial_state
from pantaray_agents.agents.action_agent.tools import TOOL_REGISTRY
from pantaray_agents.agents.action_agent.tools.hook_tools import (
    CREATE_HOOK_TOOL,
    DELETE_HOOK_TOOL,
    LIST_HOOKS_TOOL,
)
from pantaray_agents.local_runtime.hooks.agent_tasks import list_conversation_tasks
from pantaray_agents.local_runtime.hooks.controls import (
    NewConversation,
    TodoTarget,
    active_hooks,
)
from pantaray_agents.local_runtime.hooks.tasks import TaskSchedule, build_task
from pantaray_agents.local_runtime.hooks.todo_tasks import (
    save_todo_task_in_connection,
    todo_task_id,
)
from pantaray_agents.local_runtime.runtime import action_approval_review
from pantaray_agents.local_runtime.runtime.action_approval_review import (
    declined_operations,
    hooks_here,
    pending_operation,
    reviewable,
)
from pantaray_agents.local_runtime.todos import core
from pantaray_agents.local_runtime.todos.model import SuggestionOrigin, Todo
from pantaray_agents.local_runtime.todos.writes import insert_todo
from pantaray_agents.local_runtime.tooling.approval_review import (
    ApprovalReviewRequest,
    PendingScheduledTask,
)
from pantaray_agents.local_runtime.tooling.brokering.broker_common import (
    apply_approval_decision,
)
from pantaray_agents.local_runtime.tooling.models import ToolInvocationStartInput
from pantaray_agents.local_runtime.tooling.repository import (
    load_approval_session_by_request,
    record_tool_invocation_start,
)
from pantaray_agents.local_runtime.tooling.repository.approval_session_mutations import (
    record_review_approval_in_connection,
)
from pantaray_agents.local_runtime.tooling.repository.workspace_settings import (
    create_workspace_organization,
    create_workspace_project,
)
from pantaray_agents.schema.agent.base import JSONValue
from pantaray_llm.providers.schema_compiler import compile_provider_schema

BUSY_TIMEOUT_MS = 1_000
NOW = "2026-03-23T00:00:02Z"
_REQUESTS = itertools.count(1)
TOMORROW = (datetime.now(UTC) + timedelta(days=1)).isoformat(timespec="seconds")
DAILY: dict[str, JSONValue] = {
    "trigger": {"kind": "every", "every": "day", "offset": "8h"},
    "send_to": "this_session",
    "message": "Look for the competitor's news since the last run.",
}
MEETING_MATCH: list[JSONValue] = [
    {"field": "bundle_id", "op": "equals", "values": ["us.zoom.xos"]},
    {"field": "window_title", "op": "contains", "values": ["Zoom Meeting", "(.*)"]},
]
MEETINGS: dict[str, JSONValue] = {
    "trigger": {"kind": "on", "on": "activity", "match": MEETING_MATCH},
    "send_to": "new_session",
    "place": {"organization": "Acme", "project": "Sales"},
    "title": "Meeting notes",
    "message": "Start a notes outline for this meeting.",
}


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    db_path, context = _bootstrap_runtime_db(
        tmp_path,
        allowed_tool_ids=(*BROKER_ALLOWED_TOOL_IDS, CREATE_HOOK_TOOL.tool_id),
    )
    monkeypatch.setattr(
        hooks, "read_local_runtime_db_config", lambda: (db_path, BUSY_TIMEOUT_MS)
    )
    monkeypatch.setattr(
        hooks,
        "get_trace_context",
        lambda: SimpleNamespace(extra={"process_id": BROKER_ACTOR_PROCESS_ID}),
    )
    organization = create_workspace_organization(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        user_id="user-1",
        display_name="Acme",
        icon_data_url=None,
        now=NOW,
    )
    for name, organization_ids in (
        ("Sales", (organization.organization_id,)),
        ("Hiring", ()),
    ):
        create_workspace_project(
            db_path=db_path,
            busy_timeout_ms=BUSY_TIMEOUT_MS,
            user_id="user-1",
            display_name=name,
            organization_ids=organization_ids,
            now=NOW,
        )
    state = create_initial_state(
        user_id="user-1",
        suggestion_id="suggestion-1",
        action_id="action-1",
        started_at=NOW,
        max_steps=10,
        max_tool_steps=10,
        token_budget=None,
    )
    state["manifest_id"] = context.manifest_id  # type: ignore[attr-defined]
    state["execution_session_id"] = context.execution_session_id  # type: ignore[attr-defined]
    yield SimpleNamespace(db_path=db_path, context=context, state=state)


async def _preflight(env: SimpleNamespace, args: dict[str, JSONValue], request: str):
    validate_tool_args(CREATE_HOOK_TOOL, args)
    return await hooks.run_create_hook_preflight(
        step_id="step-1",
        tool_def=CREATE_HOOK_TOOL,
        state=env.state,
        args=args,
        tool_request_id=request,
        requested_at=NOW,
    )


def _decide(env: SimpleNamespace, request: str, decision: str) -> None:
    apply_approval_decision(
        db_path=env.db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        tool_request_id=request,
        user_id="user-1",
        action_id="action-1",
        approval_session_id=None,
        decision=decision,  # type: ignore[arg-type]
        decided_at=NOW,
    )


async def _call(
    env: SimpleNamespace, args: dict[str, JSONValue], request: str
) -> dict[str, JSONValue]:
    """The call the Action runs once the preflight lets it."""

    record_tool_invocation_start(
        db_path=env.db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        invocation=ToolInvocationStartInput(
            invocation_id=f"invocation-{request}",
            tool_request_id=request,
            user_id="user-1",
            action_id="action-1",
            step_id="step-1",
            tool_id=CREATE_HOOK_TOOL.tool_id,
            manifest_id=env.context.manifest_id,
            execution_session_id=env.context.execution_session_id,
            cwd=".",
            timeout_ms=None,
            intent_class="automation_control",
            network_policy="deny",
            command_summary_json={},
            capability_snapshot_json={"required_capabilities": []},
            request_json={},
            status="running",
            started_at=NOW,
        ),
    )
    result = await hooks.run_create_hook_tool(
        step_id="step-1",
        tool_def=CREATE_HOOK_TOOL,
        state=env.state,
        args=args,
        tool_request_id=request,
        tool_invocation_id=f"invocation-{request}",
        requested_at=NOW,
    )
    assert isinstance(result.output, dict)
    return result.output


async def _create(env: SimpleNamespace, args: dict[str, JSONValue]) -> str:
    """Ask, say yes, run; the hook id it saved."""

    request = f"request-{next(_REQUESTS)}"
    asked = await _preflight(env, args, request)
    assert isinstance(asked.control, ApprovalRequiredToolControl)
    _decide(env, request, "approved_once")
    assert isinstance(
        (await _preflight(env, args, request)).control, CompletedToolControl
    )
    output = await _call(env, args, request)
    assert output["status"] == "created"
    return str(output["hook_id"])


def _rows(env: SimpleNamespace, action_id: str = "action-1"):
    return list_conversation_tasks(
        db_path=env.db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        user_id="user-1",
        action_id=action_id,
    )


def _run(
    env: SimpleNamespace, tool, args: dict[str, JSONValue]
) -> dict[str, JSONValue]:
    result = hooks.run_hook_tool(
        step_id="step-1", tool_def=tool, args=args, state=env.state
    )
    assert isinstance(result.output, dict)
    return result.output


def _version(env: SimpleNamespace) -> int:
    with closing(sqlite3.connect(env.db_path)) as connection:
        (version,) = connection.execute("SELECT version FROM user_hooks").fetchone()
    return int(version)


async def test_a_yes_saves_the_hook_it_showed_and_a_no_saves_nothing(
    env: SimpleNamespace,
) -> None:
    # Catches a hook saved before the user answered, one saved after a no,
    # and a yes that approves something other than what the panel showed.
    asked = await _preflight(env, DAILY, "request-no")
    assert isinstance(asked.control, ApprovalRequiredToolControl)
    assert asked.control.command_summary == {
        "summary_kind": "hook",
        "replaces": False,
        "replaced_hook_id": None,
        "resumes": False,
        "trigger": {"kind": "every", "every": "day", "offset": "8h"},
        "until": None,
        "send_to": "this_session",
        "place": None,
        "title": None,
        "message": DAILY["message"],
    }
    _decide(env, "request-no", "denied")
    assert isinstance(
        (await _preflight(env, DAILY, "request-no")).control, ApprovalDeniedToolControl
    )
    assert _rows(env) == ()

    hook_id = await _create(env, DAILY)
    (row,) = _rows(env)
    assert (row.task.hook_id, row.enabled, row.target) == (hook_id, True, "action-1")
    assert (row.task.schedule.every, row.task.schedule.offset) == ("day", "8h")
    assert row.task.message == DAILY["message"]


async def test_a_new_session_hook_saves_its_title_and_the_place_it_named(
    env: SimpleNamespace,
) -> None:
    # Catches a place saved by another id than the names shown, a title left
    # out, a condition shown in other words than the one saved, and a value
    # that looks like a pattern read as one.
    asked = await _preflight(env, MEETINGS, "request-meetings")
    assert isinstance(asked.control, ApprovalRequiredToolControl)
    summary = asked.control.command_summary
    assert summary["trigger"] == {
        "kind": "on",
        "on": "activity",
        "match": MEETING_MATCH,
    }
    assert (summary["send_to"], summary["title"]) == ("new_session", "Meeting notes")
    assert summary["place"] == {"organization": "Acme", "project": "Sales"}
    _decide(env, "request-meetings", "approved_once")
    output = await _call(env, MEETINGS, "request-meetings")

    assert output["next_run_at"] is None
    (row,) = _rows(env)
    assert isinstance(row.target, NewConversation)
    assert (row.target.title, row.target.organization_id) == ("Meeting notes", None)
    (listed,) = _run(env, LIST_HOOKS_TOOL, {})["hooks"]  # type: ignore[misc]
    assert listed["trigger"] == {"kind": "on", "on": "activity", "match": MEETING_MATCH}  # type: ignore[index]
    assert listed["place"] == {"organization": None, "project": "Sales"}  # type: ignore[index]
    assert (listed["send_to"], listed["title"]) == ("new_session", "Meeting notes")  # type: ignore[index]


@pytest.mark.parametrize(
    ("trigger", "listed_match"),
    [
        # As a strict provider sends a match left out.
        ({"kind": "on", "on": "microphone", "match": None}, []),
        ({"kind": "on", "on": "microphone"}, []),
        ({"kind": "on", "on": "microphone", "match": MEETING_MATCH}, MEETING_MATCH),
    ],
)
async def test_a_microphone_hook_saves_with_or_without_a_match(
    env: SimpleNamespace, trigger: dict[str, JSONValue], listed_match: list[JSONValue]
) -> None:
    # Catches a microphone hook refused for having no match, a left-out match
    # a strict provider sends as null that fails the call, and a hook saved
    # to listen to another event than the one shown.
    compiled = compile_provider_schema(
        schema=CREATE_HOOK_TOOL.build_validation_input_schema(),
        usage="tool_parameters",
    )
    args = compiled.decode(
        {**MEETINGS, "trigger": trigger, "until": None, "replaces": None}
    )
    assert isinstance(args, dict)

    hook_id = await _create(env, args)

    (row,) = _rows(env)
    assert (row.task.hook_id, row.task.schedule.on) == (hook_id, "microphone")
    (listed,) = _run(env, LIST_HOOKS_TOOL, {})["hooks"]  # type: ignore[misc]
    assert listed["trigger"] == {  # type: ignore[index]
        "kind": "on",
        "on": "microphone",
        "match": listed_match,
    }


async def test_a_drive_hook_keeps_how_long_a_file_waits_to_fire_again(
    env: SimpleNamespace,
) -> None:
    # Catches again_after dropped between the call and the saved hook, which
    # then fires on no file, and a drive hook with no match refused though
    # any changed file may fire it.
    trigger: dict[str, JSONValue] = {
        "kind": "on",
        "on": "drive",
        "again_after_minutes": 90,
    }
    await _create(env, {**DAILY, "trigger": trigger})

    (row,) = _rows(env)
    assert row.task.schedule.again_after == timedelta(minutes=90)
    (listed,) = _run(env, LIST_HOOKS_TOOL, {})["hooks"]  # type: ignore[misc]
    assert listed["trigger"] == {**trigger, "match": []}  # type: ignore[index]


def _reviewed(env: SimpleNamespace, request: str):
    session = load_approval_session_by_request(
        db_path=env.db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        user_id="user-1",
        tool_request_id=request,
    )
    assert session is not None
    summary = dict(session.command_summary_json)
    return pending_operation(tool_id="create_hook", summary=summary, args=summary)


async def test_the_approval_review_sees_the_hook_as_it_would_be_saved(
    env: SimpleNamespace,
) -> None:
    # Catches a review judging a hook without where it goes: the new
    # conversation's title, organization and project.
    asked = await _preflight(env, MEETINGS, "request-review")
    assert isinstance(asked.control, ApprovalRequiredToolControl)
    assert _reviewed(env, "request-review") == PendingScheduledTask(
        trigger={"kind": "on", "on": "activity", "match": MEETING_MATCH},
        until=None,
        send_to="new_session",
        title="Meeting notes",
        organization="Acme",
        project="Sales",
        message=str(MEETINGS["message"]),
        replaces=None,
        resumes=False,
    )


async def test_a_hook_the_review_allows_is_saved_without_the_user(
    env: SimpleNamespace,
) -> None:
    # Catches a review allow that the hook's claim refuses, so the hook would
    # still wait for the user.
    asked = await _preflight(env, DAILY, "request-allowed")
    assert isinstance(asked.control, ApprovalRequiredToolControl)
    _review_allows(env, "request-allowed", asked.control.approval_session_id)
    assert (await _call(env, DAILY, "request-allowed"))["status"] == "created"
    (row,) = _rows(env)
    assert row.enabled


def _review_allows(env: SimpleNamespace, request: str, session_id: str) -> None:
    with closing(sqlite3.connect(env.db_path)) as connection, connection:
        assert record_review_approval_in_connection(
            connection=connection,
            user_id="user-1",
            action_id="action-1",
            tool_request_id=request,
            approval_session_id=session_id,
            reason="It continues the user's work.",
            decided_at=NOW,
        )


async def test_the_review_sees_this_conversations_hooks_and_their_state(
    env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Catches a new hook that sets up again, in other words, what is already
    # running here or what the user switched off, judged by a review that
    # cannot see those hooks.
    await _create(env, DAILY)
    await _create(env, MEETINGS)
    with closing(sqlite3.connect(env.db_path)) as connection, connection:
        connection.execute(
            "UPDATE user_hooks SET enabled = 0 WHERE message = ?",
            (DAILY["message"],),
        )
    again = {**DAILY, "message": "Collect the rival's news each morning."}
    asked = await _preflight(env, again, "request-again")
    assert isinstance(asked.control, ApprovalRequiredToolControl)
    seen: list[ApprovalReviewRequest] = []

    async def review(client, request, *, sink):  # type: ignore[no-untyped-def]
        seen.append(request)

    monkeypatch.setattr(action_approval_review, "review_approval", review)
    await action_approval_review.review_pending_approval(
        db_path=env.db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        client=None,  # type: ignore[arg-type]
        sink=None,  # type: ignore[arg-type]
        user_id="user-1",
        action_id="action-1",
        job_id=None,
        approval_session_id=asked.control.approval_session_id,
        tool_request_id="request-again",
        args=again,
    )
    (request,) = seen
    assert isinstance(request.operation, PendingScheduledTask)
    assert sorted(
        (hook.message, hook.state) for hook in request.operation.hooks_here
    ) == sorted(
        [
            (str(DAILY["message"]), "switched_off"),
            (str(MEETINGS["message"]), "on"),
        ]
    )


async def test_the_same_hook_again_names_the_one_already_here(
    env: SimpleNamespace,
) -> None:
    # Catches a second, identical hook saved beside one the user switched off,
    # which would fire the same work again.
    hook_id = await _create(env, DAILY)
    with closing(sqlite3.connect(env.db_path)) as connection, connection:
        connection.execute("UPDATE user_hooks SET enabled = 0")
    asked = await _preflight(env, DAILY, "request-same")
    assert isinstance(asked.control, ApprovalRequiredToolControl)
    _review_allows(env, "request-same", asked.control.approval_session_id)
    output = await _call(env, DAILY, "request-same")
    assert (output["status"], output["hook_id"], output["enabled"]) == (
        "exists",
        hook_id,
        False,
    )
    assert len(_rows(env)) == 1


async def test_a_replace_into_another_hooks_definition_names_that_hook(
    env: SimpleNamespace,
) -> None:
    # Catches a running hook replaced with the definition of one the user
    # switched off, which would restart the stopped work under another id.
    switched_off = await _create(env, DAILY)
    running = await _create(env, MEETINGS)
    with closing(sqlite3.connect(env.db_path)) as connection, connection:
        connection.execute(
            "UPDATE user_hooks SET enabled = 0 WHERE hook_id = ?", (switched_off,)
        )
    into = {**DAILY, "replaces": running}
    asked = await _preflight(env, into, "request-into")
    assert isinstance(asked.control, ApprovalRequiredToolControl)
    operation = _reviewed(env, "request-into")
    assert isinstance(operation, PendingScheduledTask)
    assert operation.replaces == running
    _review_allows(env, "request-into", asked.control.approval_session_id)
    output = await _call(env, into, "request-into")
    assert (output["status"], output["hook_id"], output["enabled"]) == (
        "exists",
        switched_off,
        False,
    )
    rows = {row.task.hook_id: row for row in _rows(env)}
    assert rows[running].task.message == MEETINGS["message"]
    assert not rows[switched_off].enabled


async def test_only_the_user_turns_a_paused_hook_back_on(
    env: SimpleNamespace,
) -> None:
    # Catches the review switching back on a hook the user switched off, and a
    # declined resume that the next review no longer sees as declined.
    hook_id = await _create(env, DAILY)
    with closing(sqlite3.connect(env.db_path)) as connection, connection:
        connection.execute("UPDATE user_hooks SET enabled = 0")
    resume = {**DAILY, "replaces": hook_id}
    asked = await _preflight(env, resume, "request-resume")
    assert isinstance(asked.control, ApprovalRequiredToolControl)
    operation = _reviewed(env, "request-resume")
    assert isinstance(operation, PendingScheduledTask)
    assert not reviewable(operation, None)
    _decide(env, "request-resume", "denied")
    with closing(sqlite3.connect(env.db_path)) as connection:
        declined = declined_operations(
            connection, user_id="user-1", action_id="action-1"
        )
    assert [entry.operation for _at, entry in declined] == [operation]


async def test_a_hook_paused_after_the_last_check_stays_paused(
    env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Catches a review-approved replace that switches back on a hook the user
    # switched off between the approval's last check and the save, and clears
    # its failures.
    hook_id = await _create(env, DAILY)
    changed = {**DAILY, "message": "Also check prices.", "replaces": hook_id}
    asked = await _preflight(env, changed, "request-raced")
    assert isinstance(asked.control, ApprovalRequiredToolControl)
    _review_allows(env, "request-raced", asked.control.approval_session_id)
    claim = hooks._claim  # noqa: SLF001

    def claim_then_pause(*args, **kwargs):  # type: ignore[no-untyped-def]
        source = claim(*args, **kwargs)
        with closing(sqlite3.connect(env.db_path)) as connection, connection:
            connection.execute("UPDATE user_hooks SET enabled = 0, failure_count = 2")
        return source

    monkeypatch.setattr(hooks, "_claim", claim_then_pause)
    assert (await _call(env, changed, "request-raced"))["status"] == "created"
    (row,) = _rows(env)
    assert (row.enabled, row.run.failure_count) == (False, 2)
    assert row.task.message == "Also check prices."


async def test_a_replace_asks_again_and_keeps_the_old_hook_until_yes(
    env: SimpleNamespace,
) -> None:
    # Catches an agent's change that fires before the user saw it, and a
    # replace that reaches another conversation's hook.
    hook_id = await _create(env, DAILY)
    changed = {
        **DAILY,
        "message": "Also check their pricing page.",
        "replaces": hook_id,
    }
    asked = await _preflight(env, changed, "request-update")
    assert isinstance(asked.control, ApprovalRequiredToolControl)
    assert asked.control.command_summary["replaces"] is True
    assert _rows(env)[0].task.message == DAILY["message"]

    _decide(env, "request-update", "approved_once")
    assert (await _call(env, changed, "request-update"))["status"] == "created"
    (row,) = _rows(env)
    assert row.task.hook_id == hook_id
    assert "pricing page" in row.task.message

    insert_agent_action(db_path=env.db_path, action_id="action-2", suggestion_id="s-2")
    env.state["action_id"] = "action-2"
    refused = await _preflight(env, changed, "request-other")
    assert isinstance(refused.control, FailedToolControl)
    assert _run(env, LIST_HOOKS_TOOL, {}) == {"hooks": []}
    assert _run(env, DELETE_HOOK_TOOL, {"hook_id": hook_id})["status"] == "error"
    assert len(_rows(env, "action-1")) == 1


async def test_a_replace_that_only_moves_where_it_goes_is_a_new_definition(
    env: SimpleNamespace,
) -> None:
    # Catches a changed title or place saved without a new version, so a fire
    # computed from the old definition writes over the new one.
    unplaced = {key: value for key, value in MEETINGS.items() if key != "place"}
    hook_id = await _create(env, unplaced)
    await _create(env, {**unplaced, "replaces": hook_id})
    assert _version(env) == 1
    await _create(env, {**unplaced, "title": "Notes", "replaces": hook_id})
    assert _version(env) == 2
    await _create(env, {**MEETINGS, "title": "Notes", "replaces": hook_id})
    assert _version(env) == 3
    (row,) = _rows(env)
    assert isinstance(row.target, NewConversation)
    assert (row.target.title, row.target.project_id is not None) == ("Notes", True)


@pytest.mark.parametrize(
    "args",
    [
        {**DAILY, "trigger": {"kind": "at", "at": "2020-01-01T09:00:00+09:00"}},
        {**DAILY, "trigger": {"kind": "at", "at": "2030-01-01T09:00:00"}},
        {**DAILY, "trigger": {"kind": "every", "every": "2h", "offset": "1h"}},
        {**DAILY, "trigger": {"kind": "every", "every": "day", "offset": "25h"}},
        {**DAILY, "until": "2020-01-01T00:00:00+00:00"},
        # The first run is not before until: one at, and a repeat whose first
        # run, two days after the approval, is after an until one day away.
        {
            **DAILY,
            "trigger": {"kind": "at", "at": "2030-01-03T09:00:00+09:00"},
            "until": "2030-01-02T00:00:00+09:00",
        },
        {
            **DAILY,
            "trigger": {"kind": "every", "every": "2d"},
            "until": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
        },
        {**DAILY, "title": "Notes"},
        {**DAILY, "place": {"organization": "Acme"}},
        {**MEETINGS, "title": None},
        {**MEETINGS, "title": "Notes\nand more"},
        {**MEETINGS, "place": {"organization": "Acme Inc"}},
        {**MEETINGS, "place": {"project": "Sale"}},
        {**MEETINGS, "place": {"organization": "Acme", "project": "Hiring"}},
        {
            **DAILY,
            "trigger": {
                "kind": "on",
                "on": "message",
                "match": [{"field": "service", "op": "contains", "values": ["mail"]}],
            },
        },
        *(
            {
                **DAILY,
                "trigger": {"kind": "on", "on": "calendar", "match": [match]},
            }
            for match in (
                {"field": "change", "op": "contains", "values": ["create"]},
                {"field": "change", "op": "equals", "values": ["deleted"]},
                {"field": "organized_by", "op": "equals", "values": ["mine"]},
            )
        ),
    ],
)
async def test_a_hook_that_cannot_run_as_meant_is_refused_before_asking(
    env: SimpleNamespace, args: dict[str, JSONValue]
) -> None:
    # Catches the user asked to approve a hook that would never fire as meant
    # (a past or zone-less time, a misplaced offset), a title or place that
    # this_session would drop, and a new TODO with no title, a title it could
    # not have, or a place the workspace does not have, and a service matched
    # by part of its name, which the screens would show as naming one, or a
    # calendar change or organizer named by anything but one of its values.
    refused = await _preflight(env, args, f"request-{next(_REQUESTS)}")
    assert isinstance(refused.control, FailedToolControl)
    assert isinstance(refused.result.output, dict)
    assert refused.result.output["error"]["error_type"] == "invalid_hook"  # type: ignore[index]


async def test_an_unknown_place_is_refused_with_the_names_there_are(
    env: SimpleNamespace,
) -> None:
    # Catches a refusal that leaves the model guessing names, which would
    # make it invent a place each try.
    refused = await _preflight(
        env, {**MEETINGS, "place": {"project": "Sale"}}, "request-place"
    )
    assert isinstance(refused.result.output, dict)
    message = str(refused.result.output["error"]["message"])  # type: ignore[index]
    assert "'Hiring'" in message
    assert "'Sales'" in message


@pytest.mark.parametrize(
    "args",
    [
        {**DAILY, "replaces": "builtin.insight"},
        {**DAILY, "conversation": "action-2"},
        {**DAILY, "send_to": "action-2"},
        {**DAILY, "trigger": {"kind": "at", "at": TOMORROW, "every": "day"}},
        {**DAILY, "trigger": {"kind": "every", "at": TOMORROW}},
        {
            **MEETINGS,
            "trigger": {"kind": "on", "on": "insight.recorded", "match": MEETING_MATCH},
        },
        {**MEETINGS, "trigger": {"kind": "on", "on": "activity", "match": []}},
        {**MEETINGS, "trigger": {"kind": "on", "on": "activity"}},
        {
            **MEETINGS,
            "trigger": {
                "kind": "on",
                "on": "activity",
                "match": [{"field": "url", "op": "contains", "values": ["meet"]}],
            },
        },
        {
            **MEETINGS,
            "trigger": {
                "kind": "on",
                "on": "activity",
                "match": [{"field": "app_name", "op": "matches", "values": ["Zoom"]}],
            },
        },
        {
            **MEETINGS,
            "trigger": {
                "kind": "on",
                "on": "activity",
                "match": [{"field": "app_name", "op": "equals", "values": []}],
            },
        },
        {
            **MEETINGS,
            "trigger": {
                "kind": "on",
                "on": "activity",
                "match": [{"field": "app_name", "op": "equals", "values": [" "]}],
            },
        },
    ],
)
def test_the_tool_cannot_name_a_conversation_a_built_in_or_an_unknown_condition(
    args: dict[str, JSONValue],
) -> None:
    # Catches a call that sends to a conversation the model named, reaches a
    # built-in hook, or saves a condition the watcher cannot match: an event
    # or field outside the closed list, an op other than equals or contains,
    # or a match with nothing to compare.
    with pytest.raises(ToolValidationError):
        validate_tool_args(CREATE_HOOK_TOOL, args)
    assert TOOL_REGISTRY[CREATE_HOOK_TOOL.tool_id] is CREATE_HOOK_TOOL


async def test_list_and_delete_reach_this_conversations_hooks(
    env: SimpleNamespace,
) -> None:
    # Catches a delete that leaves the hook firing, or one that cannot find it.
    hook_id = await _create(env, DAILY)
    (listed,) = _run(env, LIST_HOOKS_TOOL, {})["hooks"]  # type: ignore[misc]
    assert listed["hook_id"] == hook_id  # type: ignore[index]
    assert _run(env, DELETE_HOOK_TOOL, {"hook_id": hook_id}) == {
        "status": "deleted",
        "hook_id": hook_id,
    }
    assert _rows(env) == ()


@pytest.mark.parametrize("paused", ["switched off", "stopped by failures"])
async def test_an_approved_replace_turns_a_paused_hook_back_on(
    env: SimpleNamespace, paused: str
) -> None:
    # Catches a replace that approves the new content but leaves the hook off
    # or stopped, and a yes asked without saying the hook will run again.
    hook_id = await _create(env, DAILY)
    with closing(sqlite3.connect(env.db_path)) as connection, connection:
        if paused == "switched off":
            connection.execute("UPDATE user_hooks SET enabled = 0")
        else:
            connection.execute(
                "UPDATE user_hooks SET failure_count = 3,"
                " stopped_reason = 'turn_failed'"
            )
    changed = {
        **DAILY,
        "message": "Also check their pricing page.",
        "replaces": hook_id,
    }
    asked = await _preflight(env, changed, f"request-{paused}")
    assert isinstance(asked.control, ApprovalRequiredToolControl)
    assert asked.control.command_summary["resumes"] is True
    _decide(env, f"request-{paused}", "approved_once")
    assert (await _call(env, changed, f"request-{paused}"))["status"] == "created"

    with closing(sqlite3.connect(env.db_path)) as connection:
        active = active_hooks(connection, user_id="user-1", builtins=())
    assert list(active.tasks) == [hook_id]
    (row,) = _rows(env)
    assert (row.enabled, row.run.failure_count, row.run.stopped_reason) == (
        True,
        0,
        None,
    )


async def test_a_replace_of_a_running_hook_does_not_say_it_resumes(
    env: SimpleNamespace,
) -> None:
    # Catches a consent text that tells the user a running hook will resume.
    hook_id = await _create(env, DAILY)
    asked = await _preflight(env, {**DAILY, "replaces": hook_id}, "request-on")
    assert isinstance(asked.control, ApprovalRequiredToolControl)
    assert asked.control.command_summary["resumes"] is False


async def test_a_hook_whose_window_passed_during_the_approval_saves_nothing(
    env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Catches a save that recomputes the first run after a slow yes, stores a
    # time past until and reports a hook that will never run.
    args: dict[str, JSONValue] = {
        **DAILY,
        "trigger": {"kind": "every", "every": "1h"},
        "until": (datetime.now(UTC) + timedelta(hours=1, minutes=1)).isoformat(),
    }
    asked = await _preflight(env, args, "request-slow")
    assert isinstance(asked.control, ApprovalRequiredToolControl)
    _decide(env, "request-slow", "approved_once")

    class _FiveMinutesLater(datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[no-untyped-def, override]
            return datetime.now(tz) + timedelta(minutes=5)

    monkeypatch.setattr(hooks, "datetime", _FiveMinutesLater)
    output = await _call(env, args, "request-slow")

    assert output["status"] == "error"
    assert output["error"]["error_type"] == "invalid_hook"  # type: ignore[index]
    assert _rows(env) == ()


def _todo_hook(env: SimpleNamespace) -> str:
    """The TODO of this conversation's Suggestion, saved with DAILY as its task,
    as a Suggestion saves its follow-up; the task's hook id."""

    todo = core.create_todo(
        todo_id="todo-1",
        text="Track the competitor",
        author="ai",
        origin=SuggestionOrigin(suggestion_id="suggestion-1", completion="work"),
        project_id=None,
        organization_id=None,
        starts_on=None,
        due=None,
        now=NOW,
    )
    assert isinstance(todo, Todo)
    task = build_task(
        todo_task_id(todo.todo_id, 0),
        TaskSchedule(at=None, every="day", offset="8h", until=None),
        str(DAILY["message"]),
    )
    with closing(sqlite3.connect(env.db_path)) as connection, connection:
        insert_todo(connection, user_id="user-1", todo=todo, client_todo_id=None)
        assert (
            save_todo_task_in_connection(
                connection,
                user_id="user-1",
                todo_id=todo.todo_id,
                task=task,
                now=datetime.now(UTC),
            )
            is None
        )
    return task.hook_id


async def test_the_conversation_reaches_the_hooks_of_the_todo_it_serves(
    env: SimpleNamespace,
) -> None:
    # Catches a TODO's hook that the conversation serving the TODO cannot list,
    # delete or show the review, and an ownership check that hands one
    # conversation's hooks to a conversation with no TODO.
    own = await _create(env, MEETINGS)
    todos = _todo_hook(env)
    listed = _run(env, LIST_HOOKS_TOOL, {})["hooks"]
    assert isinstance(listed, list)
    assert sorted((h["hook_id"], h["send_to"]) for h in listed) == sorted(  # type: ignore[index]
        [(own, "new_session"), (todos, "this_session")]
    )
    with closing(sqlite3.connect(env.db_path)) as connection:
        assert sorted(
            hook.hook_id
            for hook in hooks_here(connection, user_id="user-1", action_id="action-1")
        ) == sorted([own, todos])
    insert_agent_action(db_path=env.db_path, action_id="action-2")
    assert _rows(env, "action-2") == ()

    assert _run(env, DELETE_HOOK_TOOL, {"hook_id": todos})["status"] == "deleted"
    assert [row.task.hook_id for row in _rows(env)] == [own]


async def test_a_todos_hook_counts_as_a_duplicate_and_stays_the_todos(
    env: SimpleNamespace,
) -> None:
    # Catches a second hook saved beside the TODO's with its definition, which
    # would run the same work twice; a replace that turns the TODO's hook into
    # the conversation's, or breaks the table's check on it; and a new_session
    # replace the user would approve and that could not be saved.
    todos = _todo_hook(env)
    asked = await _preflight(env, DAILY, "request-same")
    assert isinstance(asked.control, ApprovalRequiredToolControl)
    _review_allows(env, "request-same", asked.control.approval_session_id)
    output = await _call(env, DAILY, "request-same")
    assert (output["status"], output["hook_id"]) == ("exists", todos)

    changed = {**DAILY, "message": "Also check their pricing.", "replaces": todos}
    assert (await _create(env, changed)) == todos
    (row,) = _rows(env)
    assert (row.origin_action_id, row.target, row.task.message, row.version) == (
        None,
        TodoTarget(todo_id="todo-1"),
        "Also check their pricing.",
        2,
    )

    refused = await _preflight(env, {**MEETINGS, "replaces": todos}, "request-new")
    assert isinstance(refused.control, FailedToolControl)
    assert isinstance(refused.result.output, dict)
    assert "belongs to this conversation's TODO" in str(
        refused.result.output["error"]["message"]  # type: ignore[index]
    )
