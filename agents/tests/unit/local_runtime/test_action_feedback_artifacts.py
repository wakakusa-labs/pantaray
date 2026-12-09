from __future__ import annotations

import errno
import hashlib
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event, current_thread

import pytest

from pantaray_agents.local_runtime.runtime import action_feedback_artifacts as snapshots
from pantaray_agents.local_runtime.runtime.action_feedback_artifacts import (
    ActionFeedbackArtifactError,
    CapturedFeedbackArtifact,
    UnavailableFeedbackArtifact,
    capture_action_feedback_artifacts,
    load_action_feedback_artifacts,
    read_action_feedback_artifact,
)
from pantaray_agents.local_runtime.tooling.action_session_temp_paths import (
    ActionStoragePaths,
    resolve_action_storage_paths,
)
from pantaray_agents.local_runtime.tooling.documents import MAX_DOCUMENT_BYTES
from pantaray_agents.local_runtime.tooling.workspace_manifest_roots import ManifestRoot
from pantaray_agents.schema.read_access import (
    READ_ACCESS_SCOPE_FULL_ACCESS,
    READ_ACCESS_SCOPE_WORKSPACE,
)
from pantaray_agents.tools.files.private_storage import PrivateAppStorage
from pantaray_agents.tools.files.read_scope import ReadScope
from pantaray_agents.tools.files.read_target import ReadTarget

_EVENT = "terminal-one"


def _root(path: Path, source_type: str) -> ManifestRoot:
    return ManifestRoot(
        root_id=source_type,
        manifest_id="manifest",
        source_type=source_type,
        display_name=source_type,
        canonical_real_path=path,
        real_path=path,
        can_read=True,
        can_apply_patch=True,
        can_process_read=True,
        can_process_write=True,
    )


@pytest.fixture
def workspace(tmp_path: Path) -> tuple[ActionStoragePaths, ReadScope, Path]:
    base = tmp_path.resolve()
    storage = resolve_action_storage_paths(
        db_path=base / "app" / "runtime.sqlite", user_id="owner", action_id="action-one"
    )
    storage.workspace.mkdir(parents=True)
    project = base / "project"
    project.mkdir()
    scope = ReadScope(
        manifest_roots=(
            _root(storage.workspace, "scratch"),
            _root(project, "approved_folder"),
        ),
        cwd_path=storage.workspace,
        read_access_scope=READ_ACCESS_SCOPE_WORKSPACE,
        scratch_root_path=storage.workspace,
        private_storage=PrivateAppStorage(
            storage_roots=(storage.storage_base,),
            readable_roots=(storage.workspace,),
        ),
    )
    return storage, scope, project


def _link(path: Path) -> str:
    return path.as_uri().replace("file:", "pantaray-file:", 1)


def test_freezes_authorized_output_across_edits_and_terminal_replay(
    workspace: tuple[ActionStoragePaths, ReadScope, Path],
) -> None:
    storage, scope, project = workspace
    subdir = project / "review"
    subdir.mkdir()
    original = subdir / "成果物 (初版).pdf"
    original.write_bytes(b"%PDF original bytes")
    companion = storage.workspace / "notes.html"
    companion.write_bytes(b"<html>Original</html>")
    answer = f"[PDF]({_link(original)})\n{_link(companion)}。\n{_link(original)}"
    snapshot = capture_action_feedback_artifacts(
        storage=storage, terminal_event_id=_EVENT, final_output=answer, scope=scope
    )
    assert snapshot is not None
    assert snapshot.artifacts == (
        CapturedFeedbackArtifact(
            link_path=str(original),
            relative_path="review/成果物 (初版).pdf",
            sha256=hashlib.sha256(b"%PDF original bytes").hexdigest(),
            byte_size=len(b"%PDF original bytes"),
        ),
        CapturedFeedbackArtifact(
            link_path=str(companion),
            relative_path="notes.html",
            sha256=hashlib.sha256(b"<html>Original</html>").hexdigest(),
            byte_size=len(b"<html>Original</html>"),
        ),
    )
    assert original.read_bytes() == b"%PDF original bytes"
    assert companion.read_bytes() == b"<html>Original</html>"
    original.write_bytes(b"%PDF updated bytes")
    replay = capture_action_feedback_artifacts(
        storage=storage, terminal_event_id=_EVENT, final_output=answer, scope=scope
    )
    assert replay == snapshot
    assert (
        capture_action_feedback_artifacts(
            storage=storage,
            terminal_event_id="terminal-two",
            final_output=answer,
            scope=scope,
        )
        is not None
    )
    assert (
        read_action_feedback_artifact(
            storage=storage, terminal_event_id=_EVENT, artifact_index=0
        )
        == b"%PDF original bytes"
    )
    assert (
        read_action_feedback_artifact(
            storage=storage, terminal_event_id="terminal-two", artifact_index=0
        )
        == b"%PDF updated bytes"
    )
    assert (
        read_action_feedback_artifact(
            storage=storage, terminal_event_id=_EVENT, artifact_index=1
        )
        == b"<html>Original</html>"
    )
    with pytest.raises(ActionFeedbackArtifactError, match="different answer"):
        capture_action_feedback_artifacts(
            storage=storage, terminal_event_id=_EVENT, final_output="Other", scope=scope
        )


def test_concurrent_publications_preserve_the_first_committed_snapshot(
    workspace: tuple[ActionStoragePaths, ReadScope, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage, scope, project = workspace
    original = project / "deck.pdf"
    original.write_bytes(b"worker staged this first")
    answer = _link(original)
    first_staged = Event()
    may_publish = Event()
    main_thread = current_thread()
    rename = os.rename

    def let_main_publish_first(
        src: str,
        dst: str,
        *,
        src_dir_fd: int | None = None,
        dst_dir_fd: int | None = None,
    ) -> None:
        if current_thread() is not main_thread and dst == f"event-{_EVENT}":
            first_staged.set()
            assert may_publish.wait(5)
        rename(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

    monkeypatch.setattr(snapshots.os, "rename", let_main_publish_first)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(
            capture_action_feedback_artifacts,
            storage=storage,
            terminal_event_id=_EVENT,
            final_output=answer,
            scope=scope,
        )
        try:
            assert first_staged.wait(5)
            original.write_bytes(b"main committed these bytes")
            committed = capture_action_feedback_artifacts(
                storage=storage,
                terminal_event_id=_EVENT,
                final_output=answer,
                scope=scope,
            )
        finally:
            may_publish.set()
        assert pending.result() == committed
    assert (
        read_action_feedback_artifact(
            storage=storage, terminal_event_id=_EVENT, artifact_index=0
        )
        == b"main committed these bytes"
    )
    assert list((storage.action_root / "feedback-artifacts").glob(".staging-*")) == []


def test_reports_missing_hidden_and_escaping_targets_without_copying_them(
    workspace: tuple[ActionStoragePaths, ReadScope, Path],
) -> None:
    storage, scope, project = workspace
    arbitrary = project.parent / "private.txt"
    arbitrary.write_bytes(b"outside all authorized folders")
    escaped = project / "shortcut.pdf"
    escaped.symlink_to(arbitrary)
    secret = project / ".env.local"
    secret.write_bytes(b"withheld")
    hidden = storage.action_root / "metadata.pdf"
    hidden.write_bytes(b"hidden app storage")
    memory_dir = storage.storage_base / "memory"
    memory_dir.mkdir()
    memory = memory_dir / "memory.pdf"
    memory.write_bytes(b"readable by the ordinary tool, but not a deliverable")
    missing = project / "missing.pdf"
    scope = replace(
        scope,
        read_access_scope=READ_ACCESS_SCOPE_FULL_ACCESS,
        manifest_roots=(
            *scope.manifest_roots,
            _root(storage.storage_base, "folder"),
            _root(memory_dir, "agent_experience"),
        ),
        private_storage=replace(
            scope.private_storage,
            readable_roots=(*scope.private_storage.readable_roots, memory_dir),
        ),
    )
    paths = (missing, escaped, arbitrary, secret, hidden, memory)
    snapshot = capture_action_feedback_artifacts(
        storage=storage,
        terminal_event_id=_EVENT,
        final_output="\n".join(map(_link, paths)),
        scope=scope,
    )
    assert snapshot is not None
    assert snapshot.artifacts == tuple(
        UnavailableFeedbackArtifact(link_path=str(path), reason=reason)
        for path, reason in zip(
            paths,
            ("missing", "denied", "denied", "denied", "denied", "denied"),
            strict=True,
        )
    )
    with pytest.raises(ActionFeedbackArtifactError, match="unavailable"):
        read_action_feedback_artifact(
            storage=storage, terminal_event_id=_EVENT, artifact_index=1
        )
    assert set((storage.action_root / "feedback-artifacts").rglob("*.bin")) == set()


def test_never_follows_a_link_swapped_in_after_the_scope_check(
    workspace: tuple[ActionStoragePaths, ReadScope, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage, scope, project = workspace
    outside = project.parent / "unrelated.pdf"
    outside.write_bytes(b"do not read")
    original = project / "output.pdf"
    original.write_bytes(b"authorized first")
    resolve = snapshots.resolve_read_target

    def resolve_then_swap(*, scope: ReadScope, raw_path: str) -> ReadTarget:
        target = resolve(scope=scope, raw_path=raw_path)
        original.unlink()
        original.symlink_to(outside)
        return target

    monkeypatch.setattr(snapshots, "resolve_read_target", resolve_then_swap)
    snapshot = capture_action_feedback_artifacts(
        storage=storage,
        terminal_event_id=_EVENT,
        final_output=_link(original),
        scope=scope,
    )
    assert snapshot is not None
    assert snapshot.artifacts == (
        UnavailableFeedbackArtifact(link_path=str(original), reason="denied"),
    )


def test_reader_refuses_replaced_bytes_and_invalid_manifest(
    workspace: tuple[ActionStoragePaths, ReadScope, Path],
) -> None:
    storage, scope, project = workspace
    original = project / "deck.pptx"
    original.write_bytes(b"frozen")
    assert (
        capture_action_feedback_artifacts(
            storage=storage,
            terminal_event_id=_EVENT,
            final_output=_link(original),
            scope=scope,
        )
        is not None
    )
    sidecar = storage.action_root / "feedback-artifacts" / f"event-{_EVENT}"
    (sidecar / "artifact-0.bin").write_bytes(b"forged")
    with pytest.raises(ActionFeedbackArtifactError, match="differs from its manifest"):
        read_action_feedback_artifact(
            storage=storage, terminal_event_id=_EVENT, artifact_index=0
        )
    (sidecar / "manifest.json").unlink()
    with pytest.raises(
        ActionFeedbackArtifactError, match="Invalid Action snapshot manifest"
    ):
        load_action_feedback_artifacts(storage=storage, terminal_event_id=_EVENT)


def test_reports_document_and_total_copy_limits(
    workspace: tuple[ActionStoragePaths, ReadScope, Path],
) -> None:
    storage, scope, project = workspace
    huge = project / "huge.pdf"
    almost_full = project / "large.pdf"
    second = project / "notes.html"
    for path, size in (
        (huge, MAX_DOCUMENT_BYTES + 1),
        (almost_full, MAX_DOCUMENT_BYTES - 2),
        (second, 3),
    ):
        with path.open("wb") as handle:
            handle.truncate(size)
    snapshot = capture_action_feedback_artifacts(
        storage=storage,
        terminal_event_id=_EVENT,
        final_output="\n".join(_link(path) for path in (huge, almost_full, second)),
        scope=scope,
    )
    assert snapshot is not None
    assert snapshot.artifacts[0] == UnavailableFeedbackArtifact(
        link_path=str(huge), reason="too_large"
    )
    captured = snapshot.artifacts[1]
    assert isinstance(captured, CapturedFeedbackArtifact)
    assert captured.byte_size == MAX_DOCUMENT_BYTES - 2
    assert snapshot.artifacts[2] == UnavailableFeedbackArtifact(
        link_path=str(second), reason="budget_exceeded"
    )


def test_failed_publication_cleans_its_stage_and_can_be_retried(
    workspace: tuple[ActionStoragePaths, ReadScope, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage, scope, project = workspace
    original = project / "deck.pptx"
    original.write_bytes(b"content")
    write = snapshots.write_bytes_at_descriptor

    def fail_manifest(
        *,
        parent_descriptor: int,
        destination_name: str,
        data: bytes,
        replacement_mode: int | None,
        exclusive: bool,
    ) -> None:
        if destination_name == "manifest.json":
            raise OSError(errno.ENOSPC, "full")
        write(
            parent_descriptor=parent_descriptor,
            destination_name=destination_name,
            data=data,
            replacement_mode=replacement_mode,
            exclusive=exclusive,
        )

    with monkeypatch.context() as patch:
        patch.setattr(snapshots, "write_bytes_at_descriptor", fail_manifest)
        with pytest.raises(ActionFeedbackArtifactError, match="Cannot store"):
            capture_action_feedback_artifacts(
                storage=storage,
                terminal_event_id=_EVENT,
                final_output=_link(original),
                scope=scope,
            )
    assert list((storage.action_root / "feedback-artifacts").iterdir()) == []
    assert (
        load_action_feedback_artifacts(storage=storage, terminal_event_id=_EVENT)
        is None
    )
    assert (
        capture_action_feedback_artifacts(
            storage=storage,
            terminal_event_id=_EVENT,
            final_output=_link(original),
            scope=scope,
        )
        is not None
    )
    assert (
        read_action_feedback_artifact(
            storage=storage, terminal_event_id=_EVENT, artifact_index=0
        )
        == original.read_bytes()
    )
