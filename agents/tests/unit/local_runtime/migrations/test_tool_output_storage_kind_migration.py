from __future__ import annotations

import sqlite3
from pathlib import Path

from pantaray_agents.local_runtime.storage.migrations import (
    apply_migrations,
)

from .support import load_default_migrations

RETIRED_FORMAL_ENVELOPE_MIGRATION_NAME = "0075_formal_tool_step_output_envelope.sql"
RETIRED_CUTOVER_MIGRATION_NAME = "0075_formal_tool_step_cutover.sql"


def test_fresh_database_skips_retired_v75(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "runtime.db"
    migrations = load_default_migrations()
    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=1_000,
        migrations=migrations,
    )

    with sqlite3.connect(db_path) as connection:
        schema_state = connection.execute(
            """
            SELECT current_version, migration_name
            FROM schema_versions
            WHERE component = 'local_runtime'
            """
        ).fetchone()
        retired_run_count = connection.execute(
            """
            SELECT COUNT(*)
            FROM migration_journal
            WHERE migration_name IN (?, ?)
            """,
            (
                RETIRED_FORMAL_ENVELOPE_MIGRATION_NAME,
                RETIRED_CUTOVER_MIGRATION_NAME,
            ),
        ).fetchone()
    latest_migration = migrations[-1]
    assert schema_state == (latest_migration.version, latest_migration.name)
    assert retired_run_count == (0,)
