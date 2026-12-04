from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from pantaray_agents.local_runtime.memory_catalog.embedding_generations import (
    EmbeddingSpecification,
    ensure_user_embedding_generation,
)
from pantaray_agents.local_runtime.storage.migrations import load_default_migrations

from ..migrated_db import prepare_test_database
from .support import _configure_connection, _insert_user

SPECIFICATION = EmbeddingSpecification(
    profile_id="memory.local.test-embedding.256.0123456789abcdef",
    model_id="pantaray/test-embedding",
    dimensions=256,
    normalized=True,
    max_text_chars=256,
)
BUSY_TIMEOUT_MS = 1_000
CONTENT_SHA256 = "a" * 64


def _insert_revision(connection: sqlite3.Connection) -> None:
    _insert_user(connection, "user-1")
    connection.execute(
        """
        INSERT INTO memory_nodes(
            user_id, node_id, source_type, source_record_id, lifecycle,
            integrity, current_revision_id, created_at, updated_at
        ) VALUES (
            'user-1', 'node-1', 'fact', 'fact-1', 'preparing', 'healthy', NULL,
            '2026-08-09T00:00:00Z', '2026-08-09T00:00:00Z'
        )
        """
    )
    connection.execute(
        """
        INSERT INTO memory_revisions(
            user_id, revision_id, node_id, body_kind, inline_body,
            artifact_root_path, fragment_schema_version, content_sha256,
            created_at, profile_brief
        ) VALUES (
            'user-1', 'revision-1', 'node-1', 'inline', 'memory body', NULL,
            1, ?, '2026-08-09T00:00:00Z', NULL
        )
        """,
        (CONTENT_SHA256,),
    )
    connection.execute(
        """
        UPDATE memory_nodes
        SET lifecycle = 'active', current_revision_id = 'revision-1'
        WHERE user_id = 'user-1' AND node_id = 'node-1'
        """
    )


def _insert_fragment(
    connection: sqlite3.Connection,
    *,
    fragment_id: str,
    block_kind: str,
    block_index: int,
) -> None:
    connection.execute(
        """
        INSERT INTO memory_fragments(
            user_id, fragment_id, revision_id, source_path, block_kind,
            block_index, heading_path, content_text, content_sha256
        ) VALUES (
            'user-1', ?, 'revision-1', 'memory.md', ?, ?, NULL,
            'memory body', ?
        )
        """,
        (fragment_id, block_kind, block_index, CONTENT_SHA256),
    )


def test_memory_semantic_index_children_cascade_with_fragment(tmp_path: Path) -> None:
    db_path = tmp_path / "runtime.db"
    prepare_test_database(db_path, BUSY_TIMEOUT_MS, load_default_migrations())
    with closing(sqlite3.connect(db_path)) as connection, connection:
        _configure_connection(connection, BUSY_TIMEOUT_MS)
        _insert_revision(connection)
    generation = ensure_user_embedding_generation(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        user_id="user-1",
        specification=SPECIFICATION,
    )
    entries = f"memory_embedding_entries_g{generation.generation_id}"
    vectors = f"memory_embedding_vectors_g{generation.generation_id}"
    with sqlite3.connect(db_path) as connection:
        _configure_connection(connection, BUSY_TIMEOUT_MS)
        _insert_fragment(
            connection,
            fragment_id="fragment-paragraph",
            block_kind="paragraph",
            block_index=1,
        )
        embedding_id = connection.execute(
            f"""
            INSERT INTO {entries}(
                user_id, generation_id, fragment_id, chunk_index, revision_id,
                fragment_content_sha256, chunk_content_sha256, created_at
            ) VALUES (
                'user-1', ?, 'fragment-paragraph', 0, 'revision-1', ?, ?,
                '2026-08-09T00:00:00Z'
            )
            """,
            (generation.generation_id, CONTENT_SHA256, CONTENT_SHA256),
        ).lastrowid
        connection.execute(
            f"""
            INSERT INTO {vectors}(
                embedding_id, embedding, user_id, revision_id
            ) VALUES (?, ?, 'user-1', 'revision-1')
            """,
            (embedding_id, sqlite3.Binary(b"\0" * 4 * SPECIFICATION.dimensions)),
        )
        before = _child_counts(connection, entries, vectors)
        connection.execute(
            "DELETE FROM memory_fragments WHERE fragment_id = 'fragment-paragraph'"
        )
        after = _child_counts(connection, entries, vectors)

    assert before == (1, 1, 1)
    assert after == (0, 0, 0)


def _child_counts(
    connection: sqlite3.Connection, entries: str, vectors: str
) -> tuple[int, ...]:
    return tuple(
        int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        for table in ("memory_embedding_work", entries, vectors)
    )
