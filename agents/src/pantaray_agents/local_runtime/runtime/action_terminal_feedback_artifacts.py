"""Freeze terminal evidence under the Action's persisted file read authority."""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from pathlib import Path

from pantaray_agents.action_status import FinalizeActionTerminalCommand
from pantaray_agents.local_runtime.storage.migrations import MigrationError
from pantaray_agents.local_runtime.suggestion_state.shared import configure_connection
from pantaray_agents.local_runtime.tooling.action_session_temp_paths import (
    ActionSessionTempPathError,
    ActionStoragePaths,
    resolve_action_storage_paths,
)
from pantaray_agents.local_runtime.tooling.outside_workspace_grant import (
    app_owned_roots,
)
from pantaray_agents.local_runtime.tooling.workspace_manifest_roots import (
    ManifestRoot,
    load_ready_manifest_roots_in_connection,
)
from pantaray_agents.schema.read_access import READ_ACCESS_SCOPE_WORKSPACE
from pantaray_agents.tools.files.private_storage import PrivateAppStorage
from pantaray_agents.tools.files.read_scope import ReadScope

from .action_feedback_artifacts import (
    ActionFeedbackArtifactError,
    capture_action_feedback_artifacts,
)

logger = logging.getLogger(__name__)


def capture_terminal_feedback_artifacts(
    *, db_path: Path, busy_timeout_ms: int, command: FinalizeActionTerminalCommand
) -> None:
    final_output = command.final_output
    if final_output is None:
        return
    try:
        authority = load_terminal_artifact_scope(
            db_path=db_path,
            busy_timeout_ms=busy_timeout_ms,
            user_id=command.user_id,
            action_id=command.action_id,
        )
        if authority is None:
            return
        storage, scope = authority
        capture_action_feedback_artifacts(
            storage=storage,
            terminal_event_id=command.process_completed_event_id,
            final_output=final_output,
            scope=scope,
        )
    except (
        ActionFeedbackArtifactError,
        ActionSessionTempPathError,
        MigrationError,
        OSError,
        sqlite3.Error,
    ) as error:
        # Snapshot failure leaves the user answer intact. Feedback verification
        # can report missing evidence without logging the document or its path.
        logger.warning(
            "Action feedback artifact capture failed (%s)", type(error).__name__
        )


def load_terminal_artifact_scope(
    *, db_path: Path, busy_timeout_ms: int, user_id: str, action_id: str
) -> tuple[ActionStoragePaths, ReadScope] | None:
    roots = _load_action_read_roots(
        db_path=db_path,
        busy_timeout_ms=busy_timeout_ms,
        user_id=user_id,
        action_id=action_id,
    )
    if not roots:
        return None
    storage = resolve_action_storage_paths(
        db_path=db_path, user_id=user_id, action_id=action_id
    )
    private_storage = PrivateAppStorage(
        storage_roots=app_owned_roots(db_path),
        readable_roots=(storage.workspace,),
    )
    return storage, ReadScope(
        # The private tool-results root can be absent until a tool spills.
        manifest_roots=tuple(
            root
            for root in roots
            if not private_storage.hides(root.canonical_real_path)
        ),
        cwd_path=storage.workspace,
        read_access_scope=READ_ACCESS_SCOPE_WORKSPACE,
        scratch_root_path=storage.workspace,
        private_storage=private_storage,
    )


def _load_action_read_roots(
    *, db_path: Path, busy_timeout_ms: int, user_id: str, action_id: str
) -> tuple[ManifestRoot, ...]:
    database_uri = f"{db_path.resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(database_uri, uri=True)) as connection:
        configure_connection(connection, busy_timeout_ms)
        connection.execute("BEGIN")
        manifest = connection.execute(
            """SELECT manifest_id FROM workspace_manifests
            WHERE user_id = ? AND action_id = ? AND status = 'ready'""",
            (user_id, action_id),
        ).fetchone()
        if manifest is None:
            return ()
        return load_ready_manifest_roots_in_connection(
            connection=connection, user_id=user_id, manifest_id=manifest["manifest_id"]
        )
