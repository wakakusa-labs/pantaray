"""Keep verified Action results private until an owner-authorized read."""

from __future__ import annotations

import hashlib
import json
import os
import re
from contextlib import ExitStack, suppress
from dataclasses import dataclass
from io import BytesIO
from typing import TYPE_CHECKING, Annotated
from zipfile import ZIP_STORED, BadZipFile, ZipFile, ZipInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from pantaray_agents.agents.action_feedback.repair import (
    CANDIDATE_ANSWER_ID,
    CANDIDATE_NOTES_ID,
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
    ActionSessionTempPathError,
    ActionStoragePaths,
    open_durable_action_storage_child,
    validate_action_storage_component,
)
from pantaray_agents.local_runtime.tooling.documents import MAX_DOCUMENT_BYTES
from pantaray_agents.schema.agent.action_message import (
    ACTION_MESSAGE_CONTENT_MAX_CODEPOINTS,
)
from pantaray_agents.schema.agent.suggestion import (
    SUGGESTION_ARTIFACT_PATH_MAX_LENGTH,
    SUGGESTION_ARTIFACTS_MAX_COUNT,
    SuggestionArtifacts,
)

if TYPE_CHECKING:
    from pantaray_agents.agents.action_feedback.repair import VerifiedRepair


_RESULT_DIRECTORY = "feedback-results"
_MANIFEST_NAME = "manifest.json"
_ANSWER_NAME = "answer.txt"
_NOTES_NAME = "notes.txt"
_SHA256_PATTERN = r"[0-9a-f]{64}"
# JSON can escape an individual byte to six ASCII bytes. The remaining 4 KiB
# covers the manifest fields and the ZIP records for the fixed entry names.
_MAX_PACKAGE_OVERHEAD = (
    6 * SUGGESTION_ARTIFACTS_MAX_COUNT * SUGGESTION_ARTIFACT_PATH_MAX_LENGTH + 4096
)
_MAX_PACKAGE_BYTES = MAX_DOCUMENT_BYTES + _MAX_PACKAGE_OVERHEAD


class ActionFeedbackResultStorageError(RuntimeError):
    """A result cannot be stored, verified, or discarded."""


@dataclass(frozen=True, slots=True)
class ActionFeedbackResultFile:
    key: str
    content: bytes


@dataclass(frozen=True, slots=True)
class ActionFeedbackResult:
    text: str | None
    files: tuple[ActionFeedbackResultFile, ...]
    notes: str | None = None


class _ResultManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    binding: Annotated[str, Field(pattern=f"^{_SHA256_PATTERN}$")]
    has_text: bool
    keys: SuggestionArtifacts
    has_notes: bool = False


def store_verified_action_feedback_result(
    *,
    storage: ActionStoragePaths,
    process_id: str,
    repair: VerifiedRepair,
    files: tuple[ActionFeedbackResultFile, ...],
) -> str:
    """Store one verified package before committing its digest to an authorized receipt."""

    candidate = repair.candidate
    binding = _result_binding(storage, process_id)
    if not repair.review.passed:
        raise ActionFeedbackResultStorageError(
            "Action feedback result did not pass review"
        )
    reviewed_ids = {
        citation.evidence_id
        for finding in repair.review.findings
        for citation in finding.citations
    }
    expected_text_ids = {
        evidence_id
        for evidence_id, text in (
            (CANDIDATE_ANSWER_ID, candidate.text),
            (CANDIDATE_NOTES_ID, candidate.notes),
        )
        if text is not None
    }
    if not expected_text_ids.issubset(reviewed_ids) or any(
        not any(
            unit.role == "candidate" and unit.evidence_id in reviewed_ids
            for unit in artifact.evidence
        )
        for artifact in candidate.artifacts
    ):
        raise ActionFeedbackResultStorageError(
            "Action feedback result was not fully reviewed"
        )
    try:
        manifest = _ResultManifest(
            binding=binding,
            has_text=candidate.text is not None,
            keys=[artifact.key for artifact in candidate.artifacts],
            has_notes=candidate.notes is not None,
        )
        answer = _encode_text(candidate.text)
        notes = _encode_text(candidate.notes)
    except (ValidationError, UnicodeEncodeError):
        raise ActionFeedbackResultStorageError(
            "Invalid Action feedback result metadata"
        ) from None
    if [file.key for file in files] != manifest.keys:
        raise ActionFeedbackResultStorageError(
            "Action feedback result files differ from the review"
        )
    if answer is None and notes is not None:
        raise ActionFeedbackResultStorageError(
            "Requester notes require a revised answer"
        )
    if answer is None and not files:
        raise ActionFeedbackResultStorageError("Action feedback result is empty")
    _require_content_budget(files, answer, notes)
    if any(
        _digest(file.content) != artifact.sha256
        for file, artifact in zip(files, candidate.artifacts, strict=True)
    ):
        raise ActionFeedbackResultStorageError(
            "Action feedback file bytes differ from the review"
        )

    data = _pack_result(manifest=manifest, answer=answer, notes=notes, files=files)
    sha256 = _digest(data)
    name = _package_name(binding, sha256)
    try:
        with ExitStack() as stack:
            parent_fd = _open_result_directory(stack, storage, create=True)
            try:
                write_bytes_at_descriptor(
                    parent_descriptor=parent_fd,
                    destination_name=name,
                    data=data,
                    replacement_mode=0o600,
                    exclusive=True,
                )
            except FileExistsError:
                _read_package(parent_fd=parent_fd, name=name, expected_sha256=sha256)
                os.fsync(parent_fd)
    except (DescriptorPathError, OSError) as exc:
        raise ActionFeedbackResultStorageError(
            "Cannot store Action feedback result"
        ) from exc
    return sha256


def read_action_feedback_result(
    *,
    storage: ActionStoragePaths,
    process_id: str,
    expected_sha256: str,
) -> ActionFeedbackResult | None:
    """Read with a digest from the caller's owner-authorized receipt."""

    binding = _result_binding(storage, process_id)
    name = _package_name(binding, expected_sha256)
    try:
        with ExitStack() as stack:
            parent_fd = _open_result_directory(stack, storage, create=False)
            data = _read_package(
                parent_fd=parent_fd, name=name, expected_sha256=expected_sha256
            )
    except DescriptorPathMissingError:
        return None
    except (DescriptorPathError, OSError) as exc:
        raise ActionFeedbackResultStorageError(
            "Cannot read Action feedback result"
        ) from exc

    try:
        with ZipFile(BytesIO(data)) as package:
            manifest_entry = package.getinfo(_MANIFEST_NAME)
            if (
                not _is_stored_entry(manifest_entry)
                or manifest_entry.file_size > _MAX_PACKAGE_OVERHEAD
            ):
                raise ActionFeedbackResultStorageError(
                    "Invalid Action feedback result manifest"
                )
            manifest = _ResultManifest.model_validate_json(package.read(manifest_entry))
            if manifest.binding != binding:
                raise ActionFeedbackResultStorageError(
                    "Action feedback result belongs to a different process"
                )
            entries = package.infolist()
            artifact_names = _artifact_names(manifest)
            text_names = [_ANSWER_NAME] if manifest.has_text else []
            if manifest.has_notes:
                text_names.append(_NOTES_NAME)
            if (
                (manifest.has_notes and not manifest.has_text)
                or [entry.filename for entry in entries]
                != [_MANIFEST_NAME, *text_names, *artifact_names]
                or not all(_is_stored_entry(entry) for entry in entries)
                or sum(entry.file_size for entry in entries[1:]) > MAX_DOCUMENT_BYTES
            ):
                raise ActionFeedbackResultStorageError(
                    "Invalid Action feedback result entries"
                )
            answer = (
                package.read(_ANSWER_NAME).decode("utf-8")
                if manifest.has_text
                else None
            )
            notes = (
                package.read(_NOTES_NAME).decode("utf-8")
                if manifest.has_notes
                else None
            )
            _encode_text(answer)
            _encode_text(notes)
            files = tuple(
                ActionFeedbackResultFile(key=key, content=package.read(name))
                for key, name in zip(manifest.keys, artifact_names, strict=True)
            )
    except (BadZipFile, KeyError, UnicodeError, ValidationError) as exc:
        raise ActionFeedbackResultStorageError(
            "Invalid Action feedback result package"
        ) from exc
    if answer is None and not files:
        raise ActionFeedbackResultStorageError("Action feedback result is empty")
    return ActionFeedbackResult(text=answer, files=files, notes=notes)


def discard_action_feedback_result(
    *,
    storage: ActionStoragePaths,
    process_id: str,
    expected_sha256: str,
) -> None:
    """Remove only the result named by this Action's authorized receipt."""

    name = _package_name(_result_binding(storage, process_id), expected_sha256)
    try:
        with ExitStack() as stack:
            parent_fd = _open_result_directory(stack, storage, create=False)
            with suppress(FileNotFoundError):
                os.unlink(name, dir_fd=parent_fd)
            os.fsync(parent_fd)
    except DescriptorPathMissingError:
        return
    except (DescriptorPathError, OSError) as exc:
        raise ActionFeedbackResultStorageError(
            "Cannot discard Action feedback result"
        ) from exc


def _result_binding(storage: ActionStoragePaths, process_id: str) -> str:
    try:
        validate_action_storage_component(field_name="process_id", value=process_id)
        # Bind to the owner and Action without persisting their paths.
        relative = storage.action_root.relative_to(storage.storage_base).as_posix()
    except (ActionSessionTempPathError, ValueError):
        raise ActionFeedbackResultStorageError(
            "Invalid Action feedback result binding"
        ) from None
    return _digest(json.dumps([relative, process_id]).encode("ascii"))


def _package_name(binding: str, sha256: str) -> str:
    if re.fullmatch(_SHA256_PATTERN, sha256) is None:
        raise ActionFeedbackResultStorageError("Invalid Action feedback result digest")
    return f"{binding}-{sha256}.zip"


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _encode_text(text: str | None) -> bytes | None:
    if text is None:
        return None
    if not text.strip() or len(text) > ACTION_MESSAGE_CONTENT_MAX_CODEPOINTS:
        raise ActionFeedbackResultStorageError("Invalid Action feedback result text")
    return text.encode("utf-8")


def _require_content_budget(
    files: tuple[ActionFeedbackResultFile, ...],
    answer: bytes | None,
    notes: bytes | None,
) -> None:
    size = sum(len(part) for part in (answer, notes) if part is not None) + sum(
        len(file.content) for file in files
    )
    if size > MAX_DOCUMENT_BYTES:
        raise ActionFeedbackResultStorageError(
            "Action feedback result exceeds the document byte budget"
        )


def _is_stored_entry(entry: ZipInfo) -> bool:
    return entry.compress_type == ZIP_STORED and entry.flag_bits == 0


def _artifact_names(manifest: _ResultManifest) -> list[str]:
    return [f"file-{index}" for index in range(len(manifest.keys))]


def _pack_result(
    *,
    manifest: _ResultManifest,
    answer: bytes | None,
    notes: bytes | None,
    files: tuple[ActionFeedbackResultFile, ...],
) -> bytes:
    output = BytesIO()
    with ZipFile(output, mode="w", allowZip64=False) as package:
        # Fixed timestamps and entry order make an equivalent retry byte-identical.
        package.writestr(
            ZipInfo(_MANIFEST_NAME), manifest.model_dump_json(exclude_defaults=True)
        )
        if answer is not None:
            package.writestr(ZipInfo(_ANSWER_NAME), answer)
        if notes is not None:
            package.writestr(ZipInfo(_NOTES_NAME), notes)
        for name, file in zip(_artifact_names(manifest), files, strict=True):
            package.writestr(ZipInfo(name), file.content)
    return output.getvalue()


def _open_result_directory(
    stack: ExitStack, storage: ActionStoragePaths, *, create: bool
) -> int:
    root_fd = open_directory_descriptor(
        root_path=storage.storage_base,
        relative_path=storage.action_root.relative_to(storage.storage_base).as_posix(),
    )
    stack.callback(os.close, root_fd)
    if create:
        result_fd = open_durable_action_storage_child(
            parent_fd=root_fd, name=_RESULT_DIRECTORY
        )
    else:
        result_fd = open_directory_at_descriptor(
            parent_descriptor=root_fd, relative_path=_RESULT_DIRECTORY
        )
    stack.callback(os.close, result_fd)
    return result_fd


def _read_package(*, parent_fd: int, name: str, expected_sha256: str) -> bytes:
    descriptor = open_regular_file_at_descriptor(
        parent_descriptor=parent_fd, relative_path=name
    )
    with os.fdopen(descriptor, "rb") as handle:
        data = handle.read(_MAX_PACKAGE_BYTES + 1)
    if len(data) > _MAX_PACKAGE_BYTES or _digest(data) != expected_sha256:
        raise ActionFeedbackResultStorageError(
            "Stored Action feedback result differs from its receipt"
        )
    return data


__all__ = [
    "ActionFeedbackResult",
    "ActionFeedbackResultFile",
    "ActionFeedbackResultStorageError",
    "discard_action_feedback_result",
    "read_action_feedback_result",
    "store_verified_action_feedback_result",
]
