"""Read the immutable documents bound to an Action correction's exact source."""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Literal

from pantaray_agents.local_runtime.action_conversation.history_row_summary import (
    linked_document_paths,
)
from pantaray_agents.local_runtime.runtime.action_commentary_artifacts import (
    load_published_commentary_artifacts,
)
from pantaray_agents.local_runtime.runtime.action_feedback_artifacts import (
    COMMENTARY_EVIDENCE_SUFFIXES,
    ActionFeedbackArtifactError,
    CapturedFeedbackArtifact,
    FeedbackArtifact,
    load_action_feedback_artifacts,
    read_action_feedback_artifact,
)
from pantaray_agents.local_runtime.runtime.action_feedback_evidence import (
    ActionFeedbackEvidence,
)
from pantaray_agents.local_runtime.tooling.action_session_temp_paths import (
    resolve_action_storage_paths,
)

type FeedbackDocumentFormat = Literal["pdf", "html"]


class ActionFeedbackDocumentEvidenceError(ValueError):
    """The files available to the correction cannot support a verified revision."""


@dataclass(frozen=True, slots=True)
class ActionFeedbackDocumentFile:
    key: str
    content: bytes


def feedback_document_format(key: str) -> FeedbackDocumentFormat:
    suffix = PurePosixPath(key).suffix.lower()
    if suffix not in COMMENTARY_EVIDENCE_SUFFIXES:
        raise ActionFeedbackDocumentEvidenceError(
            "Expected a PDF or standalone HTML document"
        )
    return "pdf" if suffix == ".pdf" else "html"


def load_action_feedback_document_baseline(
    *,
    evidence: ActionFeedbackEvidence,
    user_id: str,
    db_path: Path,
    busy_timeout_ms: int,
) -> tuple[ActionFeedbackDocumentFile, ...]:
    try:
        if evidence.source_kind == "commentary":
            return _read_quoted_documents(
                evidence=evidence,
                user_id=user_id,
                db_path=db_path,
                busy_timeout_ms=busy_timeout_ms,
            )
        return _read_terminal_documents(
            evidence=evidence, user_id=user_id, db_path=db_path
        )
    except ActionFeedbackArtifactError as exc:
        raise ActionFeedbackDocumentEvidenceError(
            "The original document snapshot could not be verified"
        ) from exc


def _read_quoted_documents(
    *,
    evidence: ActionFeedbackEvidence,
    user_id: str,
    db_path: Path,
    busy_timeout_ms: int,
) -> tuple[ActionFeedbackDocumentFile, ...]:
    step_id = evidence.feedback_message.feedback_source_step_id
    if step_id is None:
        raise ActionFeedbackDocumentEvidenceError("The quoted step is unavailable")
    database_uri = f"{db_path.resolve().as_uri()}?mode=ro"
    with closing(
        sqlite3.connect(database_uri, uri=True, timeout=busy_timeout_ms / 1_000)
    ) as connection:
        source = load_published_commentary_artifacts(
            connection,
            db_path=db_path,
            user_id=user_id,
            action_id=evidence.action_id,
            step_id=step_id,
        )
    if source is None or (
        source.publication.event_id,
        source.publication.process_id,
        source.publication.content,
    ) != (evidence.source_event_id, evidence.prior_process_id, evidence.source_text):
        raise ActionFeedbackDocumentEvidenceError(
            "The quoted document snapshot is unavailable"
        )
    if tuple(
        entry.link_path for entry in source.snapshot.artifacts
    ) != linked_document_paths((evidence.source_text,)):
        raise ActionFeedbackDocumentEvidenceError(
            "The quote includes unsupported document links"
        )
    files = []
    for entry in source.snapshot.artifacts:
        name = _require_document_name(entry)
        content = source.read_file(entry.link_path)
        if content is None:
            raise ActionFeedbackDocumentEvidenceError(
                "A quoted document is unavailable"
            )
        files.append(ActionFeedbackDocumentFile(name, content))
    return tuple(files)


def _read_terminal_documents(
    *, evidence: ActionFeedbackEvidence, user_id: str, db_path: Path
) -> tuple[ActionFeedbackDocumentFile, ...]:
    storage = resolve_action_storage_paths(
        db_path=db_path, user_id=user_id, action_id=evidence.action_id
    )
    event_id = evidence.source_event_id
    answer_hash = hashlib.sha256(evidence.source_text.encode("utf-8")).hexdigest()
    snapshot = load_action_feedback_artifacts(
        storage=storage, terminal_event_id=event_id
    )
    if snapshot is None or snapshot.answer_sha256 != answer_hash:
        raise ActionFeedbackDocumentEvidenceError("Original snapshot is unavailable")
    return tuple(
        ActionFeedbackDocumentFile(
            key=_require_document_name(entry),
            content=read_action_feedback_artifact(
                storage=storage,
                terminal_event_id=event_id,
                artifact_index=index,
                expected_snapshot=snapshot,
            ),
        )
        for index, entry in enumerate(snapshot.artifacts)
    )


def _require_document_name(entry: FeedbackArtifact) -> str:
    if not isinstance(entry, CapturedFeedbackArtifact):
        raise ActionFeedbackDocumentEvidenceError(
            "An original linked document was not captured"
        )
    name = PurePosixPath(entry.relative_path).name
    feedback_document_format(name)
    return name
