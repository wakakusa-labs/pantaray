from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pantaray_agents.agents.action_feedback.verification import (
    EvidenceRequirement,
    ReviewCriterion,
)
from pantaray_agents.app.shared import install_common_exception_handlers
from pantaray_agents.auth_http import authentication_failed_exception
from pantaray_agents.hooks.definitions import HookDefinition
from pantaray_agents.local_runtime.runtime.action_feedback_outcome import (
    record_verified_action_feedback_in_connection,
)
from pantaray_agents.local_runtime.runtime.action_feedback_queue import (
    parse_action_feedback_job_payload_json,
)
from pantaray_agents.local_runtime.runtime.action_feedback_result_storage import (
    ActionFeedbackResultFile,
    discard_action_feedback_result,
    read_action_feedback_result,
    store_verified_action_feedback_result,
)
from pantaray_agents.local_runtime.runtime.action_messages import (
    StartedActionMessageResult,
)
from pantaray_agents.local_runtime.runtime.job_claim import (
    claim_next_pending_job,
    finalize_local_job,
)
from pantaray_agents.local_runtime.runtime.job_types import (
    LOCAL_ACTION_FEEDBACK_JOB_TYPE,
)
from pantaray_agents.local_runtime.runtime.utc_timestamps import format_utc_iso
from pantaray_agents.local_runtime.storage.migrations.connection import (
    configure_connection,
)
from pantaray_agents.local_runtime.storage.transactions import immediate_transaction
from pantaray_agents.local_runtime.tooling.action_session_temp_paths import (
    ActionStoragePaths,
    resolve_action_storage_paths,
)
from pantaray_agents.routers import action_feedback_results
from pantaray_agents.routers.local.registry import register_local_routers

from .test_action_feedback_evidence import (
    _BUSY_TIMEOUT_MS,
    _OTHER_USER,
    _USER,
    _feedback_tick,
    _finish,
    _submit,
)
from .test_action_feedback_evidence import feedback_hook as feedback_hook
from .test_action_feedback_evidence import runtime as runtime
from .test_action_feedback_result_storage import _repair

_ANSWER = "Corrected release summary."
_FEEDBACK = "Lead with the updated release date."
_FILES = (
    ActionFeedbackResultFile("pages/résumé.html", b"<html>Corrected summary</html>"),
    ActionFeedbackResultFile("figures/draft.bin", b"\x00\xff\x80"),
)
_CRITERIA = (
    ReviewCriterion(
        "correctness",
        "Explain the corrected release date.",
        (EvidenceRequirement("candidate", "text"),),
    ),
)


@pytest.fixture
def client() -> Iterator[TestClient]:
    async def authenticate(token: str | None) -> str:
        if token not in {_USER, _OTHER_USER}:
            raise authentication_failed_exception()
        assert token is not None
        return token

    app = FastAPI()
    app.state.authenticate_request = authenticate
    register_local_routers(app)
    install_common_exception_handlers(app)
    with TestClient(app) as client:
        yield client


@dataclass(frozen=True, slots=True)
class PublishedResult:
    action_id: str
    process_id: str
    feedback_step_id: str
    digest: str
    storage: ActionStoragePaths

    def url(self, user_id: str = _USER) -> str:
        return f"/v1/agents/users/{user_id}/actions/{self.action_id}/feedback-result"


def _headers(user_id: str = _USER) -> dict[str, str]:
    return {"Authorization": f"Bearer {user_id}"}


async def _publish(
    db_path: Path,
    hook: HookDefinition,
    *,
    sequence: int,
    created_at: datetime,
    previous: StartedActionMessageResult | None = None,
    record_receipt: bool = True,
) -> tuple[PublishedResult, StartedActionMessageResult]:
    if previous is None:
        original = _submit("original", "Summarize the next release.")
        assert isinstance(original, StartedActionMessageResult)
        previous = original
    terminal, _ = await _finish(db_path, previous, output="Original release notes.")
    follow_up = _submit(f"feedback-{sequence}", _FEEDBACK, action_id=previous.action_id)
    assert isinstance(follow_up, StartedActionMessageResult)
    _feedback_tick(db_path, hook)
    job = claim_next_pending_job(
        db_path=str(db_path),
        busy_timeout_ms=_BUSY_TIMEOUT_MS,
        job_type=LOCAL_ACTION_FEEDBACK_JOB_TYPE,
        owner_user_id=_USER,
        claimed_by="feedback-worker",
        process_running_status="running",
        expected_process_pending_status="enqueued",
    )
    assert job is not None
    payload = parse_action_feedback_job_payload_json(job["payload_json"])
    assert payload["feedback_step_id"] == follow_up.user_step_id

    storage = resolve_action_storage_paths(
        db_path=db_path, user_id=_USER, action_id=follow_up.action_id
    )
    storage.workspace.mkdir(parents=True, exist_ok=True)
    repair = _repair(_ANSWER, _FILES)
    digest = store_verified_action_feedback_result(
        storage=storage, process_id=payload["process_id"], repair=repair, files=_FILES
    )
    if record_receipt:
        with closing(sqlite3.connect(db_path)) as connection:
            connection.row_factory = sqlite3.Row
            configure_connection(connection, _BUSY_TIMEOUT_MS)
            with immediate_transaction(connection):
                record_verified_action_feedback_in_connection(
                    connection=connection,
                    payload=payload,
                    repair=repair,
                    criteria=_CRITERIA,
                    feedback_excerpt=_FEEDBACK,
                    prior_terminal_event_id=terminal,
                    result_sha256=digest,
                    created_at=format_utc_iso(created_at),
                )
    finalize_local_job(
        db_path=str(db_path),
        busy_timeout_ms=_BUSY_TIMEOUT_MS,
        job_id=payload["job_id"],
        final_status="completed",
        process_final_status="success",
    )
    return (
        PublishedResult(
            action_id=follow_up.action_id,
            process_id=payload["process_id"],
            feedback_step_id=follow_up.user_step_id,
            digest=digest,
            storage=storage,
        ),
        follow_up,
    )


@pytest.mark.asyncio
async def test_only_authenticated_owner_can_fetch_metadata_and_verified_downloads(
    runtime: Path, feedback_hook: HookDefinition, client: TestClient
) -> None:
    created_at = datetime.now(UTC).replace(microsecond=0)
    package, _ = await _publish(
        runtime, feedback_hook, sequence=1, created_at=created_at
    )

    response = client.get(package.url(), headers=_headers())
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    result = response.json()
    expires_at = datetime.fromisoformat(result["expires_at"])
    assert expires_at.utcoffset() == timedelta(0)
    assert expires_at == created_at + timedelta(hours=48)
    assert result == {
        "process_id": package.process_id,
        "feedback_step_id": package.feedback_step_id,
        "expires_at": result["expires_at"],
        "answer": _ANSWER,
        "files": [
            {"file_index": 0, "name": "résumé.html"},
            {"file_index": 1, "name": "draft.bin"},
        ],
    }
    for index, file in enumerate(_FILES):
        url = f"{package.url()}/{package.process_id}/files/{index}"
        response = client.get(url, headers=_headers())
        assert response.status_code == 200
        assert response.content == file.content
        assert response.headers["Content-Type"] == "application/octet-stream"
        assert response.headers["Content-Disposition"] == (
            "attachment; filename*=UTF-8''" + quote(Path(file.key).name, safe="")
        )
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["Cache-Control"] == "no-store"

        assert client.get(url).status_code == 401
        assert client.get(url, headers=_headers(_OTHER_USER)).status_code == 403
        wrong_owner_url = url.replace(f"/{_USER}/", f"/{_OTHER_USER}/")
        denied = client.get(wrong_owner_url, headers=_headers(_OTHER_USER))
        assert denied.status_code == 404
        assert (
            _ANSWER not in denied.text
            and str(package.storage.action_root) not in denied.text
        )

    discard_url = f"{package.url()}/{package.process_id}"
    assert client.delete(discard_url, headers=_headers(_OTHER_USER)).status_code == 403
    assert client.get(package.url(), headers=_headers()).status_code == 200
    assert client.get(f"{discard_url}/files/2", headers=_headers()).status_code == 404


@pytest.mark.asyncio
async def test_without_receipt_the_private_package_is_unreachable(
    runtime: Path, feedback_hook: HookDefinition, client: TestClient
) -> None:
    package, _ = await _publish(
        runtime,
        feedback_hook,
        sequence=1,
        created_at=datetime.now(UTC),
        record_receipt=False,
    )
    assert client.get(package.url(), headers=_headers()).status_code == 404
    assert (
        client.get(
            f"{package.url()}/{package.process_id}/files/0", headers=_headers()
        ).status_code
        == 404
    )
    assert (
        client.delete(
            f"{package.url()}/{package.process_id}", headers=_headers()
        ).status_code
        == 404
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("unavailable", "expected_status"),
    [("discarded", 404), ("missing", 404), ("expired", 404), ("damaged", 500)],
)
async def test_latest_result_never_falls_back_to_an_older_receipt(
    runtime: Path,
    feedback_hook: HookDefinition,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    unavailable: str,
    expected_status: int,
) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    older, previous = await _publish(
        runtime, feedback_hook, sequence=1, created_at=now - timedelta(hours=1)
    )
    latest, _ = await _publish(
        runtime, feedback_hook, sequence=2, created_at=now, previous=previous
    )
    root = latest.url()
    latest_url = f"{root}/{latest.process_id}"
    older_url = f"{root}/{older.process_id}"
    monkeypatch.setattr(action_feedback_results, "utc_now", lambda: now)
    assert (
        client.get(root, headers=_headers()).json()["process_id"] == latest.process_id
    )
    assert client.get(f"{older_url}/files/0", headers=_headers()).status_code == 404
    assert client.delete(older_url, headers=_headers()).status_code == 404

    if unavailable == "discarded":
        for _ in range(2):
            deleted = client.delete(latest_url, headers=_headers())
            assert deleted.status_code == 204
            assert deleted.headers["Cache-Control"] == "no-store"
    elif unavailable == "missing":
        discard_action_feedback_result(
            storage=latest.storage,
            process_id=latest.process_id,
            expected_sha256=latest.digest,
        )
    elif unavailable == "expired":
        expiry = now + timedelta(hours=48)
        monkeypatch.setattr(
            action_feedback_results,
            "utc_now",
            lambda: expiry - timedelta(microseconds=1),
        )
        response = client.get(root, headers=_headers())
        assert response.status_code == 200
        assert datetime.fromisoformat(response.json()["expires_at"]) == expiry
        assert (
            client.get(f"{latest_url}/files/0", headers=_headers()).status_code == 200
        )
        monkeypatch.setattr(action_feedback_results, "utc_now", lambda: expiry)
        assert client.delete(latest_url, headers=_headers()).status_code == 404
    else:
        package = next(
            (latest.storage.action_root / "feedback-results").glob(
                f"*-{latest.digest}.zip"
            )
        )
        package.write_bytes(b"damaged package")

    for url in (root, f"{latest_url}/files/0"):
        response = client.get(url, headers=_headers())
        assert response.status_code == expected_status
        assert response.headers["Cache-Control"] == "no-store"
        assert (
            _ANSWER not in response.text
            and str(latest.storage.action_root) not in response.text
        )
    assert client.get(f"{older_url}/files/0", headers=_headers()).status_code == 404
    assert (
        read_action_feedback_result(
            storage=older.storage,
            process_id=older.process_id,
            expected_sha256=older.digest,
        )
        is not None
    )
