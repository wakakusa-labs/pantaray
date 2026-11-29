"""One unified Memory run from a pending trigger to its published heads."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest

from pantaray_agents.agents.memory_agent import MemoryUpdateAgentResult
from pantaray_agents.agents.memory_file_editor.runner import MemoryEditorConversation
from pantaray_agents.conversation.loop import ConversationTurnsExhausted
from pantaray_agents.local_runtime.action_conversation.history_deletion import (
    delete_history_item,
)
from pantaray_agents.local_runtime.hooks.events import ActivitySummaryRecorded
from pantaray_agents.local_runtime.hooks.inbox import SqliteHookInbox, record_event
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
    DueOutcome,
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
from pantaray_agents.schema.agent.base import JSONValue
from pantaray_agents.schema.agent.memory_update import MemoryUpdateContext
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
# The scripted agents look back without continuing a real conversation.
_NO_CONVERSATION = cast(MemoryEditorConversation, object())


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
        self.looked_back: list[tuple[DueOutcome, ...]] = []
        self.look_back_edits: tuple[tuple[str, str], ...] = ()
        self.look_back_statuses: tuple[OutcomeStatus, ...] = ()
        self.look_back_fails = False
        self._draft_revision = ""

    async def update(
        self,
        context: MemoryUpdateContext,
        *,
        tool_definitions: tuple[ReactToolDefinition, ...],
        tool_results_path: Path,
        db_path: Path,
    ) -> MemoryUpdateAgentResult:
        del tool_results_path, db_path
        self.contexts.append(context)
        self._draft_revision = context.draft_revision
        await self._write(self._edits, tool_definitions)
        return MemoryUpdateAgentResult(
            applied_memory_request_ids=self.applied_memory_request_ids,
            conversation=_NO_CONVERSATION,
        )

    async def look_back_on_outcomes(
        self,
        conversation: MemoryEditorConversation,
        due: tuple[DueOutcome, ...],
        *,
        tool_definitions: tuple[ReactToolDefinition, ...],
        now: datetime,
    ) -> tuple[OutcomeStatus, ...]:
        del conversation, now
        self.looked_back.append(due)
        await self._write(self.look_back_edits, tool_definitions)
        if self.look_back_fails:
            raise ConversationTurnsExhausted("no completed")
        return self.look_back_statuses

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
                INSERT INTO activity_summaries(
                    summary_id, user_id, summary_type, period_start, period_end,
                    summary, status, prompt_name, prompt_version,
                    created_at, updated_at
                ) VALUES ('summary-1', ?, '24h', '2026-01-04T00:00:00Z', ?,
                          'Shipped the unified memory run.', 'success',
                          'activity_summary', '1.0', ?, ?)
                """,
                (USER_ID, TRIGGER_AT, TRIGGER_AT, TRIGGER_AT),
            )
            record_event(
                connection,
                user_id=USER_ID,
                event=ActivitySummaryRecorded(
                    summary_id="summary-1", summary_type="24h"
                ),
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
    assert payload["summary_ids"] == ["summary-1"]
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


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
async def test_the_look_back_writes_into_the_runs_one_publication(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, fails: bool
) -> None:
    """Its edits and statuses go out with the update's; a failed one's are
    dropped."""
    runtime = _bootstrap(tmp_path)
    _deliver_suggestion(runtime)
    payload = _claimed_payload(runtime)
    agent = _ScriptedMemoryAgent(
        (("facts/tooling.md", "# Tooling\n\n- Ships runs.\n"),)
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

    with open_memory_catalog_connection(
        db_path=runtime.db_path, busy_timeout_ms=BUSY_TIMEOUT_MS
    ) as connection:
        # A later run, past the next checkpoints, sees the status this one left.
        due_later = load_due_outcomes(
            connection,
            user_id=USER_ID,
            enqueued_at=format_utc_iso(DISPATCH_AT + timedelta(days=60)),
        )
    with sqlite3.connect(runtime.db_path) as connection:
        revisions = connection.execute(
            """SELECT nodes.source_type, COUNT(*) FROM memory_nodes AS nodes
               JOIN memory_revisions AS revisions ON revisions.node_id = nodes.node_id
               WHERE nodes.current_revision_id IS NOT NULL
               GROUP BY nodes.source_type ORDER BY nodes.source_type"""
        ).fetchall()
        completed = connection.execute(
            """SELECT COUNT(*) FROM process_events
               WHERE process_id = ? AND event_name = 'memory_update_completed'""",
            (payload["process_id"],),
        ).fetchone()
    assert [[item.item_id for item in due] for due in agent.looked_back] == [
        ["suggestion-1"]
    ]
    # One revision each: the look-back's edit went out with the update's.
    assert revisions == (
        [("fact", 1)] if fails else [("fact", 1), ("long_term_insight", 1)]
    )
    assert completed == (1,)
    assert [item.item_id for item in due_later] == (
        [] if not fails else ["suggestion-1"]
    )
    assert ("MEMORY_OUTCOMES_LOOK_BACK_FAILED" in caplog.text) == fails


@pytest.mark.asyncio
async def test_a_failed_look_back_publishes_the_update_without_its_partial_edits(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    runtime = _bootstrap(tmp_path)
    _deliver_suggestion(runtime)
    payload = _claimed_payload(runtime)
    kept, replacing = derived_experience_ids(payload["job_id"])[:2]
    agent = _ScriptedMemoryAgent(
        (
            ("facts/tooling.md", "# Tooling\n\n- Ships runs.\n"),
            (
                experience_entry_path(kept),
                render_agent_experience_markdown(_experience_content(kept)),
            ),
        )
    )
    # Replacing a lesson is a write and a delete; the look-back stops between
    # them, which publication would reject as a still-active superseded entry.
    agent.look_back_edits = (
        (
            experience_entry_path(replacing),
            render_agent_experience_markdown(
                _experience_content(replacing).model_copy(
                    update={"supersedes_experience_ids": (kept,)}
                )
            ),
        ),
    )
    agent.look_back_fails = True

    await execute_memory_update_job(
        payload=payload, runtime=runtime, build_agent=_builder(agent)
    )

    with sqlite3.connect(runtime.db_path) as connection:
        revisions = connection.execute(
            """SELECT nodes.source_type, COUNT(*) FROM memory_nodes AS nodes
               JOIN memory_revisions AS revisions ON revisions.node_id = nodes.node_id
               WHERE nodes.current_revision_id IS NOT NULL
               GROUP BY nodes.source_type ORDER BY nodes.source_type"""
        ).fetchall()
        entries = connection.execute(
            """SELECT DISTINCT fragments.source_path FROM memory_fragments AS fragments
               JOIN memory_nodes AS nodes
                 ON nodes.current_revision_id = fragments.revision_id
               WHERE nodes.source_type = 'agent_experience'
                 AND fragments.source_path LIKE '%entries/%'"""
        ).fetchall()
    assert revisions == [("agent_experience", 1), ("fact", 1)]
    assert [path for (path,) in entries] == [experience_entry_path(kept)]
    assert "MEMORY_OUTCOMES_LOOK_BACK_FAILED" in caplog.text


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
        tool_results_path: Path,
        db_path: Path,
    ) -> MemoryUpdateAgentResult:
        del context, tool_definitions, tool_results_path, db_path
        # A second sign-in of the same account is a new cloud identity.
        import_desktop_session(
            db_path=self._db_path,
            busy_timeout_ms=BUSY_TIMEOUT_MS,
            user_id=USER_ID,
            desktop_access_token="header.payload.signature",
            expires_at="2099-08-16T00:00:00Z",
            session_version="2",
        )
        return MemoryUpdateAgentResult(
            applied_memory_request_ids=(), conversation=_NO_CONVERSATION
        )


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
    payload["summary_ids"] = []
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
