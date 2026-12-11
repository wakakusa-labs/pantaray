"""Return the committed result when an Action terminal event is replayed."""

from __future__ import annotations

import json
import sqlite3
from typing import cast

from pantaray_agents.action_status import (
    ActionProcessCompletedData,
    ActionTerminalStatus,
    FinalizeActionTerminalCommand,
)
from pantaray_agents.local_runtime.storage.migrations import MigrationError
from pantaray_agents.local_runtime.suggestion_state.action_terminal_projection import (
    ActionTerminalProjectionResult,
)
from pantaray_agents.local_runtime.suggestion_state.public_process_events import (
    read_public_process_event_sequence,
)


def read_action_terminal_replay_in_connection(
    *, connection: sqlite3.Connection, command: FinalizeActionTerminalCommand
) -> ActionTerminalProjectionResult | None:
    row = connection.execute(
        """
        SELECT terminal.payload_json
        FROM process_events AS terminal
        JOIN processes AS process ON process.process_id = terminal.process_id
        WHERE terminal.process_id = ? AND terminal.event_id = ?
          AND terminal.event_name = 'stream_end'
          AND process.user_id = ? AND process.action_id = ?
        """,
        (
            command.process_id,
            command.process_completed_event_id,
            command.user_id,
            command.action_id,
        ),
    ).fetchone()
    if row is None:
        return None

    sequence = read_public_process_event_sequence(
        connection=connection,
        event_id=command.process_completed_event_id,
        suggestion_id=command.suggestion_id,
        action_id=command.action_id,
        event_name="process_completed",
    )
    if sequence is None:
        raise MigrationError("stream_end exists without public process_completed event")
    decoded = json.loads(row[0])
    if not isinstance(decoded, dict):
        raise MigrationError("Stored Action terminal payload is invalid")
    payload = cast(ActionProcessCompletedData, decoded)
    status = payload.get("status")
    if status not in ("success", "error", "canceled"):
        raise MigrationError("Stored Action terminal has an invalid status")
    return ActionTerminalProjectionResult(
        process_completed_sequence=sequence,
        action_status=cast(ActionTerminalStatus, status),
        action_failure_code=payload.get("failure_code"),
        final_output=payload.get("final_output"),
        failure_stage=payload.get("failure_stage"),
        failure_message_public=payload.get("failure_message_public"),
    )
