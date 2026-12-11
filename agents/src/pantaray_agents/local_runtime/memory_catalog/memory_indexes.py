"""The memory an Action or a Suggestion run starts from.

A run is handed the facts and insights indexes, which open with an overview
and link the files that hold the detail, and the situation each Agent
Experience lesson applies to. An Action also receives standing instructions
for the projects it explicitly references. Other files remain available in the
same revisions' read-only folders.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from pantaray_agents.local_runtime.artifacts.paths import resolve_artifact_path
from pantaray_agents.local_runtime.storage.transactions import immediate_transaction

from .agent_experience_content import AGENT_EXPERIENCE_INDEX_PATH
from .agent_experience_delta import lesson_situations
from .artifact_workspace import read_artifact_revision_documents
from .connection import open_memory_catalog_connection
from .errors import MemoryCatalogIntegrityError
from .models import MemoryDocument, MemoryRevision, MemorySource
from .repository import load_latest_active_node_by_source, load_revision
from .resolver import enqueue_memory_repair
from .revision_inspection import REVISION_INTEGRITY_ERRORS

FACTS_INDEX_PATH: Final[str] = "facts/index.md"
INSIGHTS_INDEX_PATH: Final[str] = "insights/index.md"
INDEX_OVERVIEW_HEADING: Final[str] = "## Overview"
PROJECT_INSTRUCTIONS_PREFIX: Final[str] = "facts/verified-project-instructions/"

_ENTRY_PATHS: Final[dict[MemorySource, str]] = {
    "fact": FACTS_INDEX_PATH,
    "long_term_insight": INSIGHTS_INDEX_PATH,
    "agent_experience": AGENT_EXPERIENCE_INDEX_PATH,
}


@dataclass(frozen=True, slots=True)
class MemoryFolder:
    """One source's folder in its current revision, as a run may read it."""

    source: MemorySource
    revision_id: str
    # The folder an index's links are relative to, such as <revision>/facts.
    path: Path


@dataclass(frozen=True, slots=True)
class MemoryHead:
    source: MemorySource
    revision_id: str
    documents: tuple[MemoryDocument, ...]
    folder: Path


@dataclass(frozen=True, slots=True)
class MemoryHeads:
    heads: tuple[MemoryHead, ...]
    # Published heads whose files no longer match their revision; each has been
    # queued for repair.
    unreadable: tuple[MemorySource, ...]


@dataclass(frozen=True, slots=True)
class _HeadIntegrityFailure:
    source: MemorySource
    node_id: str
    revision_id: str


def opens_with_overview(index_text: str) -> bool:
    headings = (line for line in index_text.splitlines() if line.startswith("## "))
    return next(headings, None) == INDEX_OVERVIEW_HEADING


def load_memory_heads(
    *,
    db_path: Path,
    busy_timeout_ms: int,
    artifact_root: Path,
    user_id: str,
    revisions: Mapping[MemorySource, str] | None = None,
) -> MemoryHeads:
    """The facts, insights and Agent Experience trees, read together.

    ``revisions`` names the revision of each tree to read, a tree it leaves out
    having none; without it the current revisions are read. A tree whose files
    no longer match its revision is queued for repair and reported as
    unreadable, so the other trees still reach the run.
    """

    heads, failures = _load_heads(
        db_path=db_path,
        busy_timeout_ms=busy_timeout_ms,
        artifact_root=artifact_root,
        user_id=user_id,
        revisions=revisions,
    )
    if failures:
        with open_memory_catalog_connection(
            db_path=db_path, busy_timeout_ms=busy_timeout_ms
        ) as connection:
            with immediate_transaction(connection):
                for failure in failures:
                    enqueue_memory_repair(
                        connection=connection,
                        user_id=user_id,
                        node_id=failure.node_id,
                        detected_revision_id=failure.revision_id,
                        reason="revision_integrity",
                    )
    return MemoryHeads(
        heads=heads, unreadable=tuple(failure.source for failure in failures)
    )


def load_memory_folders(
    *,
    connection: sqlite3.Connection,
    artifact_root: Path,
    user_id: str,
) -> tuple[MemoryFolder, ...]:
    """The current facts, insights and Agent Experience folders, without reading them.

    A folder missing from its revision is left out: the index read reports that
    tree as unreadable and queues its repair.
    """

    folders: list[MemoryFolder] = []
    for source in _ENTRY_PATHS:
        revision_id = _current_revision_id(
            connection=connection, user_id=user_id, source=source
        )
        if revision_id is None:
            continue
        revision = _require_revision(
            connection=connection, user_id=user_id, revision_id=revision_id
        )
        path = _revision_folder(
            artifact_root=artifact_root, revision=revision, source=source
        )
        if path.is_dir():
            folders.append(
                MemoryFolder(source=source, revision_id=revision.revision_id, path=path)
            )
    return tuple(folders)


def _current_revision_id(
    *, connection: sqlite3.Connection, user_id: str, source: MemorySource
) -> str | None:
    node = load_latest_active_node_by_source(
        connection=connection, user_id=user_id, source=source
    )
    return None if node is None else node.current_revision_id


def _require_revision(
    *, connection: sqlite3.Connection, user_id: str, revision_id: str
) -> MemoryRevision:
    revision = load_revision(
        connection=connection, user_id=user_id, revision_id=revision_id
    )
    if revision is None:
        raise MemoryCatalogIntegrityError(f"memory revision {revision_id} is missing")
    return revision


def _revision_folder(
    *, artifact_root: Path, revision: MemoryRevision, source: MemorySource
) -> Path:
    if revision.artifact_root_path is None:
        raise MemoryCatalogIntegrityError(f"{source} memory head is not a file tree")
    revision_root = resolve_artifact_path(
        root_path=artifact_root, relative_path=revision.artifact_root_path
    )
    folder = (revision_root / Path(_ENTRY_PATHS[source]).parent).resolve()
    if not folder.is_relative_to(revision_root):
        raise MemoryCatalogIntegrityError(f"{source} folder escapes its revision")
    return folder


def project_instruction_path(project_id: str) -> str:
    # Project IDs are opaque; their bytes never become a path segment directly.
    identity = hashlib.sha256(project_id.encode("utf-8")).hexdigest()
    return f"{PROJECT_INSTRUCTIONS_PREFIX}{identity}.md"


def project_instruction_documents(
    memory: MemoryHeads, project_ids: tuple[str, ...]
) -> tuple[MemoryDocument, ...]:
    paths = {project_instruction_path(project_id) for project_id in project_ids}
    return tuple(
        document
        for head in memory.heads
        if head.source == "fact"
        for document in head.documents
        if document.source_path in paths and document.content.strip()
    )


def render_memory_indexes(
    memory: MemoryHeads, *, project_ids: tuple[str, ...] = ()
) -> str:
    documents = {head.source: head.documents for head in memory.heads}

    def index(source: MemorySource) -> str:
        path = _ENTRY_PATHS[source]
        if source in memory.unreadable:
            return f"{path}: could not be read."
        return _render_index(documents.get(source, ()), path)

    instructions = tuple(
        f'<file path="{document.source_path}">\n{document.content.strip()}\n</file>'
        for document in project_instruction_documents(memory, project_ids)
    )
    sections = []
    if instructions:
        sections.append(
            "### Standing instructions for projects referenced in this request\n"
            "Apply the relevant instructions when drafting unless the current request "
            "explicitly overrides them.\n\n" + "\n\n".join(instructions)
        )
    sections.extend((index("fact"), index("long_term_insight")))
    situations = lesson_situations(documents.get("agent_experience", ()))
    if "agent_experience" in memory.unreadable:
        sections.append("Lessons from past work: could not be read.")
    elif situations:
        sections.append(
            "Lessons from past work, each named by the situation it applies to:\n"
            + "\n".join(f"- {situation}" for situation in situations)
        )
    else:
        sections.append("Lessons from past work: none yet.")
    return "\n\n".join(sections)


def _render_index(documents: tuple[MemoryDocument, ...], path: str) -> str:
    text = next(
        (item.content for item in documents if item.source_path == path), ""
    ).strip()
    if not text:
        return f"{path}: none yet."
    note = "" if opens_with_overview(text) else f"{path} has no overview yet.\n"
    return f'{note}<file path="{path}">\n{text}\n</file>'


def _load_heads(
    *,
    db_path: Path,
    busy_timeout_ms: int,
    artifact_root: Path,
    user_id: str,
    revisions: Mapping[MemorySource, str] | None,
) -> tuple[tuple[MemoryHead, ...], tuple[_HeadIntegrityFailure, ...]]:
    # Design limit: eager document copies avoid a cross-run revision lease. Introduce
    # lease-backed reads if a load's p95 exceeds 1 s or copied content exceeds 32 MiB.
    heads: list[MemoryHead] = []
    failures: list[_HeadIntegrityFailure] = []
    with open_memory_catalog_connection(
        db_path=db_path, busy_timeout_ms=busy_timeout_ms
    ) as connection:
        connection.execute("BEGIN")
        try:
            for source in _ENTRY_PATHS:
                revision_id = (
                    _current_revision_id(
                        connection=connection, user_id=user_id, source=source
                    )
                    if revisions is None
                    else revisions.get(source)
                )
                if revision_id is None:
                    continue
                loaded = _load_head(
                    connection=connection,
                    artifact_root=artifact_root,
                    user_id=user_id,
                    source=source,
                    revision_id=revision_id,
                )
                if isinstance(loaded, MemoryHead):
                    heads.append(loaded)
                else:
                    failures.append(loaded)
        except Exception:
            connection.rollback()
            raise
        connection.commit()
    return tuple(heads), tuple(failures)


def _load_head(
    *,
    connection: sqlite3.Connection,
    artifact_root: Path,
    user_id: str,
    source: MemorySource,
    revision_id: str,
) -> MemoryHead | _HeadIntegrityFailure:
    revision = _require_revision(
        connection=connection, user_id=user_id, revision_id=revision_id
    )
    failure = _HeadIntegrityFailure(
        source=source, node_id=revision.node_id, revision_id=revision.revision_id
    )
    try:
        documents = read_artifact_revision_documents(
            connection=connection,
            artifact_root=artifact_root,
            user_id=user_id,
            revision_id=revision.revision_id,
        )
    except REVISION_INTEGRITY_ERRORS:
        return failure
    if not any(item.source_path == _ENTRY_PATHS[source] for item in documents):
        return failure
    return MemoryHead(
        source=source,
        revision_id=revision.revision_id,
        documents=documents,
        folder=_revision_folder(
            artifact_root=artifact_root, revision=revision, source=source
        ),
    )


__all__ = [
    "FACTS_INDEX_PATH",
    "INDEX_OVERVIEW_HEADING",
    "INSIGHTS_INDEX_PATH",
    "MemoryFolder",
    "MemoryHead",
    "MemoryHeads",
    "PROJECT_INSTRUCTIONS_PREFIX",
    "load_memory_folders",
    "load_memory_heads",
    "opens_with_overview",
    "project_instruction_path",
    "render_memory_indexes",
]
