"""Freeze the documents linked by one published Action result."""

from __future__ import annotations

import errno
import hashlib
import os
import shutil
import uuid
from contextlib import ExitStack
from dataclasses import replace
from pathlib import PurePosixPath
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from pantaray_agents.local_runtime.action_conversation.history_row_summary import (
    linked_document_paths,
)
from pantaray_agents.local_runtime.descriptor_access import (
    DescriptorPathError,
    DescriptorPathMissingError,
    open_directory_at_descriptor,
    open_directory_descriptor,
    open_regular_file_at_descriptor,
)
from pantaray_agents.local_runtime.descriptor_write import write_bytes_at_descriptor
from pantaray_agents.local_runtime.tooling.action_session_temp_paths import (
    MANAGED_DIRECTORY_MODE,
    ActionStoragePaths,
    open_durable_action_storage_child,
    validate_action_storage_component,
)
from pantaray_agents.local_runtime.tooling.documents import MAX_DOCUMENT_BYTES
from pantaray_agents.schema.agent.action_message import ACTION_MESSAGE_MAX_FILES
from pantaray_agents.schema.read_access import READ_ACCESS_SCOPE_WORKSPACE
from pantaray_agents.tools.contract import BrokerPolicyError
from pantaray_agents.tools.files.read import read_leading_bytes
from pantaray_agents.tools.files.read_paths import READ_PATH_NOT_FOUND
from pantaray_agents.tools.files.read_scope import ReadScope
from pantaray_agents.tools.files.read_target import resolve_read_target
from pantaray_agents.tools.files.workspace_descriptor_access import (
    WorkspacePathMissingError,
    open_workspace_file_descriptor,
)

COMMENTARY_EVIDENCE_SUFFIXES: Final = frozenset({".pdf", ".html", ".htm"})

_SNAPSHOT_DIRECTORY = "feedback-artifacts"
_MANIFEST_NAME = "manifest.json"
_OUTPUT_ROOT_TYPES = frozenset({"scratch", "folder", "approved_folder"})
_MANIFEST_CONFIG = ConfigDict(frozen=True, strict=True, extra="forbid")
type _SHA256 = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
type ArtifactUnavailableReason = Literal[
    "missing",
    "denied",
    "unreadable",
    "changed",
    "too_large",
    "budget_exceeded",
]


class ActionFeedbackArtifactError(RuntimeError):
    """The local snapshot could not be stored or verified."""


class CapturedFeedbackArtifact(BaseModel):
    model_config = _MANIFEST_CONFIG

    status: Literal["captured"] = "captured"
    link_path: str
    relative_path: str
    sha256: _SHA256
    byte_size: int = Field(ge=0, le=MAX_DOCUMENT_BYTES)

    @field_validator("relative_path")
    @classmethod
    def _require_root_relative_path(cls, value: str) -> str:
        path = PurePosixPath(value)
        if (
            path.is_absolute()
            or not path.parts
            or ".." in path.parts
            or path.as_posix() != value
            or "\0" in value
        ):
            raise ValueError("artifact name must be relative to its read root")
        return value


class UnavailableFeedbackArtifact(BaseModel):
    model_config = _MANIFEST_CONFIG

    status: Literal["unavailable"] = "unavailable"
    link_path: str
    reason: ArtifactUnavailableReason


type FeedbackArtifact = Annotated[
    CapturedFeedbackArtifact | UnavailableFeedbackArtifact,
    Field(discriminator="status"),
]


class ActionFeedbackArtifactSnapshot(BaseModel):
    model_config = _MANIFEST_CONFIG

    terminal_event_id: str
    answer_sha256: _SHA256
    artifacts: tuple[FeedbackArtifact, ...] = Field(min_length=1)


def commentary_artifact_snapshot_key(step_id: str) -> str:
    """Keep assistant step IDs separate from the terminal event UUIDs on disk."""
    return f"commentary-{step_id}"


def action_feedback_document_links(
    content: str, *, allowed_suffixes: frozenset[str] | None
) -> tuple[str, ...]:
    links = linked_document_paths((content,))
    if allowed_suffixes is None:
        return links
    return tuple(
        link for link in links if PurePosixPath(link).suffix.lower() in allowed_suffixes
    )


def action_output_read_scope(scope: ReadScope) -> ReadScope:
    # Persistent copies use the explicitly permitted Action roots even when
    # the temporary read tool permits access elsewhere on this machine.
    roots = tuple(
        root for root in scope.manifest_roots if root.source_type in _OUTPUT_ROOT_TYPES
    )
    return replace(
        scope,
        read_access_scope=READ_ACCESS_SCOPE_WORKSPACE,
        manifest_roots=roots,
        private_storage=replace(
            scope.private_storage,
            readable_roots=tuple(
                root.canonical_real_path
                for root in roots
                if root.can_read
                and root.canonical_real_path in scope.private_storage.readable_roots
            ),
        ),
    )


def capture_action_feedback_artifacts(
    *,
    storage: ActionStoragePaths,
    terminal_event_id: str,
    final_output: str,
    scope: ReadScope,
    allowed_suffixes: frozenset[str] | None = None,
) -> ActionFeedbackArtifactSnapshot | None:
    """Freeze linked documents without changing the originals.

    Call before publishing the result and outside a SQLite write transaction.
    A retry with the same snapshot key reuses its frozen bytes.
    """
    existing = load_action_feedback_artifacts(
        storage=storage, terminal_event_id=terminal_event_id
    )
    answer_sha256 = hashlib.sha256(final_output.encode("utf-8")).hexdigest()
    if existing is not None:
        return _require_same_answer(existing, answer_sha256)
    links = action_feedback_document_links(
        final_output, allowed_suffixes=allowed_suffixes
    )
    if not links:
        return None
    try:
        with ExitStack() as stack:
            root_fd = _open_storage_directory(stack, storage)
            parent_fd = open_durable_action_storage_child(
                parent_fd=root_fd, name=_SNAPSHOT_DIRECTORY
            )
            stack.callback(os.close, parent_fd)
            return _publish_snapshot(
                parent_fd=parent_fd,
                terminal_event_id=terminal_event_id,
                answer_sha256=answer_sha256,
                links=links,
                scope=action_output_read_scope(scope),
            )
    except (DescriptorPathError, OSError) as exc:
        raise ActionFeedbackArtifactError(
            "Cannot store Action artifact snapshot"
        ) from exc


def load_action_feedback_artifacts(
    *, storage: ActionStoragePaths, terminal_event_id: str
) -> ActionFeedbackArtifactSnapshot | None:
    """Load an inventory after its terminal or commentary publication was validated.

    For commentary, the historical terminal_event_id field stores the namespaced
    key returned by commentary_artifact_snapshot_key.
    """
    try:
        with ExitStack() as stack:
            descriptor = _open_snapshot_directory(stack, storage, terminal_event_id)
            return _read_manifest(descriptor, terminal_event_id)
    except DescriptorPathMissingError:
        return None
    except (DescriptorPathError, OSError) as exc:
        raise ActionFeedbackArtifactError(
            "Cannot open Action artifact snapshot"
        ) from exc


def read_action_feedback_artifact(
    *,
    storage: ActionStoragePaths,
    terminal_event_id: str,
    artifact_index: int,
    expected_snapshot: ActionFeedbackArtifactSnapshot | None = None,
) -> bytes:
    """Read a frozen attachment by its inventory index, checking its bytes."""
    try:
        with ExitStack() as stack:
            snapshot_fd = _open_snapshot_directory(stack, storage, terminal_event_id)
            snapshot = _read_manifest(snapshot_fd, terminal_event_id)
            if expected_snapshot is not None and snapshot != expected_snapshot:
                raise ActionFeedbackArtifactError("Action artifact snapshot changed")
            if not 0 <= artifact_index < len(snapshot.artifacts):
                raise ActionFeedbackArtifactError("Unknown Action snapshot artifact")
            artifact = snapshot.artifacts[artifact_index]
            if not isinstance(artifact, CapturedFeedbackArtifact):
                raise ActionFeedbackArtifactError(
                    "Action snapshot artifact is unavailable"
                )
            descriptor = open_regular_file_at_descriptor(
                parent_descriptor=snapshot_fd, relative_path=_blob_name(artifact_index)
            )
            with os.fdopen(descriptor, "rb") as handle:
                data = handle.read(artifact.byte_size + 1)
            if (
                len(data) != artifact.byte_size
                or hashlib.sha256(data).hexdigest() != artifact.sha256
            ):
                raise ActionFeedbackArtifactError(
                    "Action snapshot artifact differs from its manifest"
                )
            return data
    except (DescriptorPathError, OSError) as exc:
        raise ActionFeedbackArtifactError(
            "Cannot read Action snapshot artifact"
        ) from exc


def read_captured_action_file(
    *,
    storage: ActionStoragePaths,
    snapshot: ActionFeedbackArtifactSnapshot,
    link_path: str,
) -> bytes | None:
    """Read an exact captured link from a previously validated publication."""
    for index, item in enumerate(snapshot.artifacts):
        if item.link_path == link_path and isinstance(item, CapturedFeedbackArtifact):
            return read_action_feedback_artifact(
                storage=storage,
                terminal_event_id=snapshot.terminal_event_id,
                artifact_index=index,
                expected_snapshot=snapshot,
            )
    return None


def _open_storage_directory(stack: ExitStack, storage: ActionStoragePaths) -> int:
    descriptor = open_directory_descriptor(
        root_path=storage.storage_base,
        relative_path=storage.action_root.relative_to(storage.storage_base).as_posix(),
    )
    stack.callback(os.close, descriptor)
    return descriptor


def _open_snapshot_directory(
    stack: ExitStack, storage: ActionStoragePaths, terminal_event_id: str
) -> int:
    name = _event_directory(terminal_event_id)
    root_fd = _open_storage_directory(stack, storage)
    descriptor = open_directory_at_descriptor(
        parent_descriptor=root_fd, relative_path=f"{_SNAPSHOT_DIRECTORY}/{name}"
    )
    stack.callback(os.close, descriptor)
    return descriptor


def _event_directory(terminal_event_id: str) -> str:
    validate_action_storage_component(
        field_name="terminal_event_id", value=terminal_event_id
    )
    return f"event-{terminal_event_id}"


def _require_same_answer(
    snapshot: ActionFeedbackArtifactSnapshot, answer_sha256: str
) -> ActionFeedbackArtifactSnapshot:
    if snapshot.answer_sha256 != answer_sha256:
        raise ActionFeedbackArtifactError(
            "Action snapshot belongs to a different answer"
        )
    return snapshot


def _publish_snapshot(
    *,
    parent_fd: int,
    terminal_event_id: str,
    answer_sha256: str,
    links: tuple[str, ...],
    scope: ReadScope,
) -> ActionFeedbackArtifactSnapshot:
    name = _event_directory(terminal_event_id)
    staging = f".staging-{uuid.uuid4().hex}"
    os.mkdir(staging, mode=MANAGED_DIRECTORY_MODE, dir_fd=parent_fd)
    published = False
    try:
        with ExitStack() as stack:
            staging_fd = open_directory_at_descriptor(
                parent_descriptor=parent_fd, relative_path=staging
            )
            stack.callback(os.close, staging_fd)
            snapshot = ActionFeedbackArtifactSnapshot(
                terminal_event_id=terminal_event_id,
                answer_sha256=answer_sha256,
                artifacts=_capture_documents(staging_fd, links, scope),
            )
            write_bytes_at_descriptor(
                parent_descriptor=staging_fd,
                destination_name=_MANIFEST_NAME,
                data=snapshot.model_dump_json().encode("utf-8"),
                replacement_mode=0o600,
                exclusive=True,
            )
            try:
                # A published directory always contains a manifest. A concurrent
                # writer cannot replace that nonempty directory with its candidate.
                os.rename(staging, name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
            except OSError as exc:
                if exc.errno not in {errno.EEXIST, errno.ENOTEMPTY}:
                    raise
                snapshot_fd = open_directory_at_descriptor(
                    parent_descriptor=parent_fd, relative_path=name
                )
                stack.callback(os.close, snapshot_fd)
                return _require_same_answer(
                    _read_manifest(snapshot_fd, terminal_event_id), answer_sha256
                )
            published = True
            os.fsync(parent_fd)
            return snapshot
    finally:
        if not published:
            shutil.rmtree(staging, dir_fd=parent_fd)


def _capture_documents(
    snapshot_fd: int, links: tuple[str, ...], scope: ReadScope
) -> tuple[FeedbackArtifact, ...]:
    artifacts: list[FeedbackArtifact] = []
    # Design limit: one publication copies at most a document read's byte budget
    # and an Action message's file count. Revisit when a normal delivered
    # result exceeds MAX_DOCUMENT_BYTES or ACTION_MESSAGE_MAX_FILES.
    remaining = MAX_DOCUMENT_BYTES
    for index, link in enumerate(links):
        if not remaining or index >= ACTION_MESSAGE_MAX_FILES:
            artifacts.append(_unavailable(link, "budget_exceeded"))
            continue
        artifact = _capture_document(
            snapshot_fd=snapshot_fd,
            index=index,
            link=link,
            scope=scope,
            limit=remaining,
        )
        artifacts.append(artifact)
        if isinstance(artifact, CapturedFeedbackArtifact):
            remaining -= artifact.byte_size
    return tuple(artifacts)


def _capture_document(
    *, snapshot_fd: int, index: int, link: str, scope: ReadScope, limit: int
) -> FeedbackArtifact:
    # The ordinary read tool trims arguments. An encoded trailing space in a
    # file link identifies a different path, so refuse it instead of trimming.
    if link != link.strip() or "\0" in link:
        return _unavailable(link, "denied")
    try:
        target = resolve_read_target(scope=scope, raw_path=link)
        descriptor = open_workspace_file_descriptor(
            root_path=target.canonical_root_path,
            relative_path=target.root_relative_path,
        )
        try:
            before = os.fstat(descriptor)
            if before.st_size > limit:
                return _over_budget(link, before.st_size)
            payload = read_leading_bytes(descriptor, target=target, limit=limit + 1)
            after = os.fstat(descriptor)
        finally:
            os.close(descriptor)
    except (FileNotFoundError, WorkspacePathMissingError):
        return _unavailable(link, "missing")
    except BrokerPolicyError as exc:
        return _unavailable(
            link, "missing" if exc.code == READ_PATH_NOT_FOUND else "denied"
        )
    except OSError:
        return _unavailable(link, "unreadable")
    if len(payload) > limit:
        return _over_budget(link, len(payload))
    if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
        after.st_size,
        after.st_mtime_ns,
        after.st_ctime_ns,
    ) or after.st_size != len(payload):
        return _unavailable(link, "changed")
    write_bytes_at_descriptor(
        parent_descriptor=snapshot_fd,
        destination_name=_blob_name(index),
        data=payload,
        replacement_mode=0o600,
        exclusive=True,
    )
    return CapturedFeedbackArtifact(
        link_path=link,
        relative_path=target.root_relative_path,
        sha256=hashlib.sha256(payload).hexdigest(),
        byte_size=len(payload),
    )


def _over_budget(link: str, size: int) -> UnavailableFeedbackArtifact:
    return _unavailable(
        link, "too_large" if size > MAX_DOCUMENT_BYTES else "budget_exceeded"
    )


def _unavailable(
    link: str, reason: ArtifactUnavailableReason
) -> UnavailableFeedbackArtifact:
    return UnavailableFeedbackArtifact(link_path=link, reason=reason)


def _read_manifest(
    descriptor: int, terminal_event_id: str
) -> ActionFeedbackArtifactSnapshot:
    try:
        manifest_fd = open_regular_file_at_descriptor(
            parent_descriptor=descriptor, relative_path=_MANIFEST_NAME
        )
        with os.fdopen(manifest_fd, "rb") as handle:
            data = handle.read(MAX_DOCUMENT_BYTES + 1)
        if len(data) > MAX_DOCUMENT_BYTES:
            raise ActionFeedbackArtifactError(
                "Action snapshot manifest exceeds its byte limit"
            )
        snapshot = ActionFeedbackArtifactSnapshot.model_validate_json(data)
    except (DescriptorPathError, ValidationError):
        raise ActionFeedbackArtifactError("Invalid Action snapshot manifest") from None
    if snapshot.terminal_event_id != terminal_event_id:
        raise ActionFeedbackArtifactError(
            "Action snapshot belongs to a different publication"
        )
    return snapshot


def _blob_name(artifact_index: int) -> str:
    return f"artifact-{artifact_index}.bin"
