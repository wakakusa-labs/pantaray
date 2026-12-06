"""One unified Memory run from a pending trigger to its published heads."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from tests.unit.agents.action_agent.runtime.test_integration_action_tools import (
    TOOLS,
    WORK,
    FakeGateway,
)

from pantaray_agents.agents.memory_agent import (
    MemoryUpdateAgentResult,
    OutcomesLookBackRequest,
)
from pantaray_agents.conversation.loop import ConversationTurnsExhausted
from pantaray_agents.local_runtime.action_conversation.history_deletion import (
    delete_history_item,
)
from pantaray_agents.local_runtime.hooks.events import InsightRecorded
from pantaray_agents.local_runtime.hooks.inbox import SqliteHookInbox, record_event
from pantaray_agents.local_runtime.integrations.registry import (
    get_integration_tool_index,
    set_integration_gateway,
)
from pantaray_agents.local_runtime.memory_catalog.agent_experience_content import (
    AgentExperienceContent,
    AgentExperienceScope,
    experience_entry_path,
    render_agent_experience_markdown,
)
from pantaray_agents.local_runtime.memory_catalog.connection import (
    open_memory_catalog_connection,
)
from pantaray_agents.local_runtime.memory_catalog.context_search import (
    search_memory_catalog,
)
from pantaray_agents.local_runtime.memory_catalog.domain_registration import (
    register_inline_domain_memory,
)
from pantaray_agents.local_runtime.memory_catalog.memory_run_binding import (
    derived_experience_ids,
)
from pantaray_agents.local_runtime.memory_catalog.search_policy import (
    parse_memory_search_focus,
)
from pantaray_agents.local_runtime.runtime.help_outcomes import (
    LookBackResult,
    OutcomeStatus,
    load_due_outcomes,
)
from pantaray_agents.local_runtime.runtime.identity import (
    register_logged_out_owner,
    reset_logged_out_owner,
)
from pantaray_agents.local_runtime.runtime.job_claim import claim_next_pending_job
from pantaray_agents.local_runtime.runtime.job_control import DeferredLocalJob
from pantaray_agents.local_runtime.runtime.job_payload_models import (
    parse_memory_update_job_payload_json,
)
from pantaray_agents.local_runtime.runtime.job_route_identity import (
    bind_job_route_identity,
)
from pantaray_agents.local_runtime.runtime.job_types import (
    LOCAL_MEMORY_UPDATE_JOB_TYPE,
)
from pantaray_agents.local_runtime.runtime.memory_update_queue import (
    enqueue_memory_update_from_inbox,
)
from pantaray_agents.local_runtime.runtime.session_store import (
    import_desktop_session,
    mark_configured,
)
from pantaray_agents.local_runtime.runtime.utc_timestamps import format_utc_iso
from pantaray_agents.local_runtime.storage.migrations import (
    apply_migrations,
    load_default_migrations,
)
from pantaray_agents.local_runtime.storage.transactions import immediate_transaction
from pantaray_agents.local_runtime.tooling.memory_file_editor import (
    LocalMemoryFileEditorRuntime,
)
from pantaray_agents.local_runtime.tooling.repository.integration_permissions import (
    set_integration_account_access,
)
from pantaray_agents.schema.agent.base import JSONValue
from pantaray_agents.schema.agent.memory_update import MemoryUpdateContext
from pantaray_agents.tasks import memory_outcomes_look_back, memory_update_completion
from pantaray_agents.tasks.internal_jobs.memory_update import (
    MemoryUpdateWorkerAgent,
    execute_memory_update_job,
)
from pantaray_agents.tasks.types import MemoryUpdateJobPayload
from pantaray_agents.tools.contract import (
    ReactToolCall,
    ReactToolDefinition,
    ToolCallEnvelope,
)

BUSY_TIMEOUT_MS = 1_000
USER_ID = "user-1"
TRIGGER_AT = "2026-01-05T00:00:00Z"
DISPATCH_AT = datetime(2026, 1, 5, 1, 0, tzinfo=UTC)


class _ScriptedMemoryAgent:
    """Writes one file per category through the run's own editor tools."""

    def __init__(
        self,
        edits: tuple[tuple[str, str], ...],
        applied_memory_request_ids: tuple[str, ...] = (),
    ) -> None:
        self._edits = edits
        self.applied_memory_request_ids = applied_memory_request_ids
        self.contexts: list[MemoryUpdateContext] = []
        self.looked_back: list[OutcomesLookBackRequest] = []
        # The slugs the look-back runs with integration_run_tool while its
        # run's folders exist, and what each answered.
        self.look_back_runs: tuple[str, ...] = ()
        self.look_back_tools: tuple[ReactToolDefinition, ...] = ()
        self.look_back_answers: list[JSONValue] = []
        self.look_back_edits: tuple[tuple[str, str], ...] = ()
        self.look_back_statuses: tuple[OutcomeStatus, ...] = ()
        self.look_back_fails = False
        self._draft_revision = ""

    async def update(
        self,
        context: MemoryUpdateContext,
        *,
        tool_definitions: tuple[ReactToolDefinition, ...],
        required_fixes: Callable[[], str],
        tool_results_path: Path,
        db_path: Path,
    ) -> MemoryUpdateAgentResult:
        del required_fixes, tool_results_path, db_path
        self.contexts.append(context)
        self._draft_revision = context.draft_revision
        await self._write(self._edits, tool_definitions)
        return MemoryUpdateAgentResult(
            applied_memory_request_ids=self.applied_memory_request_ids
        )

    async def look_back_on_outcomes(
        self,
        request: OutcomesLookBackRequest,
        *,
        tool_definitions: tuple[ReactToolDefinition, ...],
        required_fixes: Callable[[], str],
        tool_results_path: Path,
        db_path: Path,
    ) -> LookBackResult:
        del required_fixes, tool_results_path, db_path
        self.looked_back.append(request)
        self.look_back_tools = tool_definitions
        for slug in self.look_back_runs:
            self.look_back_answers.append(
                await _run_integration(tool_definitions, slug)
            )
        self._draft_revision = request.draft_revision
        await self._write(self.look_back_edits, tool_definitions)
        if self.look_back_fails:
            raise ConversationTurnsExhausted("no completed")
        return LookBackResult(statuses=self.look_back_statuses, hand_off=None)

    async def _write(
        self,
        edits: tuple[tuple[str, str], ...],
        tool_definitions: tuple[ReactToolDefinition, ...],
    ) -> None:
        write = next(item for item in tool_definitions if item.name == "write_file")
        for step, (path, content) in enumerate(edits, start=1):
            args: dict[str, JSONValue] = {
                "path": path,
                "text": content,
                "expected_draft_revision": self._draft_revision,
            }
            result = await write.execute(
                ReactToolCall(
                    tool_name="write_file",
                    tool_args=args,
                    tool_call_envelope=ToolCallEnvelope(
                        tool_id="write_file", reason=None, args=args
                    ),
                ),
                step,
            )
            assert result.status == "success", result.output
            assert isinstance(result.output, dict)
            self._draft_revision = str(result.output["draft_revision"])


def _bootstrap(tmp_path: Path) -> LocalMemoryFileEditorRuntime:
    runtime = LocalMemoryFileEditorRuntime(
        artifact_root=tmp_path / "artifacts",
        db_path=tmp_path / "runtime.db",
        busy_timeout_ms=BUSY_TIMEOUT_MS,
    )
    apply_migrations(
        db_path=runtime.db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        migrations=load_default_migrations(),
    )
    import_desktop_session(
        db_path=runtime.db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        user_id=USER_ID,
        desktop_access_token="header.payload.signature",
        expires_at="2099-08-16T00:00:00Z",
        session_version="1",
    )
    with sqlite3.connect(runtime.db_path) as connection:
        with immediate_transaction(connection):
            connection.execute(
                """
                INSERT INTO agent_insights(
                    insight_id, user_id, status, short_term_insight_data, facts,
                    prompt_name, prompt_version, created_at, updated_at
                ) VALUES ('insight-1', ?, 'success', 'Shipped the unified memory run.',
                          '', 'insight', '1.0', ?, ?)
                """,
                (USER_ID, TRIGGER_AT, TRIGGER_AT),
            )
            record_event(
                connection,
                user_id=USER_ID,
                event=InsightRecorded(insight_id="insight-1"),
                occurred_at=TRIGGER_AT,
            )
    return runtime


def _claimed_payload(runtime: LocalMemoryFileEditorRuntime) -> MemoryUpdateJobPayload:
    inbox = SqliteHookInbox(
        db_path=runtime.db_path, busy_timeout_ms=BUSY_TIMEOUT_MS, user_id=USER_ID
    )
    enqueue_memory_update_from_inbox(
        db_path=runtime.db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        user_id=USER_ID,
        hook_id="builtin.memory_update",
        events=inbox.read("builtin.memory_update"),
        superseded=(),
        enqueued_at=format_utc_iso(DISPATCH_AT),
    )
    claimed = claim_next_pending_job(
        db_path=str(runtime.db_path),
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        job_type=LOCAL_MEMORY_UPDATE_JOB_TYPE,
        owner_user_id=USER_ID,
        claimed_by="worker-1",
        process_running_status="running",
        expected_process_pending_status="enqueued",
    )
    assert claimed is not None
    return parse_memory_update_job_payload_json(claimed["payload_json"])


@pytest.mark.asyncio
async def test_a_due_trigger_runs_the_agent_and_publishes_every_touched_category(
    tmp_path: Path,
) -> None:
    runtime = _bootstrap(tmp_path)
    payload = _claimed_payload(runtime)
    assert payload["short_insight_ids"] == ["insight-1"]
    experience_id = derived_experience_ids(payload["job_id"])[0]
    agent = _ScriptedMemoryAgent(
        (
            ("facts/tooling.md", "# Tooling\n\n- Ships memory runs.\n"),
            ("insights/patterns.md", "# Patterns\n\n- Values one run per user.\n"),
            (
                experience_entry_path(experience_id),
                render_agent_experience_markdown(
                    _experience_content(experience_id),
                ),
            ),
        )
    )

    await execute_memory_update_job(
        payload=payload,
        runtime=runtime,
        build_agent=_builder(agent),
    )

    with sqlite3.connect(runtime.db_path) as connection:
        heads = connection.execute(
            """
            SELECT nodes.source_type, nodes.lifecycle
            FROM memory_nodes AS nodes
            JOIN memory_revisions AS revisions
              ON revisions.revision_id = nodes.current_revision_id
            ORDER BY nodes.source_type
            """
        ).fetchall()
        completed = connection.execute(
            """
            SELECT payload_json FROM process_events
            WHERE process_id = ? AND event_name = 'memory_update_completed'
            """,
            (payload["process_id"],),
        ).fetchall()

    assert heads == [
        ("agent_experience", "active"),
        ("fact", "active"),
        ("long_term_insight", "active"),
    ]
    assert len(completed) == 1
    assert json.loads(str(completed[0][0])) == {
        "published_sources": ["agent_experience", "fact", "long_term_insight"]
    }
    # Nothing was delivered, so the run does not go on to look back.
    assert agent.looked_back == []


def _experience_content(experience_id: str) -> AgentExperienceContent:
    return AgentExperienceContent(
        experience_id=experience_id,
        scope=AgentExperienceScope(kind="user", key=None),
        applies_when="A memory run touches several categories.",
        observed_approach="Published each category in its own transaction.",
        outcome="effective",
        next_time_rule="Record every activation before the next category starts.",
        observed_result="A rerun skipped the category that already landed.",
        supersedes_experience_ids=(),
    )


def _builder(agent: MemoryUpdateWorkerAgent) -> object:
    async def build() -> MemoryUpdateWorkerAgent:
        return agent

    return build


def _deliver_suggestion(runtime: LocalMemoryFileEditorRuntime) -> None:
    """A suggestion delivered two days before the run, due at its first checkpoint."""

    delivered = format_utc_iso(DISPATCH_AT - timedelta(days=2))
    with sqlite3.connect(runtime.db_path) as connection, connection:
        connection.execute(
            """INSERT INTO agent_suggestions(suggestion_id, user_id, status, answer,
              has_suggestion, interaction_contract, created_at, updated_at)
              VALUES ('suggestion-1', ?, 'success', 'Try the checklist.', 1,
              'message_only', ?, ?)""",
            (USER_ID, delivered, delivered),
        )
        connection.execute(
            """INSERT INTO processes(process_id, user_id, kind, status, suggestion_id,
              started_at, updated_at, completed_at, heartbeat_at, next_event_seq)
              VALUES ('process-s1', ?, 'suggestion', 'success', 'suggestion-1',
              ?, ?, ?, ?, 1)""",
            (USER_ID, *[delivered] * 4),
        )


# Revisions per category: the look-back's are its own, after the update's.
_REVISIONS = """
SELECT nodes.source_type, COUNT(*) FROM memory_nodes AS nodes
JOIN memory_revisions AS revisions ON revisions.node_id = nodes.node_id
WHERE nodes.current_revision_id IS NOT NULL
GROUP BY nodes.source_type ORDER BY nodes.source_type
"""
_COMPLETED = """
SELECT COUNT(*) FROM process_events
WHERE process_id = ? AND event_name = 'memory_update_completed'
"""


def _due_at(runtime: LocalMemoryFileEditorRuntime, after: timedelta) -> list[str]:
    """What a run enqueued ``after`` this one looks back on."""

    with open_memory_catalog_connection(
        db_path=runtime.db_path, busy_timeout_ms=BUSY_TIMEOUT_MS
    ) as connection:
        due = load_due_outcomes(
            connection,
            user_id=USER_ID,
            enqueued_at=format_utc_iso(DISPATCH_AT + after),
        )
    return [item.item_id for item in due]


def _due_later(runtime: LocalMemoryFileEditorRuntime) -> list[str]:
    """What a later run, past the next checkpoints, looks back on."""

    return _due_at(runtime, timedelta(days=60))


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
async def test_the_look_back_runs_on_the_published_update_and_publishes_its_own(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, fails: bool
) -> None:
    """A failed look-back leaves the update published and its item due again."""
    runtime = _bootstrap(tmp_path)
    _deliver_suggestion(runtime)
    payload = _claimed_payload(runtime)
    agent = _ScriptedMemoryAgent(
        (("insights/patterns.md", "# Patterns\n\n- One run per user.\n"),)
    )
    agent.look_back_edits = (
        ("insights/help.md", "# Help\n\n- The checklist moved reviews along.\n"),
    )
    agent.look_back_statuses = (
        OutcomeStatus(kind="suggestion", item_id="suggestion-1", expected_by=None),
    )
    agent.look_back_fails = fails

    await execute_memory_update_job(
        payload=payload, runtime=runtime, build_agent=_builder(agent)
    )

    with sqlite3.connect(runtime.db_path) as connection:
        revisions = connection.execute(_REVISIONS).fetchall()
        completed = connection.execute(_COMPLETED, (payload["process_id"],)).fetchone()
    (request,) = agent.looked_back
    assert [item.item_id for item in request.due] == ["suggestion-1"]
    # It opened the memory the update had already published.
    assert "insights/patterns.md" in request.memory_file_manifest
    assert revisions == [("long_term_insight", 1 if fails else 2)]
    assert completed == (1,)
    assert _due_later(runtime) == (["suggestion-1"] if fails else [])
    assert ("MEMORY_OUTCOMES_LOOK_BACK_FAILED" in caplog.text) == fails


@pytest.mark.asyncio
async def test_due_items_alone_run_the_look_back_without_the_update(
    tmp_path: Path,
) -> None:
    runtime = _bootstrap(tmp_path)
    _deliver_suggestion(runtime)
    payload = _claimed_payload(runtime)
    payload["short_insight_ids"] = []
    agent = _AgentThatMustNotRun(())
    agent.look_back_edits = (("insights/help.md", "# Help\n\n- Unknown yet.\n"),)
    agent.look_back_statuses = (
        OutcomeStatus(
            kind="suggestion",
            item_id="suggestion-1",
            expected_by=format_utc_iso(DISPATCH_AT + timedelta(days=90)),
        ),
    )

    await execute_memory_update_job(
        payload=payload, runtime=runtime, build_agent=_builder(agent)
    )

    with sqlite3.connect(runtime.db_path) as connection:
        revisions = connection.execute(_REVISIONS).fetchall()
        states = connection.execute(
            "SELECT suggestion_id, settled_at, expected_by FROM help_outcome_states"
        ).fetchall()
    assert [[item.item_id for item in run.due] for run in agent.looked_back] == [
        ["suggestion-1"]
    ]
    assert revisions == [("long_term_insight", 1)]
    assert states == [
        (
            "suggestion-1",
            None,
            format_utc_iso(DISPATCH_AT + timedelta(days=90)),
        )
    ]


@pytest.fixture
def no_integration_gateway() -> Iterator[None]:
    yield
    set_integration_gateway(None)


@pytest.mark.asyncio
@pytest.mark.usefixtures("no_integration_gateway")
@pytest.mark.parametrize("connected", [False, True])
async def test_the_look_back_reads_beyond_memory_and_the_apps_only_when_connected(
    tmp_path: Path, connected: bool
) -> None:
    runtime = _bootstrap(tmp_path)
    _deliver_suggestion(runtime)
    payload = _claimed_payload(runtime)
    gateway = FakeGateway(accounts=[WORK])
    if connected:
        set_integration_gateway(gateway)
        get_integration_tool_index().replace("gmail", TOOLS)
        set_integration_account_access(
            db_path=runtime.db_path,
            busy_timeout_ms=BUSY_TIMEOUT_MS,
            user_id=USER_ID,
            toolkit="gmail",
            account=WORK.account,
            access="read_write",
            updated_at=TRIGGER_AT,
        )
    agent = _ScriptedMemoryAgent(
        (("insights/patterns.md", "# Patterns\n\n- One run per user.\n"),)
    )
    agent.look_back_statuses = (
        OutcomeStatus(kind="suggestion", item_id="suggestion-1", expected_by=None),
    )
    if connected:
        agent.look_back_runs = ("GMAIL_SEND_EMAIL", "GMAIL_FETCH_EMAILS")

    await execute_memory_update_job(
        payload=payload, runtime=runtime, build_agent=_builder(agent)
    )

    names = {tool.name for tool in agent.look_back_tools}
    assert {"read", "grep", "web_search", "zanei_timeline", "bash"} <= names
    assert ("integration_run_tool" in names) == connected
    if connected:
        # The account may write, yet the look-back only reads.
        refused, read = agent.look_back_answers
        assert isinstance(refused, dict) and isinstance(read, dict)
        assert refused["error_code"] == "permission_denied"
        assert read["untrusted"] is True
        assert gateway.executed == [("GMAIL_FETCH_EMAILS", WORK.account, {})]


async def _run_integration(
    tool_definitions: tuple[ReactToolDefinition, ...], slug: str
) -> JSONValue:
    args: dict[str, JSONValue] = {
        "slug": slug,
        "account": WORK.account,
        "arguments": json.dumps({}),
    }
    run = next(tool for tool in tool_definitions if tool.name == "integration_run_tool")
    result = await run.execute(
        ReactToolCall(
            tool_name=run.name,
            tool_args=args,
            tool_call_envelope=ToolCallEnvelope(
                tool_id=run.name, reason=None, args=args
            ),
        ),
        1,
    )
    return result.output


class _CrashBeforeCompletion(BaseException):
    """The process stopped after the last category was activated."""


@pytest.mark.asyncio
async def test_a_rerun_after_every_category_was_published_completes_then_looks_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _bootstrap(tmp_path)
    _deliver_suggestion(runtime)
    payload = _claimed_payload(runtime)
    experience_id = derived_experience_ids(payload["job_id"])[0]
    agent = _ScriptedMemoryAgent(
        (
            ("facts/tooling.md", "# Tooling\n\n- Ships runs.\n"),
            ("insights/patterns.md", "# Patterns\n\n- One run per user.\n"),
            (
                experience_entry_path(experience_id),
                render_agent_experience_markdown(_experience_content(experience_id)),
            ),
        )
    )
    agent.look_back_edits = (
        ("insights/help.md", "# Help\n\n- The checklist moved reviews along.\n"),
    )
    agent.look_back_statuses = (
        OutcomeStatus(kind="suggestion", item_id="suggestion-1", expected_by=None),
    )

    def crash(**_kwargs: object) -> None:
        raise _CrashBeforeCompletion

    with monkeypatch.context() as interrupted:
        interrupted.setattr(
            memory_update_completion, "complete_memory_update_run", crash
        )
        with pytest.raises(_CrashBeforeCompletion):
            await execute_memory_update_job(
                payload=payload, runtime=runtime, build_agent=_builder(agent)
            )
    assert agent.looked_back == []

    await execute_memory_update_job(
        payload=payload, runtime=runtime, build_agent=_builder(agent)
    )

    with sqlite3.connect(runtime.db_path) as connection:
        revisions = connection.execute(_REVISIONS).fetchall()
        completed = connection.execute(_COMPLETED, (payload["process_id"],)).fetchone()
    assert len(agent.contexts) == 1
    assert [[item.item_id for item in run.due] for run in agent.looked_back] == [
        ["suggestion-1"]
    ]
    assert completed == (1,)
    assert revisions == [
        ("agent_experience", 1),
        ("fact", 1),
        ("long_term_insight", 2),
    ]
    assert _due_later(runtime) == []


class _Stop(BaseException):
    """The process stopped mid-run."""


class _AgentThatStopsInTheLookBack(_ScriptedMemoryAgent):
    async def look_back_on_outcomes(
        self,
        request: OutcomesLookBackRequest,
        *,
        tool_definitions: tuple[ReactToolDefinition, ...],
        required_fixes: Callable[[], str],
        tool_results_path: Path,
        db_path: Path,
    ) -> LookBackResult:
        raise _Stop


def _stop(*_args: object, **_kwargs: object) -> None:
    raise _Stop


@pytest.mark.asyncio
@pytest.mark.parametrize("stops", ["after_the_update", "before_the_statuses"])
async def test_a_run_stopped_before_its_look_back_ended_leaves_its_items_due(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stops: str
) -> None:
    """The next run, even right after this one, looks back on them again."""
    runtime = _bootstrap(tmp_path)
    _deliver_suggestion(runtime)
    payload = _claimed_payload(runtime)
    edits = (("insights/patterns.md", "# Patterns\n\n- One run per user.\n"),)
    agent = (
        _AgentThatStopsInTheLookBack(edits)
        if stops == "after_the_update"
        else _ScriptedMemoryAgent(edits)
    )
    agent.look_back_edits = (("insights/help.md", "# Help\n\n- Moved.\n"),)
    agent.look_back_statuses = (
        OutcomeStatus(kind="suggestion", item_id="suggestion-1", expected_by=None),
    )
    if stops == "before_the_statuses":
        monkeypatch.setattr(
            memory_outcomes_look_back, "record_outcome_statuses_in_connection", _stop
        )

    with pytest.raises(_Stop):
        await execute_memory_update_job(
            payload=payload, runtime=runtime, build_agent=_builder(agent)
        )

    with sqlite3.connect(runtime.db_path) as connection:
        revisions = connection.execute(_REVISIONS).fetchall()
        completed = connection.execute(_COMPLETED, (payload["process_id"],)).fetchone()
    assert completed == (1,)
    assert revisions == [("long_term_insight", 1 if stops == "after_the_update" else 2)]
    assert _due_at(runtime, timedelta(hours=1)) == ["suggestion-1"]


class _AgentThatReplacesTheRoute(_ScriptedMemoryAgent):
    """Ends its run on a different account than it started on."""

    def __init__(self, db_path: Path) -> None:
        super().__init__(())
        self._db_path = db_path

    async def update(
        self,
        context: MemoryUpdateContext,
        *,
        tool_definitions: tuple[ReactToolDefinition, ...],
        required_fixes: Callable[[], str],
        tool_results_path: Path,
        db_path: Path,
    ) -> MemoryUpdateAgentResult:
        del context, tool_definitions, required_fixes, tool_results_path, db_path
        # A second sign-in of the same account is a new cloud identity.
        import_desktop_session(
            db_path=self._db_path,
            busy_timeout_ms=BUSY_TIMEOUT_MS,
            user_id=USER_ID,
            desktop_access_token="header.payload.signature",
            expires_at="2099-08-16T00:00:00Z",
            session_version="2",
        )
        return MemoryUpdateAgentResult(applied_memory_request_ids=())


@pytest.mark.asyncio
async def test_a_run_that_ends_on_a_replaced_route_publishes_no_memory(
    tmp_path: Path,
) -> None:
    """Every edit stays in the run-only workspace and the job starts over."""
    runtime = _bootstrap(tmp_path)
    payload = _claimed_payload(runtime)
    register_logged_out_owner("local-owner")
    mark_configured()

    try:
        with bind_job_route_identity(
            job_id=payload["job_id"],
            process_id=payload["process_id"],
            process_pending_status="enqueued",
            db_path=runtime.db_path,
            busy_timeout_ms=BUSY_TIMEOUT_MS,
            requeue_on_change=True,
        ):
            with pytest.raises(DeferredLocalJob):
                await execute_memory_update_job(
                    payload=payload,
                    runtime=runtime,
                    build_agent=_builder(_AgentThatReplacesTheRoute(runtime.db_path)),
                )
    finally:
        reset_logged_out_owner()

    with sqlite3.connect(runtime.db_path) as connection:
        heads = connection.execute(
            """
            SELECT nodes.source_type
            FROM memory_nodes AS nodes
            JOIN memory_revisions AS revisions
              ON revisions.revision_id = nodes.current_revision_id
            """
        ).fetchall()
        completed = connection.execute(
            """
            SELECT COUNT(*) FROM process_events
            WHERE process_id = ? AND event_name = 'memory_update_completed'
            """,
            (payload["process_id"],),
        ).fetchone()
        job_row = connection.execute(
            "SELECT status, claimed_by FROM jobs WHERE job_id = ?",
            (payload["job_id"],),
        ).fetchone()
    assert heads == []
    assert completed == (0,)
    assert job_row == ("queued", None)


class _AgentThatMustNotRun(_ScriptedMemoryAgent):
    async def update(
        self,
        context: MemoryUpdateContext,
        *,
        tool_definitions: tuple[ReactToolDefinition, ...],
        required_fixes: Callable[[], str],
        tool_results_path: Path,
        db_path: Path,
    ) -> MemoryUpdateAgentResult:
        raise AssertionError("a run with every input deleted has nothing to read")


@pytest.mark.asyncio
async def test_a_run_whose_every_action_was_deleted_completes_as_a_no_op(
    tmp_path: Path,
) -> None:
    runtime = _bootstrap(tmp_path)
    payload = _claimed_payload(runtime)
    payload["short_insight_ids"] = []
    payload["action_terminals"] = [
        {
            "source_id": "action-deleted",
            "action_id": "action-deleted",
            "action_completed_at": TRIGGER_AT,
            "turn_start_step_number": 1,
            "turn_end_step_number": 2,
            "action_prompt_name": "action/executing",
            "action_prompt_version": "1.0",
        }
    ]

    await execute_memory_update_job(
        payload=payload, runtime=runtime, build_agent=_builder(_AgentThatMustNotRun(()))
    )

    with sqlite3.connect(runtime.db_path) as connection:
        completed = connection.execute(
            """SELECT payload_json FROM process_events
               WHERE process_id = ? AND event_name = 'memory_update_completed'""",
            (payload["process_id"],),
        ).fetchall()
        nodes = connection.execute("SELECT COUNT(*) FROM memory_nodes").fetchone()
    assert [json.loads(str(row[0])) for row in completed] == [{"published_sources": []}]
    assert nodes == (0,)


ACTION_ID = "action-1"


def _seed_remember_steps(
    runtime: LocalMemoryFileEditorRuntime,
    steps: tuple[tuple[str, int, str, str, str], ...],
) -> None:
    """Remember calls as (step_id, step_number, status, completed_at, note).

    A successful call left its note in memory, keyed by its step as the tool
    keys it.
    """

    with sqlite3.connect(runtime.db_path) as connection, connection:
        connection.execute(
            """INSERT INTO agent_actions(action_id,user_id,initial_user_message_id,
              execution_target_json,status,final_output,prompt_name,prompt_version,
              created_at,updated_at) VALUES (?,?,'message-1','{"kind":"scratch"}',
              'success','done','action','1',?,?)""",
            (ACTION_ID, USER_ID, TRIGGER_AT, TRIGGER_AT),
        )
        for step_id, step_number, status, completed_at, note in steps:
            connection.execute(
                """
                INSERT INTO agent_action_steps(
                    step_id, action_id, user_id, step_number, local_step_number,
                    short_step_id, step_type, step_name, status, tool_args,
                    started_at, completed_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'tool_execution', 'tool::remember',
                          ?, ?, ?, ?, ?)
                """,
                (
                    step_id,
                    ACTION_ID,
                    USER_ID,
                    step_number,
                    step_number,
                    f"S-{step_number}-TOOL",
                    status,
                    json.dumps({"tool_id": "remember", "args": {"note": note}}),
                    TRIGGER_AT,
                    completed_at,
                    TRIGGER_AT,
                ),
            )
    with open_memory_catalog_connection(
        db_path=runtime.db_path, busy_timeout_ms=BUSY_TIMEOUT_MS
    ) as connection:
        with immediate_transaction(connection):
            for step_id, _, status, _, note in steps:
                if status == "success":
                    register_inline_domain_memory(
                        connection=connection,
                        user_id=USER_ID,
                        source="memory_note",
                        source_record_id=f"{ACTION_ID}:{step_id}",
                        content=f"User request recorded in Action {ACTION_ID}: {note}\n",
                    )


def _with_turn(payload: MemoryUpdateJobPayload, start: int, end: int) -> None:
    payload["action_terminals"] = [
        {
            "source_id": f"{ACTION_ID}:{end}",
            "action_id": ACTION_ID,
            "action_completed_at": TRIGGER_AT,
            "turn_start_step_number": start,
            "turn_end_step_number": end,
            "action_prompt_name": "action",
            "action_prompt_version": "1",
        }
    ]


def _searchable_notes(runtime: LocalMemoryFileEditorRuntime) -> list[str]:
    with open_memory_catalog_connection(
        db_path=runtime.db_path, busy_timeout_ms=BUSY_TIMEOUT_MS
    ) as connection:
        results, _ = search_memory_catalog(
            connection=connection,
            user_id=USER_ID,
            run_id="action-2",
            keywords=("passphrase",),
            semantic=None,
            focus=parse_memory_search_focus("all"),
            center_time=None,
            radius_hours=None,
            limit=8,
        )
    return sorted(row["content"].rsplit(": ", 1)[1].strip() for row in results)


@pytest.mark.asyncio
async def test_only_the_final_successful_remember_calls_of_the_turn_are_rendered(
    tmp_path: Path,
) -> None:
    runtime = _bootstrap(tmp_path)
    payload = _claimed_payload(runtime)
    first, second = "2026-01-05T00:00:01Z", "2026-01-05T00:00:02Z"
    _seed_remember_steps(
        runtime,
        (
            ("before", 3, "success", first, "passphrase before"),
            ("retried-error", 5, "error", first, "passphrase first try"),
            ("retried-success", 5, "success", second, 'passphrase "second"\ntry'),
            ("superseded-success", 6, "success", first, "passphrase superseded"),
            ("superseded-error", 6, "error", second, "passphrase superseded"),
            ("after", 7, "success", first, "passphrase after"),
        ),
    )
    _with_turn(payload, 4, 6)
    agent = _ScriptedMemoryAgent(())

    await execute_memory_update_job(
        payload=payload, runtime=runtime, build_agent=_builder(agent)
    )

    (context,) = agent.contexts
    assert context.memory_request_ids == ("R1",)
    assert context.memory_requests == (
        f"- request_id: R1 (action_id: {ACTION_ID}, step S-5-TOOL) "
        'note: "passphrase \\"second\\"\\ntry"'
    )


def _seed_session_memory_steps(
    runtime: LocalMemoryFileEditorRuntime,
    steps: tuple[tuple[int, str, str], ...],
) -> None:
    """write_session_memory calls as (step_number, status, content)."""

    _seed_remember_steps(runtime, ())  # only the Action row
    with sqlite3.connect(runtime.db_path) as connection, connection:
        for step_number, status, content in steps:
            connection.execute(
                """
                INSERT INTO agent_action_steps(
                    step_id, action_id, user_id, step_number, local_step_number,
                    short_step_id, step_type, step_name, status, tool_args,
                    started_at, completed_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'tool_execution',
                          'tool::write_session_memory', ?, ?, ?, ?, ?)
                """,
                (
                    f"notes-{step_number}",
                    ACTION_ID,
                    USER_ID,
                    step_number,
                    step_number,
                    f"S-{step_number}-TOOL",
                    status,
                    json.dumps(
                        {
                            "tool_id": "write_session_memory",
                            "args": {"content": content},
                        }
                    ),
                    TRIGGER_AT,
                    TRIGGER_AT,
                    TRIGGER_AT,
                ),
            )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("steps", "expected"),
    [
        (
            (
                (2, "success", "earlier notes"),
                (5, "success", 'current "notes"\nline 2'),
                (6, "error", "rejected notes"),
                (7, "success", "notes after the turn"),
            ),
            'step S-5-TOOL) content: "current \\"notes\\"\\nline 2"',
        ),
        # Notes written in an earlier turn are still current at this turn's end.
        (((2, "success", "earlier notes"),), 'step S-2-TOOL) content: "earlier notes"'),
    ],
)
async def test_the_latest_successful_session_memory_by_the_turn_end_is_rendered(
    tmp_path: Path, steps: tuple[tuple[int, str, str], ...], expected: str
) -> None:
    runtime = _bootstrap(tmp_path)
    payload = _claimed_payload(runtime)
    _seed_session_memory_steps(runtime, steps)
    _with_turn(payload, 4, 6)
    agent = _ScriptedMemoryAgent(())

    await execute_memory_update_job(
        payload=payload, runtime=runtime, build_agent=_builder(agent)
    )

    (context,) = agent.contexts
    assert context.session_memories == f"- action_id: {ACTION_ID} ({expected}"


@pytest.mark.asyncio
async def test_a_run_hides_only_the_notes_it_rendered_and_reported_applied(
    tmp_path: Path,
) -> None:
    runtime = _bootstrap(tmp_path)
    payload = _claimed_payload(runtime)
    _seed_remember_steps(
        runtime,
        (
            ("applied", 4, "success", TRIGGER_AT, "passphrase applied"),
            ("unreported", 5, "success", TRIGGER_AT, "passphrase unreported"),
            ("outside", 8, "success", TRIGGER_AT, "passphrase outside"),
        ),
    )
    _with_turn(payload, 4, 6)
    # R3 is not a request of this run; the note past the turn stays out of reach.
    agent = _ScriptedMemoryAgent((), applied_memory_request_ids=("R1", "R3"))

    await execute_memory_update_job(
        payload=payload, runtime=runtime, build_agent=_builder(agent)
    )

    assert agent.contexts[0].memory_request_ids == ("R1", "R2")
    assert _searchable_notes(runtime) == [
        "passphrase outside",
        "passphrase unreported",
    ]
    # Deleting the conversation still takes every note, archived or not.
    delete_history_item(
        db_path=runtime.db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        artifact_root=runtime.artifact_root,
        user_id=USER_ID,
        kind="conversation",
        item_id=ACTION_ID,
    )
    with sqlite3.connect(runtime.db_path) as connection:
        notes = connection.execute(
            "SELECT COUNT(*) FROM memory_nodes WHERE source_type = 'memory_note'"
        ).fetchone()
    assert notes == (0,)


class _AgentThatFails(_ScriptedMemoryAgent):
    async def update(
        self,
        context: MemoryUpdateContext,
        *,
        tool_definitions: tuple[ReactToolDefinition, ...],
        required_fixes: Callable[[], str],
        tool_results_path: Path,
        db_path: Path,
    ) -> MemoryUpdateAgentResult:
        raise RuntimeError("Memory update ReAct loop failed")


@pytest.mark.asyncio
async def test_a_failed_run_hides_no_note(tmp_path: Path) -> None:
    runtime = _bootstrap(tmp_path)
    payload = _claimed_payload(runtime)
    _seed_remember_steps(
        runtime, (("applied", 4, "success", TRIGGER_AT, "passphrase kept"),)
    )
    _with_turn(payload, 4, 6)

    with pytest.raises(RuntimeError, match="ReAct loop failed"):
        await execute_memory_update_job(
            payload=payload,
            runtime=runtime,
            build_agent=_builder(
                _AgentThatFails((), applied_memory_request_ids=("R1",))
            ),
        )

    assert _searchable_notes(runtime) == ["passphrase kept"]
