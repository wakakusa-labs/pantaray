"""Bind a referenced PDF to the Action's current registered read authority."""

from __future__ import annotations

import os
import re
import sqlite3
import stat
import unicodedata
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path

from pantaray_agents.local_runtime.descriptor_access import DescriptorPathError
from pantaray_agents.local_runtime.runtime.action_terminal_feedback_artifacts import (
    load_terminal_artifact_scope,
)
from pantaray_agents.local_runtime.storage.migrations.connection import (
    configure_connection,
)
from pantaray_agents.local_runtime.tooling.documents import MAX_DOCUMENT_BYTES
from pantaray_agents.tools.contract import BrokerPolicyError
from pantaray_agents.tools.files.discovery import run_glob
from pantaray_agents.tools.files.read import open_read_target
from pantaray_agents.tools.files.read_contract import GlobToolArgs
from pantaray_agents.tools.files.read_scope import ReadScope
from pantaray_agents.tools.files.read_target import resolve_read_target

from .action_feedback_document_baseline import ActionFeedbackDocumentEvidenceError


@dataclass(frozen=True, slots=True)
class FeedbackVisualReference:
    name: str
    pdf: bytes


def _reference_scope(
    *, db_path: Path, busy_timeout_ms: int, user_id: str, action_id: str
) -> ReadScope | None:
    scoped = load_terminal_artifact_scope(
        db_path=db_path,
        busy_timeout_ms=busy_timeout_ms,
        user_id=user_id,
        action_id=action_id,
    )
    if scoped is None:
        return None
    _, scope = scoped
    # Restrict the historical Action snapshot to folder registrations still live
    # for this owner. One-off grants, scratch, and memory are not a template library.
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        configure_connection(connection, busy_timeout_ms)
        connection.row_factory = sqlite3.Row
        active = {
            row["root_id"]
            for row in connection.execute(
                """
                SELECT roots.root_id
                  FROM workspace_manifest_roots AS roots
                  JOIN workspace_manifests AS manifest USING (manifest_id)
                  JOIN workspace_folders AS folder
                    ON folder.folder_id = roots.source_id
                   AND folder.user_id = manifest.user_id
                   AND folder.canonical_real_path = roots.canonical_real_path
                   AND folder.real_path = roots.real_path
                 WHERE manifest.action_id = ? AND manifest.user_id = ?
                   AND roots.source_type = 'folder' AND roots.can_read = 1
                   AND folder.status = 'active'
                """,
                (action_id, user_id),
            )
        }
    return replace(
        scope,
        manifest_roots=tuple(
            root for root in scope.manifest_roots if root.root_id in active
        ),
        cwd_path=None,
    )


def previously_drawn_reference_paths(
    *,
    db_path: Path,
    busy_timeout_ms: int,
    user_id: str,
    action_id: str,
    feedback_step_id: str,
) -> tuple[str, ...]:
    """Offer actual earlier PDF renders as identities for an informal reference."""

    scope = _reference_scope(
        db_path=db_path,
        busy_timeout_ms=busy_timeout_ms,
        user_id=user_id,
        action_id=action_id,
    )
    if scope is None or not scope.manifest_roots:
        return ()
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        configure_connection(connection, busy_timeout_ms)
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            """
            SELECT json_extract(output.output_json, '$.path') AS path
              FROM tool_invocations AS invocation
              JOIN tool_outputs AS output USING (invocation_id)
              JOIN agent_action_steps AS drawn ON drawn.step_id = invocation.step_id
              JOIN agent_action_steps AS feedback
                ON feedback.action_id = drawn.action_id AND feedback.user_id = drawn.user_id
             WHERE invocation.user_id = ? AND invocation.action_id = ?
               AND feedback.step_id = ? AND drawn.step_number < feedback.step_number
               AND invocation.tool_id = 'render_pdf_page' AND invocation.status = 'completed'
               AND output.redaction_applied = 0
               AND json_extract(output.output_json, '$.kind') = 'pdf_pages'
               AND lower(json_extract(output.output_json, '$.path')) LIKE '%.pdf'
             GROUP BY path ORDER BY MAX(drawn.step_number) DESC, path LIMIT 8
            """,
            (user_id, action_id, feedback_step_id),
        ).fetchall()
    paths: list[str] = []
    for row in rows:
        path = str(row["path"])
        try:
            target = resolve_read_target(scope=scope, raw_path=path)
        except (BrokerPolicyError, OSError):
            continue
        paths.append(str(target.real_path))
    return tuple(paths)


def ground_feedback_reference_hint(
    hint: str, *, user_texts: tuple[str, ...], drawn_paths: tuple[str, ...]
) -> str | None:
    def comparable(value: str) -> str:
        return unicodedata.normalize("NFC", value).casefold()

    hint = hint.strip()
    if not hint:
        return None
    if hint in drawn_paths:
        return hint
    value = comparable(hint)
    if any(value in comparable(text) for text in user_texts):
        return hint

    matches = tuple(
        path for path in drawn_paths if comparable(Path(path).name) == value
    )
    return matches[0] if len(matches) == 1 else None


def load_feedback_visual_reference(
    *,
    db_path: Path,
    busy_timeout_ms: int,
    user_id: str,
    action_id: str,
    hint: str,
) -> FeedbackVisualReference:
    """Accept exactly one source from a registered and still-authorized folder."""

    scope = _reference_scope(
        db_path=db_path,
        busy_timeout_ms=busy_timeout_ms,
        user_id=user_id,
        action_id=action_id,
    )
    if scope is None or not scope.manifest_roots:
        raise ActionFeedbackDocumentEvidenceError("No registered reference workspace")
    name = Path(hint)
    try:
        if name.is_absolute() and name.suffix.lower() == ".pdf":
            path = str(name)
        elif name.name != hint or hint in {"", ".", ".."}:
            raise ActionFeedbackDocumentEvidenceError(
                "The reference name is not a PDF path"
            )
        else:
            exact = name.suffix.lower() == ".pdf"
            term = name.stem if exact else hint
            if not term:
                raise ActionFeedbackDocumentEvidenceError("The reference name is empty")
            version_match = (
                re.compile(
                    re.escape(unicodedata.normalize("NFC", term)) + r"(?![0-9]|\.[0-9])"
                )
                if not exact and re.search(r"[0-9]+(?:\.[0-9]+)+$", term)
                else None
            )
            paths: set[str] = set()
            for root in scope.manifest_roots:
                for form in dict.fromkeys(
                    (
                        unicodedata.normalize("NFC", term),
                        unicodedata.normalize("NFD", term),
                    )
                ):
                    literal = "".join(
                        "\\" + character if character in "\\*?[]{}" else character
                        for character in form
                    )
                    prefix = literal if exact else f"*{literal}*"
                    result = run_glob(
                        scope=scope,
                        request=GlobToolArgs(
                            base_path=str(root.canonical_real_path),
                            pattern=f"**/{prefix}.[pP][dD][fF]",
                            limit=2,
                        ),
                    )
                    paths.update(
                        path
                        for path in result.file_paths
                        if version_match is None
                        or version_match.search(
                            unicodedata.normalize("NFC", Path(path).stem)
                        )
                    )
                    if result.output["truncated"] or len(paths) > 1:
                        raise ActionFeedbackDocumentEvidenceError(
                            "The reference PDF is ambiguous"
                        )
            if len(paths) != 1:
                raise ActionFeedbackDocumentEvidenceError(
                    "The reference PDF was not found"
                )
            (path,) = paths

        target = resolve_read_target(scope=scope, raw_path=path)
        if target.real_path.suffix.lower() != ".pdf":
            raise ActionFeedbackDocumentEvidenceError(
                "The selected reference is not a PDF"
            )
        with os.fdopen(open_read_target(target), "rb") as file:
            before = os.fstat(file.fileno())
            if (
                not stat.S_ISREG(before.st_mode)
                or not 0 < before.st_size <= MAX_DOCUMENT_BYTES
            ):
                raise ActionFeedbackDocumentEvidenceError(
                    "The reference PDF has an unsupported size"
                )
            pdf = file.read(before.st_size + 1)
            after = os.fstat(file.fileno())
        if (len(pdf), after.st_mtime_ns, after.st_ctime_ns) != (
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
        ):
            raise ActionFeedbackDocumentEvidenceError(
                "The reference PDF changed during capture"
            )
    except (BrokerPolicyError, DescriptorPathError, OSError) as exc:
        raise ActionFeedbackDocumentEvidenceError(
            "The reference PDF cannot be opened"
        ) from exc
    return FeedbackVisualReference(target.real_path.name, pdf)
