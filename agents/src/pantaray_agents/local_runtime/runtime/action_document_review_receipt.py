"""Bind an Action's document review to the files observed at publication."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from pantaray_agents.local_runtime.storage.migrations.connection import (
    configure_connection,
)
from pantaray_agents.local_runtime.storage.transactions import immediate_transaction

from .action_feedback_artifacts import (
    ActionFeedbackArtifactSnapshot,
    CapturedFeedbackArtifact,
)
from .action_final_gate import (
    ActionFinalizationAuthorityError,
    ActionFinalizationRequest,
    read_action_finalization_blockers_in_connection,
)
from .process_events import append_process_event_in_connection
from .utc_timestamps import now_utc_iso

_EVENT = "action_document_reviewed"


def record_action_document_review(
    *,
    db_path: Path,
    busy_timeout_ms: int,
    request: ActionFinalizationRequest,
    answer: str,
    documents: dict[str, str],
) -> None:
    """Record exact reviewed content while the Action can still finalize."""
    with closing(sqlite3.connect(db_path)) as connection:
        configure_connection(connection, busy_timeout_ms)
        with immediate_transaction(connection):
            if read_action_finalization_blockers_in_connection(
                connection, request=request
            ).blocked:
                raise ActionFinalizationAuthorityError(
                    "Action ownership changed during document review"
                )
            append_process_event_in_connection(
                connection=connection,
                process_id=request.parent_process_id,
                event_name=_EVENT,
                payload={
                    "answer_sha256": hashlib.sha256(answer.encode()).hexdigest(),
                    "documents": documents,
                },
                created_at=now_utc_iso(),
            )


def action_document_review_matches(
    connection: sqlite3.Connection,
    *,
    process_id: str,
    answer: str | None,
    snapshot: ActionFeedbackArtifactSnapshot | None,
) -> bool:
    row = connection.execute(
        """
        SELECT payload_json FROM process_events
        WHERE process_id = ? AND event_name = ?
        ORDER BY event_seq DESC LIMIT 1
        """,
        (process_id, _EVENT),
    ).fetchone()
    if row is None:
        return True
    receipt = json.loads(row[0])
    if (
        answer is None
        or hashlib.sha256(answer.encode()).hexdigest() != receipt["answer_sha256"]
    ):
        return False
    if not receipt["documents"]:
        return True
    if snapshot is None or snapshot.answer_sha256 != receipt["answer_sha256"]:
        return False
    captured = {
        artifact.link_path: artifact.sha256
        for artifact in snapshot.artifacts
        if isinstance(artifact, CapturedFeedbackArtifact)
    }
    return all(
        captured.get(path) == sha256 for path, sha256 in receipt["documents"].items()
    )
