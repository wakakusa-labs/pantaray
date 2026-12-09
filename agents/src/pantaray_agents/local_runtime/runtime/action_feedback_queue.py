"""Hand an adopted Action follow-up to the worker once."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path
from typing import TypedDict, cast

from pantaray_agents.hooks.engine import InboxEvent
from pantaray_agents.local_runtime.hooks.events import ActionFeedbackRequested
from pantaray_agents.local_runtime.hooks.inbox import consume_in_connection
from pantaray_agents.local_runtime.storage.migrations import MigrationError
from pantaray_agents.local_runtime.storage.migrations.connection import (
    configure_connection,
)
from pantaray_agents.local_runtime.storage.transactions import immediate_transaction

from .action_feedback_evidence import load_action_feedback_evidence_in_connection
from .job_enqueue import enqueue_local_job
from .job_types import ACTION_FEEDBACK_PROCESS_KIND, LOCAL_ACTION_FEEDBACK_JOB_TYPE


class ActionFeedbackJobPayload(TypedDict):
    job_id: str
    process_id: str
    user_id: str
    action_id: str
    feedback_step_id: str


def parse_action_feedback_job_payload_json(
    payload_json: str,
) -> ActionFeedbackJobPayload:
    try:
        payload = json.loads(payload_json)
    except json.JSONDecodeError:
        raise MigrationError("Invalid Action feedback job JSON") from None
    if (
        not isinstance(payload, dict)
        or payload.keys() != ActionFeedbackJobPayload.__required_keys__
        or any(
            not isinstance(value, str) or not value.strip()
            for value in payload.values()
        )
    ):
        raise MigrationError("Invalid Action feedback job identities")
    return cast(ActionFeedbackJobPayload, payload)


def enqueue_action_feedback_from_inbox(
    *,
    db_path: Path,
    busy_timeout_ms: int,
    user_id: str,
    hook_id: str,
    events: Sequence[InboxEvent],
    enqueued_at: str,
) -> None:
    """Consume one delivery, including one whose source vanished before the tick."""
    if not events:
        return
    event = events[0]
    action_id = event.payload.get("action_id")
    feedback_step_id = event.payload.get("feedback_step_id")
    if (
        event.name != ActionFeedbackRequested.NAME
        or not isinstance(action_id, str)
        or not action_id
        or not isinstance(feedback_step_id, str)
        or not feedback_step_id
    ):
        raise MigrationError("Invalid Action feedback inbox event")

    with closing(sqlite3.connect(db_path)) as connection:
        connection.row_factory = sqlite3.Row
        configure_connection(connection, busy_timeout_ms)
        with immediate_transaction(connection):
            if (
                load_action_feedback_evidence_in_connection(
                    connection=connection,
                    user_id=user_id,
                    action_id=action_id,
                    feedback_step_id=feedback_step_id,
                )
                is not None
            ):
                _enqueue(
                    connection,
                    user_id=user_id,
                    action_id=action_id,
                    feedback_step_id=feedback_step_id,
                    enqueued_at=enqueued_at,
                )
            consume_in_connection(
                connection, hook_id=hook_id, delivery_ids=(event.delivery_id,)
            )


def _enqueue(
    connection: sqlite3.Connection,
    *,
    user_id: str,
    action_id: str,
    feedback_step_id: str,
    enqueued_at: str,
) -> None:
    namespace = f"pantaray:action-feedback:{feedback_step_id}"
    payload: ActionFeedbackJobPayload = {
        "job_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{namespace}:job")),
        "process_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{namespace}:process")),
        "user_id": user_id,
        "action_id": action_id,
        "feedback_step_id": feedback_step_id,
    }
    enqueue_local_job(
        connection=connection,
        request={
            "job_id": payload["job_id"],
            "process_id": payload["process_id"],
            "user_id": user_id,
            "logical_key": feedback_step_id,
            "job_type": LOCAL_ACTION_FEEDBACK_JOB_TYPE,
            "process_kind": ACTION_FEEDBACK_PROCESS_KIND,
            "process_status": "enqueued",
            "scheduled_at": enqueued_at,
            "payload_json": json.dumps(payload),
            "process_started_at": enqueued_at,
            "process_updated_at": enqueued_at,
            "process_heartbeat_at": enqueued_at,
            "process_next_event_seq": 1,
            "process_action_id": action_id,
        },
    )
