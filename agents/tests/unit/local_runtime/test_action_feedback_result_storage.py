from __future__ import annotations

import hashlib
import json
import stat
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier
from typing import Literal
from zipfile import ZipFile

import pytest

from pantaray_agents.agents.action_feedback.repair import (
    CANDIDATE_ANSWER_ID,
    CANDIDATE_NOTES_ID,
    RepairArtifact,
    RepairCandidate,
    VerifiedRepair,
)
from pantaray_agents.agents.action_feedback.verification import (
    CriterionFinding,
    QualityReview,
    ReviewCitation,
    ReviewEvidence,
)
from pantaray_agents.local_runtime import descriptor_write
from pantaray_agents.local_runtime.runtime.action_feedback_result_storage import (
    ActionFeedbackResult,
    ActionFeedbackResultFile,
    ActionFeedbackResultStorageError,
    discard_action_feedback_result,
    read_action_feedback_result,
    store_verified_action_feedback_result,
)
from pantaray_agents.local_runtime.tooling.action_session_temp_paths import (
    ActionStoragePaths,
    resolve_action_storage_paths,
)
from pantaray_agents.local_runtime.tooling.documents import MAX_DOCUMENT_BYTES
from pantaray_agents.schema.agent.suggestion import SUGGESTION_ARTIFACTS_MAX_COUNT

_PROCESS_ID = "feedback-process"
_FILES = (
    ActionFeedbackResultFile("report.md", b"Corrected report\n"),
    ActionFeedbackResultFile("assets/graphic.bin", b"\x00\xff\r\n"),
)


@pytest.fixture
def storage(tmp_path: Path) -> ActionStoragePaths:
    paths = resolve_action_storage_paths(
        db_path=tmp_path / "state.db", user_id="owner", action_id="action"
    )
    paths.workspace.mkdir(parents=True, mode=0o700)
    return paths


def _repair(
    text: str | None,
    files: tuple[ActionFeedbackResultFile, ...],
    *,
    status: Literal["pass", "fail", "missing_evidence"] = "pass",
    notes: str | None = None,
) -> VerifiedRepair:
    artifacts = tuple(
        RepairArtifact(
            key=file.key,
            sha256=hashlib.sha256(file.content).hexdigest(),
            evidence=(
                ReviewEvidence(
                    evidence_id=f"file:{index}",
                    role="candidate",
                    locator=f"File {index}",
                    text="File content",
                ),
            ),
        )
        for index, file in enumerate(files)
    )
    citations = tuple(
        ReviewCitation(evidence_id=unit.evidence_id, modality="text", quote=unit.text)
        for artifact in artifacts
        for unit in artifact.evidence
    )
    if text is not None:
        citations += (
            ReviewCitation(
                evidence_id=CANDIDATE_ANSWER_ID, modality="text", quote="Corrected"
            ),
        )
    if notes is not None:
        citations += (
            ReviewCitation(
                evidence_id=CANDIDATE_NOTES_ID, modality="text", quote=notes
            ),
        )
    return VerifiedRepair(
        candidate=RepairCandidate(text=text, artifacts=artifacts, notes=notes),
        review=QualityReview(
            findings=(
                CriterionFinding(
                    criterion_id="correctness",
                    status=status,
                    reason="The requested correction is addressed.",
                    citations=citations,
                ),
            )
        ),
        attempts=1,
    )


@pytest.mark.parametrize(
    ("text", "files", "notes"),
    [
        (None, _FILES, None),
        ("Corrected café\n", (), None),
        ("Corrected café\n", _FILES, None),
        ("Corrected café\n", (), "Confirm the recipient.\n"),
    ],
)
def test_verified_package_round_trips_exact_content(
    storage: ActionStoragePaths,
    text: str | None,
    files: tuple[ActionFeedbackResultFile, ...],
    notes: str | None,
) -> None:
    sha256 = store_verified_action_feedback_result(
        storage=storage,
        process_id=_PROCESS_ID,
        repair=_repair(text, files, notes=notes),
        files=files,
    )

    assert read_action_feedback_result(
        storage=storage, process_id=_PROCESS_ID, expected_sha256=sha256
    ) == ActionFeedbackResult(text=text, files=files, notes=notes)
    (package,) = (storage.action_root / "feedback-results").iterdir()
    with ZipFile(package) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        if notes is None:
            assert "has_notes" not in manifest
            assert "notes.txt" not in archive.namelist()
        else:
            assert manifest["has_notes"] is True
            assert archive.read("notes.txt").decode("utf-8") == notes
    assert stat.S_IMODE(package.stat().st_mode) == 0o600
    assert not list(storage.workspace.iterdir())


@pytest.mark.parametrize("status", ["fail", "missing_evidence"])
def test_nonpassing_review_never_creates_a_package(
    storage: ActionStoragePaths, status: Literal["fail", "missing_evidence"]
) -> None:
    with pytest.raises(ActionFeedbackResultStorageError, match="did not pass"):
        store_verified_action_feedback_result(
            storage=storage,
            process_id=_PROCESS_ID,
            repair=_repair(None, _FILES, status=status),
            files=_FILES,
        )
    assert not (storage.action_root / "feedback-results").exists()


@pytest.mark.parametrize(
    "evidence_id", ["file:0", CANDIDATE_ANSWER_ID, CANDIDATE_NOTES_ID]
)
def test_passing_review_must_cover_the_whole_result(
    storage: ActionStoragePaths, evidence_id: str
) -> None:
    repair = _repair("Corrected", _FILES, notes="Confirm the recipient.")
    finding = repair.review.findings[0]
    citations = tuple(
        citation
        for citation in finding.citations
        if citation.evidence_id != evidence_id
    )
    repair = replace(
        repair,
        review=QualityReview((finding.model_copy(update={"citations": citations}),)),
    )
    with pytest.raises(ActionFeedbackResultStorageError, match="not fully reviewed"):
        store_verified_action_feedback_result(
            storage=storage, process_id=_PROCESS_ID, repair=repair, files=_FILES
        )
    assert not (storage.action_root / "feedback-results").exists()


@pytest.mark.parametrize(
    "files",
    [
        (),
        (_FILES[0],),
        _FILES[::-1],
        (*_FILES, ActionFeedbackResultFile("more", b"data")),
    ],
)
def test_supplied_file_inventory_must_match_the_review(
    storage: ActionStoragePaths, files: tuple[ActionFeedbackResultFile, ...]
) -> None:
    with pytest.raises(ActionFeedbackResultStorageError, match="files differ"):
        store_verified_action_feedback_result(
            storage=storage,
            process_id=_PROCESS_ID,
            repair=_repair(None, _FILES),
            files=files,
        )
    assert not (storage.action_root / "feedback-results").exists()


@pytest.mark.parametrize("index", [0, 1])
def test_one_mismatched_file_rejects_the_entire_result(
    storage: ActionStoragePaths, index: int
) -> None:
    files = list(_FILES)
    files[index] = replace(files[index], content=b"*" * len(files[index].content))
    with pytest.raises(ActionFeedbackResultStorageError, match="bytes differ"):
        store_verified_action_feedback_result(
            storage=storage,
            process_id=_PROCESS_ID,
            repair=_repair(None, _FILES),
            files=tuple(files),
        )
    assert not (storage.action_root / "feedback-results").exists()


@pytest.mark.parametrize(
    "keys",
    [
        ("../escape",),
        ("first", "first"),
        tuple(str(index) for index in range(SUGGESTION_ARTIFACTS_MAX_COUNT + 1)),
    ],
)
def test_candidate_paths_have_the_existing_inventory_constraints(
    storage: ActionStoragePaths, keys: tuple[str, ...]
) -> None:
    files = tuple(ActionFeedbackResultFile(key, b"test") for key in keys)
    with pytest.raises(
        ActionFeedbackResultStorageError,
        match="result metadata",
    ):
        store_verified_action_feedback_result(
            storage=storage,
            process_id=_PROCESS_ID,
            repair=_repair(None, files),
            files=files,
        )
    assert not (storage.action_root / "feedback-results").exists()


def test_answer_and_files_share_the_byte_limit(storage: ActionStoragePaths) -> None:
    files = (ActionFeedbackResultFile("large.bin", b"\0" * (MAX_DOCUMENT_BYTES - 1)),)
    with pytest.raises(ActionFeedbackResultStorageError, match="document byte budget"):
        store_verified_action_feedback_result(
            storage=storage,
            process_id=_PROCESS_ID,
            repair=_repair("é", files),
            files=files,
        )
    assert not (storage.action_root / "feedback-results").exists()


def test_concurrent_identical_writes_leave_one_result(
    storage: ActionStoragePaths,
) -> None:
    repair = _repair(None, _FILES)
    writers = 4
    barrier = Barrier(writers)

    def put() -> str:
        barrier.wait(timeout=5)
        return store_verified_action_feedback_result(
            storage=storage, process_id=_PROCESS_ID, repair=repair, files=_FILES
        )

    with ThreadPoolExecutor(max_workers=writers) as pool:
        pending = [pool.submit(put) for _ in range(writers)]
        digests = [future.result() for future in pending]

    assert len(set(digests)) == 1
    assert len(list((storage.action_root / "feedback-results").iterdir())) == 1
    assert read_action_feedback_result(
        storage=storage, process_id=_PROCESS_ID, expected_sha256=digests[0]
    ) == ActionFeedbackResult(text=None, files=_FILES)


def test_failed_atomic_publish_leaves_nothing_and_can_be_retried(
    storage: ActionStoragePaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    repair = _repair(None, _FILES)

    def failed_link(*args: object, **kwargs: object) -> None:
        raise OSError("simulated link failure")

    with monkeypatch.context() as context:
        context.setattr(descriptor_write.os, "link", failed_link)
        with pytest.raises(ActionFeedbackResultStorageError, match="Cannot store"):
            store_verified_action_feedback_result(
                storage=storage, process_id=_PROCESS_ID, repair=repair, files=_FILES
            )
    assert not list((storage.action_root / "feedback-results").iterdir())

    sha256 = store_verified_action_feedback_result(
        storage=storage, process_id=_PROCESS_ID, repair=repair, files=_FILES
    )
    assert read_action_feedback_result(
        storage=storage, process_id=_PROCESS_ID, expected_sha256=sha256
    ) == ActionFeedbackResult(text=None, files=_FILES)


def test_receipt_cannot_read_or_discard_results_from_another_process_or_owner(
    storage: ActionStoragePaths,
) -> None:
    repair = _repair(None, _FILES)
    other_storage = resolve_action_storage_paths(
        db_path=storage.storage_base / "state.db",
        user_id="another-owner",
        action_id="action",
    )
    other_storage.workspace.mkdir(parents=True)
    other_action = resolve_action_storage_paths(
        db_path=storage.storage_base / "state.db",
        user_id="owner",
        action_id="another-action",
    )
    other_action.workspace.mkdir(parents=True)
    digest = store_verified_action_feedback_result(
        storage=storage, process_id=_PROCESS_ID, repair=repair, files=_FILES
    )
    for alternate_storage, alternate_process in (
        (storage, "another-process"),
        (other_action, _PROCESS_ID),
        (other_storage, _PROCESS_ID),
    ):
        assert (
            read_action_feedback_result(
                storage=alternate_storage,
                process_id=alternate_process,
                expected_sha256=digest,
            )
            is None
        )
        discard_action_feedback_result(
            storage=alternate_storage,
            process_id=alternate_process,
            expected_sha256=digest,
        )

    assert read_action_feedback_result(
        storage=storage, process_id=_PROCESS_ID, expected_sha256=digest
    ) == ActionFeedbackResult(text=None, files=_FILES)
    discard_action_feedback_result(
        storage=storage, process_id=_PROCESS_ID, expected_sha256=digest
    )
    discard_action_feedback_result(
        storage=storage, process_id=_PROCESS_ID, expected_sha256=digest
    )
    assert (
        read_action_feedback_result(
            storage=storage, process_id=_PROCESS_ID, expected_sha256=digest
        )
        is None
    )


def test_copy_under_another_owner_cannot_substitute_for_that_owners_bytes(
    storage: ActionStoragePaths,
) -> None:
    repair = _repair(None, _FILES)
    other_storage = resolve_action_storage_paths(
        db_path=storage.storage_base / "state.db",
        user_id="another-owner",
        action_id="action",
    )
    other_storage.workspace.mkdir(parents=True)
    digest = store_verified_action_feedback_result(
        storage=storage, process_id=_PROCESS_ID, repair=repair, files=_FILES
    )
    other_digest = store_verified_action_feedback_result(
        storage=other_storage, process_id=_PROCESS_ID, repair=repair, files=_FILES
    )
    assert digest != other_digest
    (source,) = (storage.action_root / "feedback-results").iterdir()
    (target,) = (other_storage.action_root / "feedback-results").iterdir()
    forged_target = target.with_name(target.name.replace(other_digest, digest))
    forged_target.write_bytes(source.read_bytes())

    with pytest.raises(ActionFeedbackResultStorageError, match="different process"):
        read_action_feedback_result(
            storage=other_storage, process_id=_PROCESS_ID, expected_sha256=digest
        )


def test_corrupt_package_cannot_be_read_or_confirmed_as_a_retry(
    storage: ActionStoragePaths,
) -> None:
    repair = _repair(None, _FILES)
    sha256 = store_verified_action_feedback_result(
        storage=storage, process_id=_PROCESS_ID, repair=repair, files=_FILES
    )
    (package,) = (storage.action_root / "feedback-results").iterdir()
    data = package.read_bytes()
    package.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))

    with pytest.raises(
        ActionFeedbackResultStorageError, match="differs from its receipt"
    ):
        read_action_feedback_result(
            storage=storage, process_id=_PROCESS_ID, expected_sha256=sha256
        )
    with pytest.raises(
        ActionFeedbackResultStorageError, match="differs from its receipt"
    ):
        store_verified_action_feedback_result(
            storage=storage, process_id=_PROCESS_ID, repair=repair, files=_FILES
        )


def test_result_directory_cannot_be_redirected_outside_the_action(
    storage: ActionStoragePaths,
) -> None:
    outside = storage.storage_base / "outside"
    outside.mkdir()
    (storage.action_root / "feedback-results").symlink_to(
        outside, target_is_directory=True
    )

    with pytest.raises(ActionFeedbackResultStorageError, match="Cannot store"):
        store_verified_action_feedback_result(
            storage=storage,
            process_id=_PROCESS_ID,
            repair=_repair(None, _FILES),
            files=_FILES,
        )
    assert not list(outside.iterdir())


def test_result_receipt_does_not_follow_a_package_symlink(
    storage: ActionStoragePaths,
) -> None:
    sha256 = store_verified_action_feedback_result(
        storage=storage,
        process_id=_PROCESS_ID,
        repair=_repair(None, _FILES),
        files=_FILES,
    )
    (package,) = (storage.action_root / "feedback-results").iterdir()
    outside_file = storage.storage_base / "outside.zip"
    package.rename(outside_file)
    package.symlink_to(outside_file)

    with pytest.raises(ActionFeedbackResultStorageError, match="Cannot read"):
        read_action_feedback_result(
            storage=storage, process_id=_PROCESS_ID, expected_sha256=sha256
        )
    discard_action_feedback_result(
        storage=storage, process_id=_PROCESS_ID, expected_sha256=sha256
    )
    assert outside_file.is_file()
    assert not package.is_symlink()
