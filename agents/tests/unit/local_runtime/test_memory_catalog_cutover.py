from __future__ import annotations

import sqlite3
from pathlib import Path

from pantaray_agents.local_runtime.memory_catalog.cutover import (
    run_memory_catalog_cutover,
)
from pantaray_agents.local_runtime.storage.migrations import (
    load_default_migrations,
)

from .migrated_db import prepare_test_database

BUSY_TIMEOUT_MS = 1_000
USER_ID = "user-1"
NOW = "2026-07-18T00:00:00Z"


def _bootstrap(tmp_path: Path) -> tuple[Path, Path]:
    db_path = tmp_path / "runtime.db"
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir()
    prepare_test_database(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        migrations=load_default_migrations(),
    )
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """
            INSERT INTO users(user_id, ui_language, created_at, updated_at)
            VALUES (?, 'ja', ?, ?)
            """,
            (USER_ID, NOW, NOW),
        )
    return db_path, artifact_root


def _insert_activity_log(
    connection: sqlite3.Connection, *, log_id: str, description: str, minute: int
) -> None:
    timestamp = f"2026-07-18T00:{minute:02d}:00Z"
    connection.execute(
        """
        INSERT INTO activity_logs(
            log_id, user_id, period_start, period_end, description, status,
            prompt_name, prompt_version, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, 'success', 'activity', '1.0', ?, ?)
        """,
        (log_id, USER_ID, timestamp, timestamp, description, timestamp, timestamp),
    )


def test_empty_cutover_retires_the_legacy_memory_tree(tmp_path: Path) -> None:
    db_path, artifact_root = _bootstrap(tmp_path)
    legacy_file = artifact_root / "memory" / "users" / USER_ID / "orphan.md"
    legacy_file.parent.mkdir(parents=True)
    legacy_file.write_text("retired memory", encoding="utf-8")

    run_memory_catalog_cutover(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        artifact_root=artifact_root,
    )

    assert not (artifact_root / "memory").exists()
    assert not tuple(tmp_path.glob("runtime.db.pre-memory-catalog-*.bak"))
    assert not tuple(tmp_path.glob("artifacts.pre-memory-catalog-*.bak"))
    residual_staging = artifact_root / "memory_catalog" / "cutover_staging" / "old"
    residual_staging.mkdir(parents=True)
    (residual_staging / "memory.md").write_text("staged memory", encoding="utf-8")
    residual_legacy = artifact_root / "memory" / "users" / USER_ID / "old.md"
    residual_legacy.parent.mkdir(parents=True)
    residual_legacy.write_text("legacy memory", encoding="utf-8")

    run_memory_catalog_cutover(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        artifact_root=artifact_root,
    )

    assert not (artifact_root / "memory_catalog" / "cutover_staging").exists()
    assert not (artifact_root / "memory").exists()
