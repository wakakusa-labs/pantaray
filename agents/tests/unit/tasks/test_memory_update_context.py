from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pantaray_agents.hooks.definitions import HookDefinition
from pantaray_agents.local_runtime.memory_catalog.artifact_domain_publication import (
    FactArtifactPublication,
    publish_fact_artifact,
)
from pantaray_agents.local_runtime.memory_catalog.connection import (
    open_memory_catalog_connection,
)
from pantaray_agents.local_runtime.memory_catalog.memory_indexes import (
    project_instruction_path,
)
from pantaray_agents.local_runtime.memory_catalog.memory_run_binding import (
    MEMORY_RUN_MAX_NEW_EXPERIENCES,
    MemoryRunActionEvidence,
    derived_experience_ids,
    memory_run_binding_from_payload,
)
from pantaray_agents.local_runtime.memory_catalog.run_workspace import (
    MemoryRunWorkspaceScope,
)
from pantaray_agents.local_runtime.runtime.action_feedback_queue import (
    parse_action_feedback_job_payload_json,
)
from pantaray_agents.local_runtime.runtime.job_claim import claim_next_pending_job
from pantaray_agents.local_runtime.runtime.job_enqueue import (
    enqueue_local_job_with_connection,
)
from pantaray_agents.local_runtime.runtime.job_types import (
    LOCAL_ACTION_FEEDBACK_JOB_TYPE,
    LOCAL_MEMORY_UPDATE_JOB_TYPE,
)
from pantaray_agents.local_runtime.runtime.memory_update_progress import (
    append_memory_category_published_in_connection,
)
from pantaray_agents.local_runtime.runtime.memory_update_queue import (
    build_local_memory_update_enqueue_request,
)
from pantaray_agents.local_runtime.storage.migrations import (
    apply_migrations,
    load_default_migrations,
)
from pantaray_agents.local_runtime.storage.transactions import immediate_transaction
from pantaray_agents.local_runtime.tooling.memory_file_editor import (
    LocalMemoryFileEditorRuntime,
)
from pantaray_agents.local_runtime.tooling.repository.workspace_settings import (
    create_workspace_folder,
    create_workspace_project,
)
from pantaray_agents.schema.agent.action_message import (
    ActionProjectRef,
    ActionUserMessageInput,
)
from pantaray_agents.schema.agent.action_message_codec import (
    render_action_user_request_text,
)
from pantaray_agents.schema.agent.base import JSONValue
from pantaray_agents.tasks.action_user_message import serialize_action_user_message
from pantaray_agents.tasks.memory_update_context import (
    derived_first_fact_id,
    prepare_memory_update_run,
)
from pantaray_agents.tasks.types import (
    MemoryUpdateActionTerminal,
    MemoryUpdateJobPayload,
)
from pantaray_agents.tools.contract import ReactToolCall, ToolCallEnvelope

from ..local_runtime import test_action_feedback_evidence as feedback_fixture
from ..local_runtime.memory_update_hook import Tick, memory_payloads
from ..local_runtime.memory_update_hook import tick as tick
from ..local_runtime.test_action_feedback_evidence import (
    _BUSY_TIMEOUT_MS,
    _USER,
    _adopt_quoted_correction,
    _feedback_tick,
)
from ..local_runtime.test_action_feedback_evidence import feedback_hook as feedback_hook
from ..local_runtime.test_action_feedback_evidence import runtime as runtime
from ..local_runtime.test_verified_feedback_memory import _FEEDBACK, _record, _repair

BUSY_TIMEOUT_MS = 1_000
USER_ID = "user-1"
JOB_ID = "job-1"
PROCESS_ID = "process-1"
NOW = "2026-09-07T00:00:00Z"


def _bootstrap(db_path: Path) -> None:
    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        migrations=load_default_migrations(),
    )
    with sqlite3.connect(db_path) as connection:
        connection.row_factory = sqlite3.Row
        with immediate_transaction(connection):
            connection.execute(
                """
                INSERT INTO users(user_id, ui_language, created_at, updated_at)
                VALUES (?, 'ja', ?, ?)
                """,
                (USER_ID, NOW, NOW),
            )
            connection.execute(
                """
                INSERT INTO agent_insights(
                    insight_id, user_id, status, short_term_insight_data, facts,
                    prompt_name, prompt_version, created_at, updated_at
                ) VALUES ('insight-1', ?, 'success', 'Prefers uv over pip.', '',
                          'insight', '1.0', ?, ?)
                """,
                (USER_ID, NOW, NOW),
            )
            connection.execute(
                """
                INSERT INTO processes(
                    process_id, user_id, kind, status, started_at, updated_at,
                    heartbeat_at, next_event_seq
                ) VALUES (?, ?, 'memory', 'running', ?, ?, ?, 1)
                """,
                (PROCESS_ID, USER_ID, NOW, NOW, NOW),
            )
            # The Action the terminals name; a deleted one is skipped.
            connection.execute(
                """
                INSERT INTO agent_actions(
                    action_id, user_id, initial_user_message_id,
                    execution_target_json, status, final_output, prompt_name,
                    prompt_version, created_at, updated_at
                ) VALUES ('action-1', ?, 'message-1', '{"kind":"scratch"}',
                          'success', 'done', 'action', '1', ?, ?)
                """,
                (USER_ID, NOW, NOW),
            )


def _payload() -> MemoryUpdateJobPayload:
    return {
        "job_id": JOB_ID,
        "process_id": PROCESS_ID,
        "user_id": USER_ID,
        "enqueued_at": NOW,
        "short_insight_ids": ["insight-1"],
        "action_terminals": [],
    }


def _runtime(tmp_path: Path) -> LocalMemoryFileEditorRuntime:
    return LocalMemoryFileEditorRuntime(
        artifact_root=tmp_path / "artifacts",
        db_path=tmp_path / "runtime.db",
        busy_timeout_ms=BUSY_TIMEOUT_MS,
    )


def test_prepare_opens_every_category_and_inlines_derived_evidence(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path)
    _bootstrap(runtime.db_path)

    with MemoryRunWorkspaceScope() as scope:
        prepared = prepare_memory_update_run(
            runtime=runtime, payload=_payload(), workspace_scope=scope
        )

    assert prepared.editable_sources == (
        "fact",
        "long_term_insight",
        "agent_experience",
    )
    assert prepared.router.editable_policy.allowed_globs == (
        "facts/**",
        "insights/**",
        "agent_experience/entries/*.md",
    )
    assert "Prefers uv over pip." in prepared.context.short_term_insights
    assert prepared.context.action_turns == ""
    assert prepared.context.new_experience_ids == derived_experience_ids(JOB_ID)
    paths = tuple(document.source_path for document in prepared.router.draft.documents)
    assert paths == (
        "facts/index.md",
        "insights/index.md",
        "agent_experience/index.md",
    )
    tool_names = {definition.name for definition in prepared.tool_definitions}
    assert {"memory_search", "memory_sql"} <= tool_names
    # Without an Action terminal the run has no Action history to read.
    assert "history_fetch" not in tool_names


def test_a_category_this_job_already_published_is_not_reopened(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path)
    _bootstrap(runtime.db_path)
    with open_memory_catalog_connection(
        db_path=runtime.db_path, busy_timeout_ms=BUSY_TIMEOUT_MS
    ) as connection:
        with connection:
            append_memory_category_published_in_connection(
                connection=connection,
                process_id=PROCESS_ID,
                source="fact",
                revision_id="rev-1",
                created_at=NOW,
            )

    with MemoryRunWorkspaceScope() as scope:
        prepared = prepare_memory_update_run(
            runtime=runtime, payload=_payload(), workspace_scope=scope
        )

    assert prepared.editable_sources == ("long_term_insight", "agent_experience")
    assert all(
        not document.source_path.startswith("facts/")
        for document in prepared.router.draft.documents
    )


def test_a_published_experience_category_offers_no_new_entry_ids(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path)
    _bootstrap(runtime.db_path)
    with open_memory_catalog_connection(
        db_path=runtime.db_path, busy_timeout_ms=BUSY_TIMEOUT_MS
    ) as connection:
        with connection:
            append_memory_category_published_in_connection(
                connection=connection,
                process_id=PROCESS_ID,
                source="agent_experience",
                revision_id="rev-1",
                created_at=NOW,
            )

    with MemoryRunWorkspaceScope() as scope:
        prepared = prepare_memory_update_run(
            runtime=runtime, payload=_payload(), workspace_scope=scope
        )

    assert prepared.editable_sources == ("fact", "long_term_insight")
    assert prepared.context.new_experience_ids == ()


def test_the_next_run_sees_the_published_index_and_its_overview(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path)
    _bootstrap(runtime.db_path)
    facts_index = (
        "# Facts\n\n## Overview\nThe user builds Pantaray.\n\n## Wakakusa\n- Pantaray\n"
    )
    first: MemoryUpdateJobPayload = {
        **_payload(),
        "job_id": "job-0",
        "process_id": "process-0",
    }
    enqueue_local_job_with_connection(
        db_path=str(runtime.db_path),
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        request=build_local_memory_update_enqueue_request(first),
    )
    assert claim_next_pending_job(
        db_path=str(runtime.db_path),
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        job_type=LOCAL_MEMORY_UPDATE_JOB_TYPE,
        owner_user_id=USER_ID,
        claimed_by="worker-1",
        process_running_status="running",
        expected_process_pending_status="enqueued",
    )
    with MemoryRunWorkspaceScope() as scope:
        prepared = prepare_memory_update_run(
            runtime=runtime, payload=first, workspace_scope=scope
        )
        assert (prepared.context.facts_index, prepared.context.insights_index) == (
            "",
            "",
        )
        assert prepared.context.overview_request.count("has no overview yet") == 2
        prepared.router.replace_document(
            expected_revision=prepared.router.draft.draft_revision,
            path="facts/index.md",
            expected_text="",
            content=facts_index,
        )
        publish_fact_artifact(
            db_path=runtime.db_path,
            busy_timeout_ms=runtime.busy_timeout_ms,
            artifact_root=runtime.artifact_root,
            publication=FactArtifactPublication(
                user_id=USER_ID,
                fact_id=prepared.fact_id,
                memory_run=memory_run_binding_from_payload(first),
                draft=next(
                    route.session.draft
                    for route in prepared.router.routes
                    if route.source == "fact"
                ),
                prompt_name="memory_update",
                prompt_version="1.0",
                source_insight_ids=("insight-1",),
                created_at=NOW,
            ),
        )

    with MemoryRunWorkspaceScope() as scope:
        later = prepare_memory_update_run(
            runtime=runtime, payload=_payload(), workspace_scope=scope
        )

    assert later.context.facts_index == facts_index
    assert later.context.insights_index == ""
    assert later.context.overview_request == (
        "Besides the updates this run's evidence calls for, `insights/index.md`"
        " has no overview yet: write its `## Overview` too, from the index and"
        " the files it names."
    )


def test_action_terminals_expose_scoped_history_tools(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    _bootstrap(runtime.db_path)
    payload = _payload()
    payload["action_terminals"] = [
        {
            "source_id": "turn-1",
            "action_id": "action-1",
            "action_completed_at": NOW,
            "turn_start_step_number": 1,
            "turn_end_step_number": 4,
            "action_prompt_name": "action",
            "action_prompt_version": "2.0",
        }
    ]

    with MemoryRunWorkspaceScope() as scope:
        prepared = prepare_memory_update_run(
            runtime=runtime, payload=payload, workspace_scope=scope
        )

    assert "action-1" in prepared.context.action_turns
    assert "steps 1-4," in prepared.context.action_turns
    fetch = next(
        definition
        for definition in prepared.tool_definitions
        if definition.name == "history_fetch"
    )
    properties = fetch.request_schema["properties"]
    assert isinstance(properties, dict)
    assert properties["action_id"] == {"type": "string", "enum": ["action-1"]}


def _insert_user_step(db_path: Path, *, step_number: int, text: str) -> None:
    message = ActionUserMessageInput(message_id=f"message-{step_number}", content=text)
    with sqlite3.connect(db_path) as connection, connection:
        connection.execute(
            """
            INSERT INTO agent_action_steps(
                step_id, action_id, user_id, step_number, local_step_number,
                short_step_id, step_type, step_name, status, goal_handle,
                retry_count, prompt_tokens, completion_tokens, user_message_id,
                user_message_json, user_request_text, accepted_sequence,
                adopted_process_id, started_at, completed_at, created_at
            ) VALUES (?, 'action-1', ?, ?, ?, ?, 'user_request', 'user_request',
                      'success', 'S', 0, 0, 0, ?, ?, ?, ?, 'action-process', ?, ?, ?)
            """,
            (
                f"step-{step_number}",
                USER_ID,
                step_number,
                step_number,
                f"S-{step_number}-USER",
                message.message_id,
                serialize_action_user_message(message),
                render_action_user_request_text(message),
                step_number,
                NOW,
                NOW,
                NOW,
            ),
        )


def _turn(start: int, end: int, revision_id: str | None) -> MemoryUpdateActionTerminal:
    terminal: MemoryUpdateActionTerminal = {
        "source_id": f"action-1:{end}",
        "action_id": "action-1",
        "action_completed_at": f"2026-09-07T00:00:0{end // 3}Z",
        "turn_start_step_number": start,
        "turn_end_step_number": end,
        "action_prompt_name": "action",
        "action_prompt_version": f"{end // 3}.0",
    }
    if revision_id is not None:
        terminal["source_action_revision_id"] = revision_id
    return terminal


def _tool_call(name: str, **args: JSONValue) -> ReactToolCall:
    return ReactToolCall(
        tool_name=name,
        tool_args=dict(args),
        tool_call_envelope=ToolCallEnvelope(tool_id=name, reason=None, args=dict(args)),
    )


async def test_every_turn_one_run_coalesced_for_an_action_stays_readable(
    tmp_path: Path,
) -> None:
    # A run that queued while another was running carries several turns of one
    # Action; the user's request in an earlier turn must stay in reach.
    runtime = _runtime(tmp_path)
    _bootstrap(runtime.db_path)
    with sqlite3.connect(runtime.db_path) as connection, connection:
        connection.execute(
            """
            INSERT INTO processes(
                process_id, user_id, kind, status, action_id, next_event_seq,
                started_at, updated_at, heartbeat_at
            ) VALUES ('action-process', ?, 'action', 'running', 'action-1', 1,
                      ?, ?, ?)
            """,
            (USER_ID, NOW, NOW, NOW),
        )
    for step_number, text in (
        (1, "Remember the first request"),
        (4, "second"),
        (7, "third"),
    ):
        _insert_user_step(runtime.db_path, step_number=step_number, text=text)
    payload = _payload()
    payload["action_terminals"] = [
        _turn(1, 3, "rev-1"),
        _turn(4, 6, "rev-2"),
        _turn(7, 9, "rev-3"),
    ]

    with MemoryRunWorkspaceScope() as scope:
        prepared = prepare_memory_update_run(
            runtime=runtime, payload=payload, workspace_scope=scope
        )

    (listed,) = prepared.context.action_turns.splitlines()
    assert listed.startswith("- action_id: action-1 ")
    assert listed.endswith(", steps 1-9, prompt action@3.0)")
    tools = {definition.name: definition for definition in prepared.tool_definitions}
    fetched = await tools["history_fetch"].execute(
        _tool_call("history_fetch", action_id="action-1", refs=["S-1-USER"]), 1
    )
    assert fetched.status == "success"
    assert "Remember the first request" in json.dumps(fetched.output)
    found = await tools["search_action_steps"].execute(
        _tool_call("search_action_steps", action_id="action-1", query="Remember"), 1
    )
    assert found.status == "success"
    assert isinstance(found.output, dict)
    matches = found.output["matches"]
    assert isinstance(matches, list)
    assert [match["short_step_id"] for match in matches] == ["S-1-USER"]
    # The Action still cites one revision: the newest turn's.
    assert memory_run_binding_from_payload(payload).action_evidence == (
        MemoryRunActionEvidence(
            action_id="action-1", source_action_revision_id="rev-3"
        ),
    )


async def test_a_later_turn_starts_at_its_new_steps_and_reaches_back_to_step_1(
    tmp_path: Path,
) -> None:
    # "Remember this" in a later turn only makes sense against the request
    # that started the Action, which an earlier memory run already recorded.
    runtime = _runtime(tmp_path)
    _bootstrap(runtime.db_path)
    with sqlite3.connect(runtime.db_path) as connection, connection:
        connection.execute(
            """
            INSERT INTO processes(
                process_id, user_id, kind, status, action_id, next_event_seq,
                started_at, updated_at, heartbeat_at
            ) VALUES ('action-process', ?, 'action', 'running', 'action-1', 1,
                      ?, ?, ?)
            """,
            (USER_ID, NOW, NOW, NOW),
        )
    for step_number, text in (
        (1, "Draft the launch plan"),
        (4, "Remember to keep the launch plan short"),
        (7, "Launch plan follow-up still in progress"),
    ):
        _insert_user_step(runtime.db_path, step_number=step_number, text=text)
    payload = _payload()
    payload["action_terminals"] = [_turn(4, 6, "rev-2")]

    with MemoryRunWorkspaceScope() as scope:
        prepared = prepare_memory_update_run(
            runtime=runtime, payload=payload, workspace_scope=scope
        )

    assert ", steps 4-6, " in prepared.context.action_turns
    tools = {definition.name: definition for definition in prepared.tool_definitions}

    async def refs(name: str, key: str, **args: JSONValue) -> list[JSONValue]:
        result = await tools[name].execute(
            _tool_call(name, action_id="action-1", **args), 1
        )
        assert isinstance(result.output, dict)
        items = result.output[key]
        assert isinstance(items, list)
        return [item["short_step_id"] for item in items if isinstance(item, dict)]

    # The run starts at the steps it records; step 7 is past the bound.
    assert await refs("list_action_steps", "steps") == ["S-4-USER"]
    assert await refs("search_action_steps", "matches", query="launch") == ["S-4-USER"]
    assert await refs("list_action_steps", "steps", from_step=1) == [
        "S-1-USER",
        "S-4-USER",
    ]
    assert await refs(
        "search_action_steps", "matches", query="launch", from_step=1
    ) == ["S-1-USER", "S-4-USER"]
    fetched = await tools["history_fetch"].execute(
        _tool_call("history_fetch", action_id="action-1", refs=["S-1-USER"]), 1
    )
    assert fetched.status == "success"
    assert "Draft the launch plan" in json.dumps(fetched.output)
    beyond = await tools["history_fetch"].execute(
        _tool_call("history_fetch", action_id="action-1", refs=["S-7-USER"]), 1
    )
    assert beyond.status == "error"


@pytest.mark.parametrize(
    ("revisions", "expected"),
    [
        # An error or cancel turn publishes no revision, so the Action's current
        # revision is still the one the earlier successful turn published.
        (("rev-1", "rev-2", None), "rev-2"),
        ((None, None, None), None),
    ],
)
def test_the_action_cites_the_newest_revision_its_turns_published(
    revisions: tuple[str | None, str | None, str | None], expected: str | None
) -> None:
    payload = _payload()
    payload["action_terminals"] = [
        _turn(1, 3, revisions[0]),
        _turn(4, 6, revisions[1]),
        _turn(7, 9, revisions[2]),
    ]

    assert memory_run_binding_from_payload(payload).action_evidence == (
        MemoryRunActionEvidence(
            action_id="action-1", source_action_revision_id=expected
        ),
    )


def test_the_first_fact_node_id_is_derived_from_the_job(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    _bootstrap(runtime.db_path)

    with MemoryRunWorkspaceScope() as scope:
        prepare_memory_update_run(
            runtime=runtime, payload=_payload(), workspace_scope=scope
        )

    with sqlite3.connect(runtime.db_path) as connection:
        row = connection.execute(
            """
            SELECT source_record_id FROM memory_nodes
            WHERE user_id = ? AND source_type = 'fact'
            """,
            (USER_ID,),
        ).fetchone()
    assert row == (derived_first_fact_id(JOB_ID),)


def test_derived_experience_ids_are_stable_per_job() -> None:
    assert derived_experience_ids(JOB_ID) == derived_experience_ids(JOB_ID)
    assert derived_experience_ids(JOB_ID)[0] != derived_experience_ids("job-2")[0]
    assert len(set(derived_experience_ids(JOB_ID))) == MEMORY_RUN_MAX_NEW_EXPERIENCES


def test_memory_receives_activity_details_for_each_short_insight(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path)
    _bootstrap(runtime.db_path)
    with sqlite3.connect(runtime.db_path) as connection:
        connection.execute(
            """
            INSERT INTO activity_logs(
                log_id, user_id, period_start, period_end, description, status,
                prompt_name, prompt_version, created_at, updated_at
            ) VALUES ('insight-1', ?, ?, ?, ?, 'success', 'insight', '2.2', ?, ?)
            """,
            (
                USER_ID,
                NOW,
                NOW,
                "Client requested the revised estimate by Friday.",
                NOW,
                NOW,
            ),
        )
        connection.execute(
            """
            INSERT INTO activity_logs(
                log_id, user_id, period_start, period_end, description, status,
                prompt_name, prompt_version, created_at, updated_at
            ) VALUES ('unselected', ?, '2026-09-06T23:45:00Z', ?, 'Unrelated private detail',
                      'success', 'insight', '2.2', ?, ?)
            """,
            (USER_ID, NOW, NOW, NOW),
        )
    with MemoryRunWorkspaceScope() as scope:
        prepared = prepare_memory_update_run(
            runtime=runtime, payload=_payload(), workspace_scope=scope
        )
    evidence = prepared.context.short_term_insights
    assert "Prefers uv over pip." in evidence
    assert "Client requested the revised estimate by Friday." in evidence
    assert "Objective Activity" in evidence
    assert "Unrelated private detail" not in evidence


@pytest.mark.usefixtures("tokyo_local_zone")
def test_memory_seed_evidence_shows_local_times(tmp_path: Path) -> None:
    # 21:50Z is already the next morning in Tokyo; Memory must see the 27th.
    late = "2026-09-26T21:50:00.000Z"
    runtime = _runtime(tmp_path)
    _bootstrap(runtime.db_path)
    with sqlite3.connect(runtime.db_path) as connection:
        connection.execute(
            """
            INSERT INTO agent_insights(
                insight_id, user_id, status, short_term_insight_data, facts,
                prompt_name, prompt_version, created_at, updated_at
            ) VALUES ('insight-late', ?, 'success', 'Late insight.', '',
                      'insight', '1.0', ?, ?)
            """,
            (USER_ID, late, late),
        )
        connection.execute(
            """
            INSERT INTO activity_logs(
                log_id, user_id, period_start, period_end, description, status,
                prompt_name, prompt_version, created_at, updated_at
            ) VALUES ('insight-late', ?, ?, '2026-09-26T21:54:00.000Z',
                      'Late activity.', 'success', 'insight', '2.2', ?, ?)
            """,
            (USER_ID, late, late, late),
        )
    payload = _payload()
    payload["short_insight_ids"] = ["insight-late"]
    payload["action_terminals"] = [
        {
            "source_id": "turn-1",
            "action_id": "action-1",
            "action_completed_at": late,
            "turn_start_step_number": 1,
            "turn_end_step_number": 4,
            "action_prompt_name": "action",
            "action_prompt_version": "2.0",
        }
    ]

    with MemoryRunWorkspaceScope() as scope:
        context = prepare_memory_update_run(
            runtime=runtime, payload=payload, workspace_scope=scope
        ).context

    assert context.local_time_note == "Times are local (Asia/Tokyo)."
    assert context.short_term_insights.startswith(
        "### short-term Insight insight-late (2026-09-27T06:50+09:00)\n"
    )
    assert (
        "#### Objective Activity (2026-09-27T06:50+09:00 - 2026-09-27T06:54+09:00)"
        in context.short_term_insights
    )
    assert "(completed at 2026-09-27T06:50+09:00, " in context.action_turns


@pytest.mark.parametrize(
    ("project_mentioned_in_follow_up", "ambiguous"),
    [(False, False), (True, False), (False, True)],
)
@pytest.mark.asyncio
async def test_verified_correction_retains_standing_instruction_outside_excerpt(
    runtime: Path,
    feedback_hook: HookDefinition,
    tick: Tick,
    monkeypatch: pytest.MonkeyPatch,
    project_mentioned_in_follow_up: bool,
    ambiguous: bool,
) -> None:
    project_name = "Workshop"
    project = create_workspace_project(
        db_path=runtime,
        busy_timeout_ms=_BUSY_TIMEOUT_MS,
        user_id=_USER,
        display_name=project_name,
        organization_ids=(),
        now=NOW,
    )
    root = (runtime.parent / "workshop").resolve()
    root.mkdir()
    create_workspace_folder(
        db_path=runtime,
        busy_timeout_ms=_BUSY_TIMEOUT_MS,
        user_id=_USER,
        real_path=root,
        display_name=project_name,
        organization_ids=(),
        project_ids=(project.project_id,),
        now=NOW,
    )

    other = (
        create_workspace_project(
            db_path=runtime,
            busy_timeout_ms=_BUSY_TIMEOUT_MS,
            user_id=_USER,
            display_name="Back Office",
            organization_ids=(),
            now=NOW,
        )
        if ambiguous
        else None
    )

    def submitted_message(**fields: object) -> ActionUserMessageInput:
        if fields["message_id"] == "original":
            names = (
                f"{project_name} and {other.display_name}" if other else project_name
            )
            fields["content"] = f"Write a proposal for {names}."
        content = str(fields["content"])
        refs: list[ActionProjectRef] = []
        if project_name in content:
            start = content.index(project_name)
            refs.append(
                ActionProjectRef(
                    project_id=project.project_id,
                    display_name=project_name,
                    paths=(str(root),),
                    start=start,
                    end=start + len(project_name),
                )
            )
        if other and other.display_name in content:
            start = content.index(other.display_name)
            refs.append(
                ActionProjectRef(
                    project_id=other.project_id,
                    display_name=other.display_name,
                    paths=(),
                    start=start,
                    end=start + len(other.display_name),
                )
            )
        fields["project_refs"] = tuple(refs)
        return ActionUserMessageInput.model_validate(fields)

    monkeypatch.setattr(feedback_fixture, "ActionUserMessageInput", submitted_message)
    scope = project_name if project_mentioned_in_follow_up else "this workspace"
    standing_instruction = f"Use this ordering for future estimates in {scope}."
    follow_up = f"{standing_instruction} {_FEEDBACK}"
    _, _, source_event_id = await _adopt_quoted_correction(
        runtime,
        commentary="Materials and labor have separate costs.",
        correction_text=follow_up,
    )
    _feedback_tick(runtime, feedback_hook)
    job = claim_next_pending_job(
        db_path=str(runtime),
        busy_timeout_ms=_BUSY_TIMEOUT_MS,
        job_type=LOCAL_ACTION_FEEDBACK_JOB_TYPE,
        owner_user_id=_USER,
        claimed_by="feedback-worker",
        process_running_status="running",
        expected_process_pending_status="enqueued",
    )
    assert job is not None
    feedback = parse_action_feedback_job_payload_json(job["payload_json"])
    _record(runtime, feedback, source_event_id, await _repair())
    tick(runtime, datetime.now(UTC))
    (memory_payload,) = memory_payloads(runtime)
    memory = LocalMemoryFileEditorRuntime(
        artifact_root=runtime.parent / "artifacts",
        db_path=runtime,
        busy_timeout_ms=_BUSY_TIMEOUT_MS,
    )

    with MemoryRunWorkspaceScope() as scope:
        prepared = prepare_memory_update_run(
            runtime=memory, payload=memory_payload, workspace_scope=scope
        )

    (line,) = prepared.context.action_turns.splitlines()[1:]
    evidence = json.loads(line.removeprefix("- "))
    assert evidence["user_message"] == follow_up
    assert evidence["correction_excerpt"] == _FEEDBACK
    assert project_name in prepared.context.workspace_context_prompt
    assert str(root) in prepared.context.workspace_context_prompt
    assert evidence["original_request_projects"].startswith(
        f"Referenced workspace projects:\n- {project_name}: {root}"
    )
    if other:
        assert other.display_name in evidence["original_request_projects"]
    expected_follow_up = (
        evidence["original_request_projects"]
        if project_mentioned_in_follow_up
        else None
    )
    assert evidence["follow_up_projects"] == expected_follow_up
    expected_path = project_instruction_path(project.project_id)
    assert evidence["standing_project_instruction_path"] == (
        None if other else expected_path
    )
    assert prepared.router.project_instruction_paths == (
        frozenset() if other else frozenset({expected_path})
    )
