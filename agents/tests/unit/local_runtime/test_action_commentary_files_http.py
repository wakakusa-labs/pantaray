from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from pantaray_agents.local_runtime.runtime.action_commentary_artifacts import (
    load_published_commentary_artifacts,
)
from pantaray_agents.local_runtime.runtime.action_feedback_artifacts import (
    COMMENTARY_EVIDENCE_SUFFIXES,
    ActionFeedbackArtifactError,
    capture_action_feedback_artifacts,
    commentary_artifact_snapshot_key,
)
from pantaray_agents.local_runtime.runtime.action_terminal_feedback_artifacts import (
    load_terminal_artifact_scope,
)
from pantaray_agents.local_runtime.runtime.process_events import (
    append_local_action_step_event,
)
from pantaray_agents.local_runtime.tooling.documents import MAX_DOCUMENT_BYTES
from pantaray_agents.schema.action_conversation import ActionAssistantMessageEventData
from pantaray_agents.schema.agent.action_message import (
    ACTION_PROJECT_REF_PATH_MAX_CODEPOINTS,
)

from .test_action_feedback_results_http import _headers
from .test_action_feedback_results_http import client as client
from .test_action_terminal_repository import BUSY_TIMEOUT_MS, LinkedAction
from .test_action_terminal_repository import linked_action as linked_action

_USER = "user-1"
_OTHER_USER = "user-2"
_ACTION = "action-1"
_PROCESS = "process-1"
_STEP = "shared-release"
_PDF = b"%PDF-1.7 original bytes"
_HTML = b"<html><h1>Release notes as shared</h1></html>"


@dataclass(frozen=True, slots=True)
class SharedFiles:
    db_path: Path
    pdf: Path
    html: Path
    private: Path
    too_large: Path
    snapshot_directory: Path
    publication_id: str

    def url(self, user_id: str = _USER) -> str:
        return f"/v1/agents/users/{user_id}/actions/{_ACTION}/commentary-files/read"


@pytest.fixture
def shared_files(
    linked_action: LinkedAction, monkeypatch: pytest.MonkeyPatch
) -> SharedFiles:
    repo, storage, pdf, _ = linked_action
    html = storage.workspace / "release notes.html"
    html.write_bytes(_HTML)
    private = repo.db_path.parent / "internal.pdf"
    private.write_bytes(b"%PDF-1.7 not shared")
    too_large = storage.workspace / "large.pdf"
    with too_large.open("wb") as handle:
        handle.truncate(MAX_DOCUMENT_BYTES + 1)
    content = "\n".join(
        f"[{path.name}](pantaray-{path.as_uri()})"
        for path in (pdf, html, private, too_large)
    )
    with sqlite3.connect(repo.db_path) as connection, connection:
        connection.execute(
            """
            INSERT INTO agent_action_steps(
                step_id, action_id, user_id, step_type, step_name, step_number,
                local_step_number, short_step_id, status, goal_handle, retry_count,
                prompt_tokens, completion_tokens, llm_response_text, adopted_process_id,
                started_at, completed_at, created_at
            ) VALUES (?, ?, ?, 'assistant_message', 'assistant_commentary',
                2, 2, 'S-2-ASSISTANT', 'success', 'S', 0, 0, 0, ?, ?,
                '2026-03-24T00:00:02Z', '2026-03-24T00:00:02Z', '2026-03-24T00:00:02Z')
            """,
            (_STEP, _ACTION, _USER, content, _PROCESS),
        )
    monkeypatch.setenv("LOCAL_DB_PATH", str(repo.db_path))
    monkeypatch.setenv("LOCAL_DB_BUSY_TIMEOUT_MS", str(BUSY_TIMEOUT_MS))
    monkeypatch.setenv("LOCAL_ARTIFACT_ROOT", str(repo.db_path.parent / "artifacts"))
    authority = load_terminal_artifact_scope(
        db_path=repo.db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        user_id=_USER,
        action_id=_ACTION,
    )
    assert authority is not None
    storage, scope = authority
    assert (
        capture_action_feedback_artifacts(
            storage=storage,
            terminal_event_id=commentary_artifact_snapshot_key(_STEP),
            final_output=content,
            scope=scope,
            allowed_suffixes=COMMENTARY_EVIDENCE_SUFFIXES,
        )
        is not None
    )
    publication_id = append_local_action_step_event(
        db_path=repo.db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        process_id=_PROCESS,
        payload=ActionAssistantMessageEventData(
            action_id=_ACTION,
            process_id=_PROCESS,
            step_kind="assistant",
            step_id=_STEP,
            step_number=2,
            status="success",
        ).model_dump(mode="json"),
    )
    assert publication_id is not None
    return SharedFiles(
        repo.db_path,
        pdf,
        html,
        private,
        too_large,
        storage.action_root
        / "feedback-artifacts"
        / f"event-{commentary_artifact_snapshot_key(_STEP)}",
        publication_id,
    )


def test_owner_download_gets_frozen_bytes_after_workspace_overwrite(
    shared_files: SharedFiles, client: TestClient
) -> None:
    for path, original in ((shared_files.pdf, _PDF), (shared_files.html, _HTML)):
        path.write_bytes(b"Changed workspace content")
        payload = {"step_id": _STEP, "link_path": str(path)}
        for _ in range(2):
            reply = client.post(shared_files.url(), headers=_headers(), json=payload)
            assert reply.status_code == 200
            assert reply.content == original
            assert reply.headers["Content-Type"] == "application/octet-stream"
            assert reply.headers["Content-Disposition"] == (
                "attachment; filename*=UTF-8''" + quote(path.name, safe="")
            )
            assert reply.headers["Cache-Control"] == "no-store"
            assert reply.headers["X-Content-Type-Options"] == "nosniff"
    payload = {"step_id": _STEP, "link_path": str(shared_files.pdf)}
    assert client.post(shared_files.url(), json=payload).status_code == 401
    assert (
        client.post(
            shared_files.url(), headers=_headers(_OTHER_USER), json=payload
        ).status_code
        == 403
    )
    assert (
        client.post(
            shared_files.url(_OTHER_USER), headers=_headers(_OTHER_USER), json=payload
        ).status_code
        == 404
    )


def test_wrong_or_uncaptured_links_do_not_read_local_files(
    shared_files: SharedFiles, client: TestClient
) -> None:
    alias = f"{shared_files.pdf.parent}/./{shared_files.pdf.name}"
    for step, path in (
        ("unrelated-step", str(shared_files.pdf)),
        (_STEP, alias),
        (_STEP, str(shared_files.private)),
        (_STEP, str(shared_files.too_large)),
    ):
        reply = client.post(
            shared_files.url(),
            headers=_headers(),
            json={"step_id": step, "link_path": path},
        )
        assert reply.status_code == 404
        assert reply.headers["Cache-Control"] == "no-store"
        assert path not in reply.text

    payload = {
        "step_id": _STEP,
        "link_path": "/" + "a" * ACTION_PROJECT_REF_PATH_MAX_CODEPOINTS,
    }
    assert (
        client.post(shared_files.url(), headers=_headers(), json=payload).status_code
        == 422
    )


@pytest.mark.parametrize(
    "damage",
    [
        "publication",
        "snapshot",
        "commentary",
        "inventory-link",
        "bytes",
        "inventory-budget",
    ],
)
def test_download_fails_closed_for_unpublished_or_unverified_contents(
    shared_files: SharedFiles, client: TestClient, damage: str
) -> None:
    if damage in {"publication", "commentary"}:
        with sqlite3.connect(shared_files.db_path) as connection, connection:
            if damage == "publication":
                connection.execute(
                    "DELETE FROM process_events WHERE event_id = ?",
                    (shared_files.publication_id,),
                )
            else:
                connection.execute(
                    """UPDATE agent_action_steps SET llm_response_text = llm_response_text || ' changed'
                    WHERE step_id = ?""",
                    (_STEP,),
                )
    elif damage == "snapshot":
        shared_files.snapshot_directory.rename(
            shared_files.snapshot_directory.with_name("no-readable-snapshot")
        )
    elif damage == "bytes":
        (shared_files.snapshot_directory / "artifact-0.bin").write_bytes(b"changed")
    else:
        manifest_path = shared_files.snapshot_directory / "manifest.json"
        manifest = json.loads(manifest_path.read_bytes())
        if damage == "inventory-link":
            manifest["artifacts"][0]["link_path"] = str(shared_files.private)
        else:
            manifest["artifacts"][1]["byte_size"] = MAX_DOCUMENT_BYTES
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    path = shared_files.private if damage == "inventory-link" else shared_files.pdf
    reply = client.post(
        shared_files.url(),
        headers=_headers(),
        json={"step_id": _STEP, "link_path": str(path)},
    )
    assert reply.status_code == (404 if damage in {"publication", "snapshot"} else 500)
    assert reply.headers["Cache-Control"] == "no-store"
    assert str(path) not in reply.text
    assert _PDF not in reply.content


def test_replacing_the_manifest_after_loading_cannot_change_a_selection(
    shared_files: SharedFiles,
) -> None:
    with sqlite3.connect(shared_files.db_path) as connection:
        source = load_published_commentary_artifacts(
            connection,
            db_path=shared_files.db_path,
            user_id=_USER,
            action_id=_ACTION,
            step_id=_STEP,
        )
    assert source is not None
    manifest_path = shared_files.snapshot_directory / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    # The stored file and its digest still agree. Only the metadata used for
    # selection has changed since the owner-bound inventory was accepted.
    manifest["artifacts"][0]["relative_path"] = "different.pdf"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ActionFeedbackArtifactError, match="snapshot changed"):
        source.read_file(str(shared_files.pdf))
