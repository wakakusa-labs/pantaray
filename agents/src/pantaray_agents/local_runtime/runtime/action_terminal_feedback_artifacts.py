"""Freeze published evidence under the Action's persisted file read authority."""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING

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

from .action_assistant_messages import read_published_action_commentary
from .action_feedback_artifacts import (
    COMMENTARY_EVIDENCE_SUFFIXES,
    ActionFeedbackArtifactError,
    ActionFeedbackArtifactSnapshot,
    capture_action_feedback_artifacts,
    commentary_artifact_snapshot_key,
)

if TYPE_CHECKING:
    from pantaray_agents.application.action.ports import ActionAssistantMessageEmission


logger = logging.getLogger(__name__)


def capture_terminal_feedback_artifacts(
    *, db_path: Path, busy_timeout_ms: int, command: FinalizeActionTerminalCommand
) -> ActionFeedbackArtifactSnapshot | None:
    if command.final_output is not None:
        return _capture_scoped_artifacts(
            db_path=db_path,
            busy_timeout_ms=busy_timeout_ms,
            user_id=command.user_id,
            action_id=command.action_id,
            snapshot_key=command.process_completed_event_id,
            content=command.final_output,
        )
    return None


def capture_commentary_feedback_artifacts(
    *,
    db_path: Path,
    busy_timeout_ms: int,
    user_id: str,
    action_id: str,
    job_id: str,
    process_id: str,
    step: ActionAssistantMessageEmission,
) -> None:
    """Freeze the committed commentary before the current job makes it public."""
    content = step.commentary
    if content is None:
        return
    try:
        database_uri = f"{db_path.resolve().as_uri()}?mode=ro"
        with closing(sqlite3.connect(database_uri, uri=True)) as connection:
            configure_connection(connection, busy_timeout_ms)
            connection.execute("BEGIN")
            if (
                read_published_action_commentary(
                    connection,
                    user_id=user_id,
                    action_id=action_id,
                    step_id=step.step_id,
                )
                is not None
            ):
                return
            committed = connection.execute(
                """
                SELECT 1
                FROM agent_action_steps AS step
                JOIN processes AS run ON run.process_id = step.adopted_process_id
                  AND run.user_id = step.user_id AND run.action_id = step.action_id
                WHERE step.step_id = ? AND step.user_id = ? AND step.action_id = ?
                  AND step.step_type = 'assistant_message'
                  AND step.step_name = 'assistant_commentary' AND step.status = 'success'
                  AND step.step_number = ? AND step.step_number > 0
                  AND step.llm_response_text = ?
                  AND run.process_id = ? AND run.current_job_id = ?
                  AND run.kind = 'action' AND run.status = 'running'
                  AND run.terminal_event_id IS NULL
                """,
                (
                    step.step_id,
                    user_id,
                    action_id,
                    step.step_number,
                    content,
                    process_id,
                    job_id,
                ),
            ).fetchone()
    except (MigrationError, OSError, sqlite3.Error) as error:
        logger.warning(
            "Action commentary artifact authority unavailable (%s)",
            type(error).__name__,
        )
        return
    if committed is not None:
        _capture_scoped_artifacts(
            db_path=db_path,
            busy_timeout_ms=busy_timeout_ms,
            user_id=user_id,
            action_id=action_id,
            snapshot_key=commentary_artifact_snapshot_key(step.step_id),
            content=content,
            allowed_suffixes=COMMENTARY_EVIDENCE_SUFFIXES,
        )


def _capture_scoped_artifacts(
    *,
    db_path: Path,
    busy_timeout_ms: int,
    user_id: str,
    action_id: str,
    snapshot_key: str,
    content: str,
    allowed_suffixes: frozenset[str] | None = None,
) -> ActionFeedbackArtifactSnapshot | None:
    try:
        authority = load_terminal_artifact_scope(
            db_path=db_path,
            busy_timeout_ms=busy_timeout_ms,
            user_id=user_id,
            action_id=action_id,
        )
        if authority is None:
            return None
        storage, scope = authority
        return capture_action_feedback_artifacts(
            storage=storage,
            terminal_event_id=snapshot_key,
            final_output=content,
            scope=scope,
            allowed_suffixes=allowed_suffixes,
        )
    except (
        ActionFeedbackArtifactError,
        ActionSessionTempPathError,
        MigrationError,
        OSError,
        sqlite3.Error,
    ) as error:
        # Capture failure leaves the public message intact and its evidence absent.
        logger.warning(
            "Action feedback artifact capture failed (%s)", type(error).__name__
        )
        return None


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
