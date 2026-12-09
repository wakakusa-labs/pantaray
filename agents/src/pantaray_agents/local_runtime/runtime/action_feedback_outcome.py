"""Commit one independently verified Action revision as a Memory source."""

from __future__ import annotations

import hashlib
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Annotated

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, StringConstraints

from pantaray_agents.local_runtime.hooks.events import ActionFeedbackVerified
from pantaray_agents.local_runtime.hooks.inbox import record_event
from pantaray_agents.local_runtime.storage.migrations import MigrationError

from .action_feedback_evidence import load_action_feedback_evidence_in_connection
from .action_feedback_queue import ActionFeedbackJobPayload
from .job_types import ACTION_FEEDBACK_PROCESS_KIND, LOCAL_ACTION_FEEDBACK_JOB_TYPE
from .process_events import append_process_event_in_connection
from .utc_timestamps import parse_utc_iso

if TYPE_CHECKING:
    from pantaray_agents.agents.action_feedback.repair import VerifiedRepair
    from pantaray_agents.agents.action_feedback.verification import ReviewCriterion

_VERIFIED_EVENT = "action_feedback_verified"

type _Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class VerifiedFeedbackFinding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    criterion_id: str = Field(min_length=1)
    criterion: str = Field(min_length=1)
    observed_result: str = Field(min_length=1)


class VerifiedActionFeedback(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    action_id: str = Field(min_length=1)
    feedback_step_id: str = Field(min_length=1)
    source_event_id: str = Field(
        min_length=1,
        validation_alias=AliasChoices("source_event_id", "prior_terminal_event_id"),
    )
    feedback_excerpt: str = Field(min_length=1, max_length=300)
    attempts: int = Field(ge=1)
    findings: tuple[VerifiedFeedbackFinding, ...] = Field(min_length=1)
    candidate_digests: tuple[_Digest, ...] = Field(min_length=1)
    result_sha256: _Digest


def _receipt_id(process_id: str) -> str:
    return str(
        uuid.uuid5(
            uuid.NAMESPACE_URL, f"pantaray:action-feedback:{process_id}:verified"
        )
    )


def record_verified_action_feedback_in_connection(
    *,
    connection: sqlite3.Connection,
    payload: ActionFeedbackJobPayload,
    repair: VerifiedRepair,
    criteria: tuple[ReviewCriterion, ...],
    feedback_excerpt: str,
    source_event_id: str,
    result_sha256: str,
    created_at: str,
) -> str:
    """Write the private receipt and notify the existing Memory hook atomically."""

    if not connection.in_transaction:
        raise MigrationError(
            "Verified Action feedback requires a caller-owned transaction"
        )
    owner = connection.execute(
        """
        SELECT 1
        FROM processes AS process
        JOIN jobs AS job ON job.job_id = process.current_job_id
          AND job.process_id = process.process_id AND job.user_id = process.user_id
        WHERE process.process_id = ? AND process.user_id = ? AND process.action_id = ?
          AND process.kind = ? AND process.status = 'running'
          AND job.job_id = ? AND job.job_type = ? AND job.logical_key = ?
          AND job.status = 'running' AND job.cancel_requested_at IS NULL
        """,
        (
            payload["process_id"],
            payload["user_id"],
            payload["action_id"],
            ACTION_FEEDBACK_PROCESS_KIND,
            payload["job_id"],
            LOCAL_ACTION_FEEDBACK_JOB_TYPE,
            payload["feedback_step_id"],
        ),
    ).fetchone()
    if owner is None:
        raise MigrationError("Action feedback job is no longer current")

    evidence = load_action_feedback_evidence_in_connection(
        connection=connection,
        user_id=payload["user_id"],
        action_id=payload["action_id"],
        feedback_step_id=payload["feedback_step_id"],
    )
    if (
        evidence is None
        or evidence.source_event_id != source_event_id
        or not feedback_excerpt.strip()
        or feedback_excerpt not in evidence.feedback_message.content
    ):
        raise MigrationError("Verified Action feedback source is unavailable")

    findings = {finding.criterion_id: finding for finding in repair.review.findings}
    criterion_ids = {criterion.criterion_id for criterion in criteria}
    if (
        not repair.review.passed
        or findings.keys() != criterion_ids
        or len(findings) != len(repair.review.findings)
        or len(criterion_ids) != len(criteria)
    ):
        raise MigrationError(
            "Verified Action feedback requires every criterion to pass"
        )
    candidate_digests = tuple(
        artifact.sha256 for artifact in repair.candidate.artifacts
    )
    candidate_digests += tuple(
        hashlib.sha256(text.encode("utf-8")).hexdigest()
        for text in (repair.candidate.text, repair.candidate.notes)
        if text is not None
    )
    outcome = VerifiedActionFeedback(
        action_id=evidence.action_id,
        feedback_step_id=evidence.feedback_step_id,
        source_event_id=evidence.source_event_id,
        feedback_excerpt=feedback_excerpt,
        attempts=repair.attempts,
        findings=tuple(
            VerifiedFeedbackFinding(
                criterion_id=criterion.criterion_id,
                criterion=criterion.description,
                observed_result=findings[criterion.criterion_id].reason,
            )
            for criterion in criteria
        ),
        candidate_digests=candidate_digests,
        result_sha256=result_sha256,
    )
    receipt_id = _receipt_id(payload["process_id"])
    existing = load_verified_action_feedback(
        connection, user_id=payload["user_id"], process_id=payload["process_id"]
    )
    if existing is not None:
        if existing != outcome:
            raise MigrationError("Verified Action feedback conflicts with its receipt")
        return receipt_id

    append_process_event_in_connection(
        connection=connection,
        process_id=payload["process_id"],
        event_name=_VERIFIED_EVENT,
        event_id=receipt_id,
        payload=outcome.model_dump(mode="json"),
        created_at=created_at,
    )
    record_event(
        connection,
        user_id=payload["user_id"],
        event=ActionFeedbackVerified(
            action_id=outcome.action_id, process_id=payload["process_id"]
        ),
        occurred_at=created_at,
    )
    return receipt_id


def load_verified_action_feedback(
    connection: sqlite3.Connection, *, user_id: str, process_id: str
) -> VerifiedActionFeedback | None:
    """Read a receipt only through its owning Action and repair process."""

    row = connection.execute(
        """
        SELECT event.payload_json, action.action_id
        FROM process_events AS event
        JOIN processes AS process ON process.process_id = event.process_id
        JOIN agent_actions AS action ON action.action_id = process.action_id
          AND action.user_id = process.user_id
        WHERE process.user_id = ? AND process.process_id = ? AND process.kind = ?
          AND event.event_id = ? AND event.event_name = ?
        """,
        (
            user_id,
            process_id,
            ACTION_FEEDBACK_PROCESS_KIND,
            _receipt_id(process_id),
            _VERIFIED_EVENT,
        ),
    ).fetchone()
    if row is None:
        return None
    return _parse_verified_action_feedback(row[0], row[1])


def _parse_verified_action_feedback(
    payload_json: str, action_id: str
) -> VerifiedActionFeedback:
    outcome = VerifiedActionFeedback.model_validate_json(payload_json)
    if outcome.action_id != action_id:
        raise MigrationError(
            "Verified Action feedback receipt is bound to another Action"
        )
    return outcome


@dataclass(frozen=True, slots=True)
class VerifiedActionFeedbackReceipt:
    process_id: str
    created_at: datetime
    outcome: VerifiedActionFeedback


def load_latest_verified_action_feedback(
    connection: sqlite3.Connection, *, user_id: str, action_id: str
) -> VerifiedActionFeedbackReceipt | None:
    """Select the newest receipt before deciding whether its result is available."""

    row = connection.execute(
        """
        SELECT event.payload_json, event.process_id, event.event_id, event.created_at
        FROM processes AS process
        JOIN agent_actions AS action ON action.action_id = process.action_id
          AND action.user_id = process.user_id
        JOIN process_events AS event ON event.process_id = process.process_id
        WHERE action.user_id = ? AND action.action_id = ?
          AND process.kind = ? AND event.event_name = ?
        ORDER BY event.created_at DESC, event.process_event_rowid DESC
        LIMIT 1
        """,
        (user_id, action_id, ACTION_FEEDBACK_PROCESS_KIND, _VERIFIED_EVENT),
    ).fetchone()
    if row is None:
        return None
    payload_json, process_id, event_id, created_at = row
    if event_id != _receipt_id(process_id):
        raise MigrationError("Invalid verified Action feedback receipt identity")
    return VerifiedActionFeedbackReceipt(
        process_id=process_id,
        created_at=parse_utc_iso(created_at),
        outcome=_parse_verified_action_feedback(payload_json, action_id),
    )
