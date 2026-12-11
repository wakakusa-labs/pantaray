"""Expose independently verified files before and after a user's adoption."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel

from pantaray_agents.auth_http import get_current_user_id_from_token
from pantaray_agents.local_runtime.todos.ready_files import (
    ReadyFile,
    ReadyFileUnavailableError,
    adopt_ready_file,
    adopted_ready_file,
    discard_pending_ready_file,
    pending_ready_file,
    read_pending_ready_items,
)

router = APIRouter(prefix="/v1/agents/users/{user_id}", tags=["Ready"])
_READY = "/ready/suggestions"
_ADOPTED_FILE = "/todos/{todo_id}/ready-file"


def _require_owner(
    user_id: str, owner: Annotated[str, Depends(get_current_user_id_from_token)]
) -> str:
    if owner != user_id:
        raise HTTPException(403, "user_id mismatch")
    return owner


type _Owner = Annotated[str, Depends(_require_owner)]


class ReadyItem(BaseModel):
    id: str
    title: str
    filename: str
    expires_at: str


class ReadyList(BaseModel):
    items: list[ReadyItem]


class ReadyAdoption(BaseModel):
    todo_id: str


@router.get(_READY)
def list_ready(owner: _Owner, response: Response) -> ReadyList:
    response.headers["Cache-Control"] = "no-store"
    return ReadyList(
        items=[
            ReadyItem(
                id=item.suggestion_id,
                title=PurePosixPath(item.filename).stem,
                filename=item.filename,
                expires_at=item.expires_at,
            )
            for item in read_pending_ready_items(owner=owner)
        ]
    )


def _file_response(file: ReadyFile | None) -> Response:
    if file is None:
        raise HTTPException(404, "Ready file not found")
    filename = quote(file.filename, safe="")
    return Response(
        file.content,
        media_type="application/octet-stream",
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
        },
    )


@router.get(f"{_READY}/{{suggestion_id}}/file", response_class=Response)
def ready_file(suggestion_id: str, owner: _Owner) -> Response:
    try:
        return _file_response(
            pending_ready_file(owner=owner, suggestion_id=suggestion_id)
        )
    except ReadyFileUnavailableError as error:
        raise HTTPException(500, "Verified file unavailable") from error


@router.delete(f"{_READY}/{{suggestion_id}}", status_code=204)
def discard(suggestion_id: str, owner: _Owner) -> Response:
    discard_pending_ready_file(owner=owner, suggestion_id=suggestion_id)
    return Response(status_code=204)


@router.post(f"{_READY}/{{suggestion_id}}/adopt")
def adopt(suggestion_id: str, owner: _Owner) -> ReadyAdoption:
    try:
        todo_id = adopt_ready_file(owner=owner, suggestion_id=suggestion_id)
    except ReadyFileUnavailableError as error:
        raise HTTPException(500, "Verified file unavailable") from error
    if todo_id is None:
        raise HTTPException(404, "Ready file not found")
    return ReadyAdoption(todo_id=todo_id)


@router.head(_ADOPTED_FILE, response_class=Response)
@router.get(_ADOPTED_FILE, response_class=Response)
def todo_ready_file(todo_id: str, owner: _Owner) -> Response:
    try:
        return _file_response(adopted_ready_file(owner=owner, todo_id=todo_id))
    except ReadyFileUnavailableError as error:
        raise HTTPException(500, "Verified file unavailable") from error
