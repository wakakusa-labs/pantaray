from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from pantaray_agents.local_runtime.runtime.action_messages import (
    StartedActionMessageResult,
)
from pantaray_agents.local_runtime.runtime.utc_timestamps import now_utc_iso
from pantaray_agents.local_runtime.tooling.bootstrap import (
    ensure_action_scratch_execution_context,
)
from pantaray_agents.schema.agent.action_message import (
    ACTION_PROJECT_REF_PATH_MAX_CODEPOINTS,
)

from .test_action_feedback_artifacts import _link
from .test_action_feedback_evidence import _finish, _prepare_action, _submit
from .test_action_feedback_evidence import runtime as runtime
from .test_action_feedback_results_http import _headers
from .test_action_feedback_results_http import client as client
from .worker_daemon_test_support import set_minimum_local_runtime_env

_USER = "user-1"
_OTHER_USER = "user-2"
_ORIGINAL = b"%PDF-1.7 original bytes"
_CHANGED = b"%PDF-1.7 updated draft"
_HTML = b"<html><h1>Release summary</h1></html>"


@dataclass(frozen=True, slots=True)
class PublishedFiles:
    run: StartedActionMessageResult
    completion_event_id: str
    pdf: Path
    html: Path
    uncaptured: Path

    def url(self, *, user_id: str = _USER, action_id: str | None = None) -> str:
        return f"/v1/agents/users/{user_id}/actions/{action_id or self.run.action_id}/final-files/read"

    def payload(self, path: Path) -> dict[str, str]:
        return {"completion_event_id": self.completion_event_id, "link_path": str(path)}


@pytest.fixture
async def published_files(
    runtime: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> PublishedFiles:
    set_minimum_local_runtime_env(
        monkeypatch=monkeypatch, db_path=runtime, tmp_path=tmp_path
    )
    run = _submit("original", "Create a release summary.")
    assert isinstance(run, StartedActionMessageResult)
    context = _prepare_action(runtime, run)
    workspace = ensure_action_scratch_execution_context(
        db_path=runtime,
        busy_timeout_ms=1_000,
        user_id=_USER,
        action_id=run.action_id,
        started_at=now_utc_iso(),
        allowed_tool_ids=(),
    ).workspace_path
    pdf = workspace / "release summary.pdf"
    pdf.write_bytes(_ORIGINAL)
    html = workspace / "release summary.html"
    html.write_bytes(_HTML)
    uncaptured = workspace / "missing companion.pdf"
    output = (
        f"[PDF]({_link(pdf)}) [HTML]({_link(html)}) [Companion]({_link(uncaptured)})"
    )
    completion_event_id, _ = await _finish(runtime, run, output=output, context=context)
    return PublishedFiles(run, completion_event_id, pdf, html, uncaptured)


@pytest.mark.asyncio
async def test_final_links_keep_the_bytes_of_each_completion(
    runtime: Path, published_files: PublishedFiles, client: TestClient
) -> None:
    published_files.pdf.write_bytes(_CHANGED)
    next_run = _submit(
        "follow-up", "Update the summary.", action_id=published_files.run.action_id
    )
    assert isinstance(next_run, StartedActionMessageResult)
    later_event_id, _ = await _finish(
        runtime, next_run, output=f"[PDF]({_link(published_files.pdf)})"
    )
    published_files.pdf.unlink()
    published_files.html.write_bytes(b"<html>Unpublished change</html>")

    for event_id, path, expected in (
        (published_files.completion_event_id, published_files.pdf, _ORIGINAL),
        (later_event_id, published_files.pdf, _CHANGED),
        (published_files.completion_event_id, published_files.html, _HTML),
    ):
        response = client.post(
            published_files.url(),
            headers=_headers(),
            json={"completion_event_id": event_id, "link_path": str(path)},
        )
        assert response.status_code == 200
        assert response.content == expected
        assert response.headers["Content-Type"] == "application/octet-stream"
        assert response.headers["Content-Disposition"] == (
            "attachment; filename*=UTF-8''" + quote(path.name, safe="")
        )
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["X-Content-Type-Options"] == "nosniff"

    # The prior run's file is unavailable from the later run's navigation.
    assert (
        client.post(
            published_files.url(),
            headers=_headers(),
            json={
                "completion_event_id": later_event_id,
                "link_path": str(published_files.html),
            },
        ).status_code
        == 404
    )


def test_final_file_requires_the_owner_action_event_and_exact_captured_link(
    published_files: PublishedFiles, client: TestClient
) -> None:
    payload = published_files.payload(published_files.pdf)
    url = published_files.url()
    assert client.post(url, json=payload).status_code == 401
    assert (
        client.post(url, headers=_headers(_OTHER_USER), json=payload).status_code == 403
    )
    assert (
        client.post(
            published_files.url(user_id=_OTHER_USER),
            headers=_headers(_OTHER_USER),
            json=payload,
        ).status_code
        == 404
    )
    assert (
        client.post(
            published_files.url(action_id="another-action"),
            headers=_headers(),
            json=payload,
        ).status_code
        == 404
    )

    # A live file cannot become visible later if capture originally missed it.
    published_files.uncaptured.write_bytes(b"%PDF-1.7 appeared after completion")
    for candidate in (
        published_files.payload(published_files.uncaptured),
        {**payload, "completion_event_id": "another-event"},
        {
            **payload,
            "link_path": f"{published_files.pdf.parent}/./{published_files.pdf.name}",
        },
    ):
        response = client.post(url, headers=_headers(), json=candidate)
        assert response.status_code == 404
        assert response.headers["Cache-Control"] == "no-store"
        assert candidate["link_path"] not in response.text

    for path in ("relative.pdf", "/" + "a" * ACTION_PROJECT_REF_PATH_MAX_CODEPOINTS):
        assert (
            client.post(
                url, headers=_headers(), json={**payload, "link_path": path}
            ).status_code
            == 422
        )


@pytest.mark.parametrize(
    ("damage", "expected_status"),
    [
        ("unpublished", 404),
        ("publication", 500),
        ("answer", 500),
        ("links", 500),
        ("bytes", 500),
    ],
)
def test_final_file_rejects_unpublished_or_corrupt_snapshots(
    runtime: Path,
    published_files: PublishedFiles,
    client: TestClient,
    damage: str,
    expected_status: int,
) -> None:
    event_id = published_files.completion_event_id
    storage = published_files.pdf.parent.parent
    snapshot_directory = storage / "feedback-artifacts" / f"event-{event_id}"
    if damage == "unpublished":
        with sqlite3.connect(runtime) as connection, connection:
            connection.execute(
                "DELETE FROM agent_process_events WHERE event_id = ?", (event_id,)
            )
    elif damage == "publication":
        with sqlite3.connect(runtime) as connection, connection:
            connection.execute(
                "UPDATE agent_process_events SET payload = json_set(payload, '$.data.final_output', ?) WHERE event_id = ?",
                ("Changed public answer", event_id),
            )
    elif damage == "bytes":
        (snapshot_directory / "artifact-0.bin").write_bytes(_CHANGED)
    else:
        manifest_path = snapshot_directory / "manifest.json"
        manifest = json.loads(manifest_path.read_bytes())
        if damage == "answer":
            manifest["answer_sha256"] = "0" * 64
        else:
            manifest["artifacts"][1]["link_path"] = str(published_files.pdf)
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    response = client.post(
        published_files.url(),
        headers=_headers(),
        json=published_files.payload(published_files.pdf),
    )
    assert response.status_code == expected_status
    assert response.headers["Cache-Control"] == "no-store"
    assert str(published_files.pdf) not in response.text
