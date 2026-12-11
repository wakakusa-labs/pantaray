"""Read frozen files from an Action's published final answer."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

from pantaray_agents.local_runtime.storage.migrations import MigrationError
from pantaray_agents.local_runtime.suggestion_state.public_projection import (
    EVENT_PROCESS_COMPLETED,
)
from pantaray_agents.local_runtime.tooling.action_session_temp_paths import (
    resolve_action_storage_paths,
)

from .action_feedback_artifacts import (
    ActionFeedbackArtifactError,
    action_feedback_document_links,
    load_action_feedback_artifacts,
    read_captured_action_file,
)
from .action_logical_run_authority import (
    ActionLogicalRunSelection,
    parse_action_run_terminal_command,
    select_action_logical_run_authorities_in_connection,
)


def read_published_final_artifact(
    connection: sqlite3.Connection,
    *,
    db_path: Path,
    user_id: str,
    action_id: str,
    completion_event_id: str,
    link_path: str,
) -> bytes | None:
    """Bind the exact published answer and frozen attachment in a read snapshot."""
    if not connection.in_transaction:
        raise MigrationError("Action final file requires a caller-owned transaction")
    publication = connection.execute(
        """
        SELECT run.process_id, event.suggestion_id, event.payload
        FROM agent_process_events AS event
        JOIN processes AS run
          ON run.terminal_event_id = event.event_id AND run.user_id = event.user_id
         AND run.action_id = event.action_id AND run.kind = 'action'
        WHERE event.event_id = ? AND event.user_id = ? AND event.action_id = ?
          AND event.event_name = ? AND run.status = 'completed'
        """,
        (completion_event_id, user_id, action_id, EVENT_PROCESS_COMPLETED),
    ).fetchone()
    if publication is None:
        return None
    (authority,) = select_action_logical_run_authorities_in_connection(
        connection=connection,
        user_id=user_id,
        selections=frozenset(
            {ActionLogicalRunSelection(action_id, publication["process_id"])}
        ),
    )
    terminal = parse_action_run_terminal_command(
        user_id=user_id,
        action_id=action_id,
        suggestion_id=publication["suggestion_id"],
        authority=authority,
    )
    try:
        published_payload = json.loads(publication["payload"])
    except json.JSONDecodeError as exc:
        raise ActionFeedbackArtifactError("Invalid published Action terminal") from exc
    if published_payload != terminal.process_completed_payload:
        raise ActionFeedbackArtifactError(
            "Action terminal differs from its publication"
        )
    final_output = terminal.final_output
    assert final_output is not None

    expected_links = action_feedback_document_links(final_output, allowed_suffixes=None)
    if link_path not in expected_links:
        return None
    storage = resolve_action_storage_paths(
        db_path=db_path, user_id=user_id, action_id=action_id
    )
    snapshot = load_action_feedback_artifacts(
        storage=storage, terminal_event_id=completion_event_id
    )
    if snapshot is None:
        return None
    answer_sha256 = hashlib.sha256(final_output.encode("utf-8")).hexdigest()
    if snapshot.answer_sha256 != answer_sha256 or (
        tuple(item.link_path for item in snapshot.artifacts) != expected_links
    ):
        raise ActionFeedbackArtifactError(
            "Action snapshot differs from its published answer"
        )
    return read_captured_action_file(
        storage=storage, snapshot=snapshot, link_path=link_path
    )
