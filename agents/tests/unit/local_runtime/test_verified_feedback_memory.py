from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pantaray_agents.agents.action_feedback.repair import (
    CANDIDATE_ANSWER_ID,
    ActionFeedbackRepairCase,
    RepairAttempt,
    RepairCandidate,
    VerifiedRepair,
    repair_action_feedback,
)
from pantaray_agents.agents.action_feedback.verification import (
    EvidenceRequirement,
    QualityReview,
    ReviewCriterion,
)
from pantaray_agents.agents.core.mixins.llm_tool_use_mixin import LlmToolCallTurn
from pantaray_agents.hooks.definitions import HookDefinition
from pantaray_agents.local_runtime.action_conversation.history_deletion import (
    delete_history_item,
)
from pantaray_agents.local_runtime.hooks import gates
from pantaray_agents.local_runtime.hooks.events import InsightRecorded
from pantaray_agents.local_runtime.hooks.inbox import SqliteHookInbox
from pantaray_agents.local_runtime.memory_catalog.agent_experience_content import (
    AgentExperienceContent,
    AgentExperienceScope,
    render_agent_experience_markdown,
)
from pantaray_agents.local_runtime.memory_catalog.draft import replace_draft_documents
from pantaray_agents.local_runtime.memory_catalog.models import MemoryDocument
from pantaray_agents.local_runtime.memory_catalog.run_workspace import (
    MemoryRunWorkspaceScope,
)
from pantaray_agents.local_runtime.runtime.action_feedback_outcome import (
    load_verified_action_feedback,
    record_verified_action_feedback_in_connection,
)
from pantaray_agents.local_runtime.runtime.action_feedback_queue import (
    ActionFeedbackJobPayload,
    parse_action_feedback_job_payload_json,
)
from pantaray_agents.local_runtime.runtime.action_messages import (
    StartedActionMessageResult,
)
from pantaray_agents.local_runtime.runtime.job_claim import (
    claim_next_pending_job,
    finalize_local_job,
)
from pantaray_agents.local_runtime.runtime.job_types import (
    LOCAL_ACTION_FEEDBACK_JOB_TYPE,
    LOCAL_MEMORY_UPDATE_JOB_TYPE,
)
from pantaray_agents.local_runtime.runtime.utc_timestamps import format_utc_iso
from pantaray_agents.local_runtime.storage.migrations import MigrationError
from pantaray_agents.local_runtime.storage.migrations.connection import (
    configure_connection,
)
from pantaray_agents.local_runtime.storage.transactions import immediate_transaction
from pantaray_agents.local_runtime.tooling.memory_file_editor import (
    LocalMemoryFileEditorRuntime,
)
from pantaray_agents.tasks.memory_update_completion import publish_memory_update_run
from pantaray_agents.tasks.memory_update_context import prepare_memory_update_run
from pantaray_llm.contracts.tool_use import LlmToolCall

from .memory_update_hook import Tick, finish_memory_jobs, memory_payloads, record
from .memory_update_hook import tick as tick
from .test_action_feedback_evidence import (
    _BUSY_TIMEOUT_MS,
    _OTHER_USER,
    _USER,
    _feedback_tick,
    _finish,
    _submit,
)
from .test_action_feedback_evidence import feedback_hook as feedback_hook
from .test_action_feedback_evidence import runtime as runtime

_FEEDBACK = "Put the total before the breakdown."
_STANDING_INSTRUCTION = "Use this same ordering for future estimates in this workspace."
_CANDIDATE = "Total: 15 credits. Materials: 9 credits. Labor: 6 credits."
_CRITERIA = (
    ReviewCriterion(
        "order",
        "Give the total before the itemized costs.",
        (EvidenceRequirement("candidate", "text"),),
    ),
)
_OBSERVATION = "The first sentence gives the total before the categories."
_RESULT_SHA256 = hashlib.sha256(b"synthetic delivery package").hexdigest()


async def _claim_feedback(
    db_path: Path, hook: HookDefinition
) -> tuple[ActionFeedbackJobPayload, str]:
    original = _submit("original", "List costs for the materials and labor.")
    assert isinstance(original, StartedActionMessageResult)
    terminal, prior_context = await _finish(
        db_path, original, output="Materials and labor are separate costs."
    )
    follow_up = _submit(
        "correction",
        f"{_STANDING_INSTRUCTION} {_FEEDBACK}",
        action_id=original.action_id,
    )
    assert isinstance(follow_up, StartedActionMessageResult)
    await _finish(
        db_path, follow_up, output="Cost breakdown.", prior_context=prior_context
    )
    _feedback_tick(db_path, hook)
    job = claim_next_pending_job(
        db_path=str(db_path),
        busy_timeout_ms=_BUSY_TIMEOUT_MS,
        job_type=LOCAL_ACTION_FEEDBACK_JOB_TYPE,
        owner_user_id=_USER,
        claimed_by="feedback-worker",
        process_running_status="running",
        expected_process_pending_status="enqueued",
    )
    assert job is not None
    return parse_action_feedback_job_payload_json(job["payload_json"]), terminal


async def _repair() -> VerifiedRepair:
    async def make_candidate(_attempt: RepairAttempt) -> RepairCandidate:
        return RepairCandidate(text=_CANDIDATE)

    async def judge(*, prompt: str, **_kwargs: object) -> LlmToolCallTurn:
        assert _CANDIDATE in prompt
        return LlmToolCallTurn(
            calls=(
                LlmToolCall(
                    call_id="quality",
                    name="submit_quality_review",
                    arguments={
                        "findings": [
                            {
                                "criterion_id": "order",
                                "status": "pass",
                                "reason": _OBSERVATION,
                                "citations": [
                                    {
                                        "evidence_id": CANDIDATE_ANSWER_ID,
                                        "modality": "text",
                                        "quote": "Total: 15 credits.",
                                    }
                                ],
                            },
                            {
                                "criterion_id": "delivery:copy_ready",
                                "status": "pass",
                                "reason": "The answer contains the requested breakdown only.",
                                "citations": [
                                    {
                                        "evidence_id": CANDIDATE_ANSWER_ID,
                                        "modality": "text",
                                        "quote": "Total: 15 credits.",
                                    }
                                ],
                            },
                        ]
                    },
                ),
            )
        )

    result = await repair_action_feedback(
        ActionFeedbackRepairCase(
            original_request="List costs for the materials and labor.",
            feedback=_FEEDBACK,
            criteria=_CRITERIA,
            evidence=(),
        ),
        make_candidate=make_candidate,
        send_tool_call=judge,
    )
    assert isinstance(result, VerifiedRepair)
    return result


def _record(
    db_path: Path,
    payload: ActionFeedbackJobPayload,
    terminal: str,
    repair: VerifiedRepair,
    *,
    result_sha256: str = _RESULT_SHA256,
) -> str:
    with closing(sqlite3.connect(db_path)) as connection:
        configure_connection(connection, _BUSY_TIMEOUT_MS)
        connection.row_factory = sqlite3.Row
        with immediate_transaction(connection):
            return record_verified_action_feedback_in_connection(
                connection=connection,
                payload=payload,
                repair=repair,
                criteria=repair.criteria,
                feedback_excerpt=_FEEDBACK,
                source_event_id=terminal,
                result_sha256=result_sha256,
                created_at=format_utc_iso(datetime.now(UTC)),
            )


def _receipt_count(db_path: Path) -> int:
    with closing(sqlite3.connect(db_path)) as connection:
        return int(
            connection.execute(
                "SELECT count(*) FROM process_events WHERE event_name = 'action_feedback_verified'"
            ).fetchone()[0]
        )


@pytest.mark.asyncio
async def test_verified_feedback_reaches_memory_as_compact_evidence(
    runtime: Path, feedback_hook: HookDefinition, tick: Tick
) -> None:
    payload, terminal = await _claim_feedback(runtime, feedback_hook)
    record(
        runtime,
        InsightRecorded("pending-insight"),
        at=format_utc_iso(datetime.now(UTC)),
    )
    repair = await _repair()
    receipt_id = _record(runtime, payload, terminal, repair)
    assert _record(runtime, payload, terminal, repair) == receipt_id
    with pytest.raises(MigrationError, match="conflicts with its receipt"):
        _record(runtime, payload, terminal, repair, result_sha256="0" * 64)
    assert _receipt_count(runtime) == 1
    inbox = SqliteHookInbox(
        db_path=runtime, busy_timeout_ms=_BUSY_TIMEOUT_MS, user_id=_USER
    )
    (event,) = inbox.read("builtin.feedback_memory_update")
    assert event.name == "action.feedback_verified"
    ordinary = inbox.read("builtin.memory_update")
    assert any(item.name == "insight.recorded" for item in ordinary)
    assert any(item.name == "action.turn_ended" for item in ordinary)
    assert event.payload == {
        "action_id": payload["action_id"],
        "process_id": payload["process_id"],
    }

    with closing(sqlite3.connect(runtime)) as connection:
        receipt = load_verified_action_feedback(
            connection, user_id=_USER, process_id=payload["process_id"]
        )
        assert (
            load_verified_action_feedback(
                connection, user_id=_OTHER_USER, process_id=payload["process_id"]
            )
            is None
        )
        row = connection.execute(
            "SELECT payload_json FROM process_events WHERE event_id = ?", (receipt_id,)
        ).fetchone()
        assert _CANDIDATE not in row[0] and "Total: 15 credits." not in row[0]
    assert receipt is not None
    assert receipt.source_event_id == terminal
    # Receipts written before the source was generalized must still feed Memory.
    legacy = json.loads(row[0])
    legacy["prior_terminal_event_id"] = legacy.pop("source_event_id")
    with closing(sqlite3.connect(runtime)) as connection, connection:
        connection.execute(
            "UPDATE process_events SET payload_json = ? WHERE event_id = ?",
            (json.dumps(legacy), receipt_id),
        )
        assert (
            load_verified_action_feedback(
                connection, user_id=_USER, process_id=payload["process_id"]
            )
            == receipt
        )
    assert receipt.result_sha256 == _RESULT_SHA256
    assert receipt.candidate_digests == (
        hashlib.sha256(_CANDIDATE.encode()).hexdigest(),
    )

    tick(runtime, datetime.now(UTC))
    (memory_payload,) = memory_payloads(runtime)
    assert not memory_payload["action_terminals"]
    assert not memory_payload["short_insight_ids"]
    assert memory_payload["verified_feedback_process_ids"] == [payload["process_id"]]
    assert inbox.read("builtin.memory_update") == ordinary
    assert not inbox.read("builtin.feedback_memory_update")
    memory_job = claim_next_pending_job(
        db_path=str(runtime),
        busy_timeout_ms=_BUSY_TIMEOUT_MS,
        job_type=LOCAL_MEMORY_UPDATE_JOB_TYPE,
        owner_user_id=_USER,
        claimed_by="memory-worker",
        process_running_status="running",
        expected_process_pending_status="enqueued",
    )
    assert memory_job is not None
    memory = LocalMemoryFileEditorRuntime(
        artifact_root=runtime.parent / "artifacts",
        db_path=runtime,
        busy_timeout_ms=_BUSY_TIMEOUT_MS,
    )

    with MemoryRunWorkspaceScope() as scope:
        prepared = prepare_memory_update_run(
            runtime=memory, payload=memory_payload, workspace_scope=scope
        )
        assert prepared.has_evidence
        section = prepared.context.action_turns
        assert "Independently verified Action revisions" in section
        (evidence_line,) = section.splitlines()[1:]
        evidence = json.loads(evidence_line.removeprefix("- "))
        assert evidence["user_message"] == f"{_STANDING_INSTRUCTION} {_FEEDBACK}"
        assert evidence["correction_excerpt"] == _FEEDBACK
        assert _OBSERVATION in section
        assert '"verification_attempts": 1' in section
        assert all(
            value not in section for value in (_CANDIDATE, receipt_id, _RESULT_SHA256)
        )

        experience_id = prepared.context.new_experience_ids[0]
        lesson = render_agent_experience_markdown(
            AgentExperienceContent(
                experience_id=experience_id,
                scope=AgentExperienceScope(kind="user", key=None),
                applies_when="Summarizing an itemized cost breakdown.",
                observed_approach="Put the calculated total before the category amounts.",
                outcome="effective",
                next_time_rule="Lead with the total before listing the category amounts.",
                observed_result=_OBSERVATION,
                supersedes_experience_ids=(),
            )
        )
        route = next(
            item for item in prepared.router.routes if item.source == "agent_experience"
        )
        draft = route.session.draft
        route.session.draft = replace_draft_documents(
            draft=draft,
            documents=(
                *draft.documents,
                MemoryDocument(f"agent_experience/entries/{experience_id}.md", lesson),
            ),
        )
        publish_memory_update_run(
            runtime=memory,
            payload=memory_payload,
            prepared=prepared,
            prompt_name="memory_update",
            prompt_version="test",
            applied_memory_request_ids=(),
        )

    with closing(sqlite3.connect(runtime)) as connection:
        saved = connection.execute(
            """
            SELECT fragment.content_text FROM memory_fragments AS fragment
            JOIN memory_nodes AS node ON node.current_revision_id = fragment.revision_id
              AND node.user_id = fragment.user_id
            WHERE node.source_type = 'agent_experience'
              AND fragment.source_path = ?
            """,
            (f"agent_experience/entries/{experience_id}.md",),
        ).fetchall()
    assert any(_OBSERVATION in content for (content,) in saved)
    assert not inbox.read("builtin.suggestion")
    with closing(sqlite3.connect(runtime)) as connection:
        assert connection.execute("SELECT COUNT(*) FROM todo_items").fetchone() == (0,)
        assert connection.execute(
            "SELECT COUNT(*) FROM jobs WHERE job_type = 'generate_suggestion'"
        ).fetchone() == (0,)


@pytest.mark.asyncio
async def test_verified_feedback_waits_for_owner_connection_and_the_shared_memory_job(
    runtime: Path,
    feedback_hook: HookDefinition,
    tick: Tick,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload, terminal = await _claim_feedback(runtime, feedback_hook)
    tick(runtime, datetime.now(UTC) + timedelta(hours=2))
    (ordinary_job,) = memory_payloads(runtime)
    assert ordinary_job["action_terminals"]

    _record(runtime, payload, terminal, await _repair())
    inbox = SqliteHookInbox(
        db_path=runtime, busy_timeout_ms=_BUSY_TIMEOUT_MS, user_id=_USER
    )
    pending = inbox.read("builtin.feedback_memory_update")
    assert pending

    tick(runtime, datetime.now(UTC))
    assert memory_payloads(runtime) == [ordinary_job]
    assert inbox.read("builtin.feedback_memory_update") == pending
    finish_memory_jobs(runtime)

    monkeypatch.setattr(gates, "owner_is_settled", lambda: False)
    tick(runtime, datetime.now(UTC))
    assert memory_payloads(runtime) == [ordinary_job]
    assert inbox.read("builtin.feedback_memory_update") == pending

    monkeypatch.setattr(gates, "owner_is_settled", lambda: True)
    monkeypatch.setattr(gates, "background_requests_can_send", lambda: False)
    tick(runtime, datetime.now(UTC))
    assert memory_payloads(runtime) == [ordinary_job]
    assert inbox.read("builtin.feedback_memory_update") == pending

    # Both hooks may fire now; the fresh correction holds the next Memory slot.
    record(
        runtime,
        InsightRecorded("due-insight"),
        at=format_utc_iso(datetime.now(UTC) - timedelta(hours=1)),
    )
    monkeypatch.setattr(gates, "background_requests_can_send", lambda: True)
    tick(runtime, datetime.now(UTC))
    _, feedback_job = memory_payloads(runtime)
    assert feedback_job["verified_feedback_process_ids"] == [payload["process_id"]]
    assert not feedback_job["short_insight_ids"]
    assert not inbox.read("builtin.feedback_memory_update")
    assert [event.name for event in inbox.read("builtin.memory_update")] == [
        "insight.recorded"
    ]

    finish_memory_jobs(runtime)
    tick(runtime, datetime.now(UTC))
    _, _, later_ordinary_job = memory_payloads(runtime)
    assert later_ordinary_job["short_insight_ids"] == ["due-insight"]
    assert "verified_feedback_process_ids" not in later_ordinary_job


@pytest.mark.asyncio
async def test_deleted_action_does_not_return_its_queued_feedback(
    runtime: Path, feedback_hook: HookDefinition, tick: Tick
) -> None:
    payload, terminal = await _claim_feedback(runtime, feedback_hook)
    _record(runtime, payload, terminal, await _repair())
    finalize_local_job(
        db_path=str(runtime),
        busy_timeout_ms=_BUSY_TIMEOUT_MS,
        job_id=payload["job_id"],
        final_status="completed",
        process_final_status="success",
    )
    tick(runtime, datetime.now(UTC))
    (memory_payload,) = memory_payloads(runtime)
    assert memory_payload["verified_feedback_process_ids"] == [payload["process_id"]]

    memory = LocalMemoryFileEditorRuntime(
        artifact_root=runtime.parent / "artifacts",
        db_path=runtime,
        busy_timeout_ms=_BUSY_TIMEOUT_MS,
    )
    delete_history_item(
        db_path=runtime,
        busy_timeout_ms=_BUSY_TIMEOUT_MS,
        artifact_root=memory.artifact_root,
        user_id=_USER,
        kind="conversation",
        item_id=payload["action_id"],
    )
    assert _receipt_count(runtime) == 0
    with MemoryRunWorkspaceScope() as scope:
        prepared = prepare_memory_update_run(
            runtime=memory, payload=memory_payload, workspace_scope=scope
        )
        assert not prepared.has_evidence
        assert prepared.context.action_turns == ""


@pytest.mark.asyncio
async def test_invalid_verdict_and_wrong_baseline_do_not_reach_memory(
    runtime: Path, feedback_hook: HookDefinition
) -> None:
    payload, terminal = await _claim_feedback(runtime, feedback_hook)
    passed = await _repair()
    finding, delivery = passed.review.findings
    failed = replace(
        passed,
        review=QualityReview((finding.model_copy(update={"status": "fail"}), delivery)),
    )
    different_criteria = replace(
        passed,
        review=QualityReview(
            (finding.model_copy(update={"criterion_id": "scope"}), delivery)
        ),
    )
    for candidate in (failed, different_criteria):
        with pytest.raises(MigrationError, match="every criterion"):
            _record(runtime, payload, terminal, candidate)
    with pytest.raises(MigrationError, match="source is unavailable"):
        _record(runtime, payload, "different-terminal", passed)

    inbox = SqliteHookInbox(
        db_path=runtime, busy_timeout_ms=_BUSY_TIMEOUT_MS, user_id=_USER
    )
    assert not inbox.read("builtin.feedback_memory_update")
    assert _receipt_count(runtime) == 0
