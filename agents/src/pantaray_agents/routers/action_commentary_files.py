"""Serve the exact file captured when an Action commentary was published."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import PurePosixPath
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field

from pantaray_agents.auth_http import get_current_user_id_from_token
from pantaray_agents.local_runtime.runtime.action_commentary_artifacts import (
    load_published_commentary_artifacts,
)
from pantaray_agents.local_runtime.runtime.action_feedback_artifacts import (
    ActionFeedbackArtifactError,
)
from pantaray_agents.local_runtime.runtime.runtime_env import (
    read_local_runtime_db_config,
)
from pantaray_agents.local_runtime.storage.migrations import MigrationError
from pantaray_agents.local_runtime.tooling.action_session_temp_paths import (
    ActionSessionTempPathError,
)
from pantaray_agents.schema.agent.action_message import (
    ACTION_PROJECT_REF_PATH_MAX_CODEPOINTS,
    ActionMessageId,
)

router = APIRouter(
    prefix="/v1/agents/users/{user_id}/actions/{action_id}/commentary-files",
    tags=["Action Agent"],
)

_NO_STORE = {"Cache-Control": "no-store"}
type _Owner = Annotated[str, Depends(get_current_user_id_from_token)]


class ActionCommentaryFileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    step_id: ActionMessageId
    link_path: str = Field(
        max_length=ACTION_PROJECT_REF_PATH_MAX_CODEPOINTS, pattern=r"^/"
    )


@router.post("/read", response_class=Response)
def read_action_commentary_file(
    user_id: str,
    action_id: str,
    request: ActionCommentaryFileRequest,
    resolved_user_id: _Owner,
) -> Response:
    if resolved_user_id != user_id:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "user_id mismatch", headers=_NO_STORE
        )
    try:
        db_path, busy_timeout_ms = read_local_runtime_db_config()
        database_uri = f"{db_path.resolve().as_uri()}?mode=ro"
        with closing(
            sqlite3.connect(database_uri, uri=True, timeout=busy_timeout_ms / 1_000)
        ) as connection:
            snapshot = load_published_commentary_artifacts(
                connection,
                db_path=db_path,
                user_id=resolved_user_id,
                action_id=action_id,
                step_id=request.step_id,
            )
        content = None if snapshot is None else snapshot.read_file(request.link_path)
    except (
        ActionFeedbackArtifactError,
        ActionSessionTempPathError,
        MigrationError,
        OSError,
        sqlite3.Error,
    ):
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "Action commentary file unavailable",
            headers=_NO_STORE,
        ) from None
    if content is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "Action commentary file not found",
            headers=_NO_STORE,
        )
    filename = quote(PurePosixPath(request.link_path).name, safe="")
    return Response(
        content=content,
        media_type="application/octet-stream",
        headers={
            **_NO_STORE,
            "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
            "X-Content-Type-Options": "nosniff",
        },
    )
