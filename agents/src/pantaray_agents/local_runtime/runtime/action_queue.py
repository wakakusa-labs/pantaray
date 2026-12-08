from __future__ import annotations

import json
import sqlite3

from pantaray_agents.tasks.types import ActionJobPayload

from .action_message_models import ActionMessageConflictError
from .job_enqueue import LocalJobEnqueueRequest, enqueue_local_job
from .job_payload_builder import build_action_job_payload
from .job_status import PROCESS_STATUS_ENQUEUED
from .job_types import ACTION_PROCESS_KIND, LOCAL_ACTION_JOB_TYPE


def build_local_action_enqueue_request(
    payload: ActionJobPayload,
    *,
    scheduled_at: str,
    suggestion_id: str | None,
) -> LocalJobEnqueueRequest:
    return {
        "job_id": payload["job_id"],
        "user_id": payload["user_id"],
        "job_type": LOCAL_ACTION_JOB_TYPE,
        "process_id": payload["process_id"],
        "process_kind": ACTION_PROCESS_KIND,
        "process_status": PROCESS_STATUS_ENQUEUED,
        "scheduled_at": scheduled_at,
        "logical_key": payload["action_id"],
        "payload_json": json.dumps(payload, ensure_ascii=False),
        "process_started_at": scheduled_at,
        "process_updated_at": scheduled_at,
        "process_heartbeat_at": scheduled_at,
        "process_next_event_seq": 1,
        "process_suggestion_id": suggestion_id,
        "process_action_id": payload["action_id"],
    }


def enqueue_action_message_job(
    *,
    connection: sqlite3.Connection,
    action_id: str,
    process_id: str,
    job_id: str,
    user_step_id: str,
    user_id: str,
    suggestion_id: str | None,
    created_at: str,
) -> None:
    payload = build_action_job_payload(
        {
            "job_id": job_id,
            "process_id": process_id,
            "action_id": action_id,
            "user_id": user_id,
            "continuation_ref": {
                "kind": "user_step",
                "user_step_id": user_step_id,
            },
        }
    )
    enqueue_result = enqueue_local_job(
        connection=connection,
        request=build_local_action_enqueue_request(
            payload,
            scheduled_at=created_at,
            suggestion_id=suggestion_id,
        ),
    )
    if not enqueue_result["inserted_new"]:
        raise ActionMessageConflictError(
            "Action already has an active USER message execution"
        )


__all__ = ["build_local_action_enqueue_request", "enqueue_action_message_job"]
