"""Deliver an Action's latest verified revision to its authenticated owner."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import PurePosixPath
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Path, Response, status
from pydantic import BaseModel, ValidationError

from pantaray_agents.auth_http import get_current_user_id_from_token
from pantaray_agents.local_runtime.runtime.action_feedback_outcome import (
    VerifiedActionFeedbackReceipt,
    load_latest_verified_action_feedback,
)
from pantaray_agents.local_runtime.runtime.action_feedback_result_storage import (
    ActionFeedbackResult,
    ActionFeedbackResultStorageError,
    discard_action_feedback_result,
    read_action_feedback_result,
)
from pantaray_agents.local_runtime.runtime.runtime_env import (
    read_local_runtime_db_config,
)
from pantaray_agents.local_runtime.runtime.utc_timestamps import utc_now
from pantaray_agents.local_runtime.storage.migrations import MigrationError
from pantaray_agents.local_runtime.tooling.action_session_temp_paths import (
    ActionSessionTempPathError,
    ActionStoragePaths,
    resolve_action_storage_paths,
)

router = APIRouter(
    prefix="/v1/agents/users/{user_id}/actions/{action_id}/feedback-result",
    tags=["Action Agent"],
)

_READY_RESULT_LIFETIME = timedelta(hours=48)
_NO_STORE = {"Cache-Control": "no-store"}

type _Owner = Annotated[str, Depends(get_current_user_id_from_token)]


class ActionFeedbackFile(BaseModel):
    file_index: int
    name: str


class ActionFeedbackReadyResult(BaseModel):
    process_id: str
    feedback_step_id: str
    expires_at: datetime
    answer: str | None
    files: tuple[ActionFeedbackFile, ...]
    notes: str | None = None


def _expires_at(receipt: VerifiedActionFeedbackReceipt) -> datetime:
    return receipt.created_at + _READY_RESULT_LIFETIME


def _not_found() -> HTTPException:
    return HTTPException(
        status.HTTP_404_NOT_FOUND, "Action feedback result not found", headers=_NO_STORE
    )


def _unavailable() -> HTTPException:
    return HTTPException(
        status.HTTP_500_INTERNAL_SERVER_ERROR,
        "Action feedback result unavailable",
        headers=_NO_STORE,
    )


def _require_latest_result(
    *,
    user_id: str,
    action_id: str,
    resolved_user_id: str,
    process_id: str | None = None,
) -> tuple[ActionStoragePaths, VerifiedActionFeedbackReceipt]:
    if resolved_user_id != user_id:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "user_id mismatch", headers=_NO_STORE
        )

    try:
        db_path, busy_timeout_ms = read_local_runtime_db_config()
        database_uri = f"{db_path.resolve().as_uri()}?mode=ro"
        with closing(
            sqlite3.connect(database_uri, uri=True, timeout=busy_timeout_ms / 1000)
        ) as connection:
            receipt = load_latest_verified_action_feedback(
                connection, user_id=resolved_user_id, action_id=action_id
            )
        if (
            receipt is None
            or (process_id is not None and process_id != receipt.process_id)
            or utc_now() >= _expires_at(receipt)
        ):
            raise _not_found()
        storage = resolve_action_storage_paths(
            db_path=db_path, user_id=resolved_user_id, action_id=action_id
        )
        return storage, receipt
    except (
        MigrationError,
        ActionSessionTempPathError,
        ValidationError,
        sqlite3.Error,
        OSError,
    ):
        raise _unavailable() from None


def _read_ready_result(
    storage: ActionStoragePaths, receipt: VerifiedActionFeedbackReceipt
) -> ActionFeedbackResult:
    try:
        result = read_action_feedback_result(
            storage=storage,
            process_id=receipt.process_id,
            expected_sha256=receipt.outcome.result_sha256,
        )
    except ActionFeedbackResultStorageError:
        raise _unavailable() from None
    if result is None:
        raise _not_found()
    return result


@router.get(
    "", response_model=ActionFeedbackReadyResult, response_model_exclude_defaults=True
)
def action_feedback_result(
    user_id: str, action_id: str, response: Response, resolved_user_id: _Owner
) -> ActionFeedbackReadyResult:
    storage, receipt = _require_latest_result(
        user_id=user_id, action_id=action_id, resolved_user_id=resolved_user_id
    )
    result = _read_ready_result(storage, receipt)
    response.headers.update(_NO_STORE)
    return ActionFeedbackReadyResult(
        process_id=receipt.process_id,
        feedback_step_id=receipt.outcome.feedback_step_id,
        expires_at=_expires_at(receipt),
        answer=result.text,
        notes=result.notes,
        files=tuple(
            ActionFeedbackFile(file_index=index, name=PurePosixPath(file.key).name)
            for index, file in enumerate(result.files)
        ),
    )


@router.get("/{process_id}/files/{file_index}", response_class=Response)
def action_feedback_file(
    user_id: str,
    action_id: str,
    process_id: str,
    file_index: Annotated[int, Path(ge=0)],
    resolved_user_id: _Owner,
) -> Response:
    storage, receipt = _require_latest_result(
        user_id=user_id,
        action_id=action_id,
        resolved_user_id=resolved_user_id,
        process_id=process_id,
    )
    result = _read_ready_result(storage, receipt)
    if file_index >= len(result.files):
        raise _not_found()
    file = result.files[file_index]
    filename = quote(PurePosixPath(file.key).name, safe="")
    return Response(
        content=file.content,
        media_type="application/octet-stream",
        headers={
            **_NO_STORE,
            "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.delete("/{process_id}", status_code=status.HTTP_204_NO_CONTENT)
def discard_action_feedback(
    user_id: str, action_id: str, process_id: str, resolved_user_id: _Owner
) -> Response:
    storage, receipt = _require_latest_result(
        user_id=user_id,
        action_id=action_id,
        resolved_user_id=resolved_user_id,
        process_id=process_id,
    )
    try:
        discard_action_feedback_result(
            storage=storage,
            process_id=receipt.process_id,
            expected_sha256=receipt.outcome.result_sha256,
        )
    except ActionFeedbackResultStorageError:
        raise _unavailable() from None
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers=_NO_STORE)
