"""Resolve frozen files for a published, owner-scoped Action commentary step."""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from pantaray_agents.local_runtime.tooling.action_session_temp_paths import (
    ActionStoragePaths,
    resolve_action_storage_paths,
)
from pantaray_agents.local_runtime.tooling.documents import MAX_DOCUMENT_BYTES
from pantaray_agents.schema.agent.action_message import ACTION_MESSAGE_MAX_FILES

from .action_assistant_messages import (
    PublishedActionCommentary,
    read_published_action_commentary,
)
from .action_feedback_artifacts import (
    COMMENTARY_EVIDENCE_SUFFIXES,
    ActionFeedbackArtifactError,
    ActionFeedbackArtifactSnapshot,
    CapturedFeedbackArtifact,
    action_feedback_document_links,
    commentary_artifact_snapshot_key,
    load_action_feedback_artifacts,
    read_action_feedback_artifact,
)


@dataclass(frozen=True, slots=True)
class PublishedCommentaryArtifacts:
    publication: PublishedActionCommentary
    snapshot: ActionFeedbackArtifactSnapshot
    _storage: ActionStoragePaths

    def read_file(self, link_path: str) -> bytes | None:
        """Resolve an exact link through the inventory, never the mutable path."""
        for index, item in enumerate(self.snapshot.artifacts):
            if item.link_path == link_path and isinstance(
                item, CapturedFeedbackArtifact
            ):
                return read_action_feedback_artifact(
                    storage=self._storage,
                    terminal_event_id=self.snapshot.terminal_event_id,
                    artifact_index=index,
                    expected_snapshot=self.snapshot,
                )
        return None


def load_published_commentary_artifacts(
    connection: sqlite3.Connection,
    *,
    db_path: Path,
    user_id: str,
    action_id: str,
    step_id: str,
) -> PublishedCommentaryArtifacts | None:
    publication = read_published_action_commentary(
        connection, user_id=user_id, action_id=action_id, step_id=step_id
    )
    if publication is None:
        return None
    storage = resolve_action_storage_paths(
        db_path=db_path, user_id=user_id, action_id=action_id
    )
    snapshot = load_action_feedback_artifacts(
        storage=storage, terminal_event_id=commentary_artifact_snapshot_key(step_id)
    )
    if snapshot is None:
        return None
    if (
        snapshot.answer_sha256
        != hashlib.sha256(publication.content.encode("utf-8")).hexdigest()
    ):
        raise ActionFeedbackArtifactError(
            "Action snapshot differs from its published commentary"
        )
    expected_links = action_feedback_document_links(
        publication.content, allowed_suffixes=COMMENTARY_EVIDENCE_SUFFIXES
    )
    if tuple(item.link_path for item in snapshot.artifacts) != expected_links:
        raise ActionFeedbackArtifactError(
            "Action snapshot links differ from its published commentary"
        )
    captured = tuple(
        item
        for item in snapshot.artifacts
        if isinstance(item, CapturedFeedbackArtifact)
    )
    if (
        len(captured) > ACTION_MESSAGE_MAX_FILES
        or sum(item.byte_size for item in captured) > MAX_DOCUMENT_BYTES
    ):
        raise ActionFeedbackArtifactError("Action snapshot exceeds its capture limits")
    return PublishedCommentaryArtifacts(publication, snapshot, storage)
