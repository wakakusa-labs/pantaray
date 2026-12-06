"""Run identity and enqueue for the periodic short Insight over raw Zanei.

When a run is enqueued is the `builtin.insight` hook's; see `local_runtime.hooks`.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final

from pantaray_agents.tasks.types import InsightJobPayload
from pantaray_agents.utils.timestamps import iso_z

from .job_enqueue import (
    LocalJobEnqueueRequest,
    LocalJobEnqueueResult,
    enqueue_local_job_with_connection,
)
from .job_status import PROCESS_STATUS_ENQUEUED
from .job_types import INSIGHT_PROCESS_KIND, LOCAL_INSIGHT_JOB_TYPE

# The `builtin.insight` hook fires every 15 minutes on the epoch-aligned grid,
# and each run covers the window its fire falls in.
SHORT_INSIGHT_WINDOW_SECONDS: Final[int] = 900

# A new identity prevents a 15-minute payload colliding with a persisted
# 4-minute job at the same window start during an application upgrade.
NAMESPACE_SHORT_INSIGHT: Final[uuid.UUID] = uuid.uuid5(
    uuid.NAMESPACE_URL, "pantaray:short_insight:v2"
)


def short_insight_window_start(now: datetime) -> datetime:
    epoch_seconds = int(now.astimezone(UTC).timestamp())
    aligned = epoch_seconds - epoch_seconds % SHORT_INSIGHT_WINDOW_SECONDS
    return datetime.fromtimestamp(aligned, UTC)


def _window_id(kind: str, *, user_id: str, window_start: str) -> str:
    return str(uuid.uuid5(NAMESPACE_SHORT_INSIGHT, f"{kind}:{user_id}:{window_start}"))


def build_short_insight_job_payload(
    *, user_id: str, window_start: datetime
) -> InsightJobPayload:
    """Derive one run per (user, window) so a repeated enqueue stays a no-op.

    Every field is derived from the window because `enqueue_local_job` compares
    the whole stored payload when a job id already exists.
    """
    period_start = iso_z(window_start)
    return {
        "job_id": _window_id("job", user_id=user_id, window_start=period_start),
        "process_id": _window_id("process", user_id=user_id, window_start=period_start),
        "insight_id": _window_id("insight", user_id=user_id, window_start=period_start),
        "user_id": user_id,
        "period_start": period_start,
        "period_end": iso_z(
            window_start + timedelta(seconds=SHORT_INSIGHT_WINDOW_SECONDS)
        ),
        "enqueued_at": period_start,
    }


def build_local_insight_enqueue_request(
    payload: InsightJobPayload,
) -> LocalJobEnqueueRequest:
    return {
        "job_id": payload["job_id"],
        "user_id": payload["user_id"],
        "job_type": LOCAL_INSIGHT_JOB_TYPE,
        "process_id": payload["process_id"],
        "process_kind": INSIGHT_PROCESS_KIND,
        "process_status": PROCESS_STATUS_ENQUEUED,
        "scheduled_at": payload["enqueued_at"],
        # One active short Insight per user; a later window waits for the run.
        "logical_key": payload["user_id"],
        "payload_json": json.dumps(payload, ensure_ascii=False),
        "process_started_at": payload["enqueued_at"],
        "process_updated_at": payload["enqueued_at"],
        "process_heartbeat_at": payload["enqueued_at"],
        "process_next_event_seq": 1,
        "process_suggestion_id": None,
    }


def enqueue_short_insight_job(
    *, db_path: Path, busy_timeout_ms: int, user_id: str, moment: datetime
) -> LocalJobEnqueueResult:
    """Enqueue the run of the window ``moment`` falls in; a repeat is a no-op."""
    payload = build_short_insight_job_payload(
        user_id=user_id, window_start=short_insight_window_start(moment)
    )
    return enqueue_local_job_with_connection(
        db_path=str(db_path),
        busy_timeout_ms=busy_timeout_ms,
        request=build_local_insight_enqueue_request(payload),
    )
