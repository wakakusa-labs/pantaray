"""Independently review the actual files an Action is about to deliver."""

from __future__ import annotations

import asyncio
import hashlib
import math
import os
import re
import sqlite3
import sys
import unicodedata
from contextlib import AsyncExitStack, closing
from dataclasses import dataclass, replace
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from pantaray_agents.agents.action_feedback.verification import (
    EvidenceRequirement,
    QualityReviewError,
    QualityReviewRequest,
    QualityReviewSender,
    ReviewCriterion,
    ReviewEvidence,
    review_artifact_quality,
)
from pantaray_agents.local_runtime.app_runtime_verification import (
    load_and_verify_app_runtime_python_from_env,
)
from pantaray_agents.local_runtime.runtime.action_feedback_artifacts import (
    COMMENTARY_EVIDENCE_SUFFIXES,
    action_feedback_document_links,
    action_output_read_scope,
)
from pantaray_agents.local_runtime.runtime.action_feedback_page_evidence import (
    action_feedback_pdf_evidence,
)
from pantaray_agents.local_runtime.runtime.action_terminal_feedback_artifacts import (
    load_terminal_artifact_scope,
)
from pantaray_agents.local_runtime.runtime.browser_contract import BrowserPngClaim
from pantaray_agents.local_runtime.runtime.browser_relay import (
    BrowserOperationDone,
    BrowserRelayFailed,
    close_browser_session,
    request_browser_operation,
)
from pantaray_agents.local_runtime.runtime.identity import verify_current_owner
from pantaray_agents.local_runtime.runtime.runtime_env import (
    read_local_runtime_db_config,
)
from pantaray_agents.local_runtime.storage.migrations import MigrationError
from pantaray_agents.local_runtime.tooling.documents import (
    MAX_DOCUMENT_BYTES,
    MAX_RENDERED_PAGES,
    DocumentExtractionError,
    extract_document,
)
from pantaray_agents.schema.websocket import server_messages as browser
from pantaray_agents.tasks.internal_jobs.action_feedback_html_screen_evidence import (
    action_feedback_html_screen_evidence,
)
from pantaray_agents.tools.contract import BrokerPolicyError
from pantaray_agents.tools.files.read import read_leading_bytes
from pantaray_agents.tools.files.read_scope import ReadScope
from pantaray_agents.tools.files.read_target import resolve_read_target
from pantaray_agents.tools.files.workspace_descriptor_access import (
    open_workspace_file_descriptor,
)

_REFERENCE = re.compile(
    r"template|reference|existing deck|look like|brand|参照|見本|雛形|ひな形|既存|汎用資料|標準資料",
    re.I,
)
_STYLE = re.compile(
    r"match|same style|design|style|look|layout|合わせ|見た目|デザイン|配色|書式|踏襲|トンマナ",
    re.I,
)
_SLIDE_REQUEST = re.compile(
    r"\b(?:slides?|slide deck|presentation deck)\b|スライド|プレゼン資料|提案資料|デッキ",
    re.I,
)
_DOCUMENT_DELIVERY = ReviewCriterion(
    "document-delivery",
    "The runtime found no recognized HTML or PDF link in the exact reply. "
    "Fail when this reply must deliver HTML or PDF, or a deck with no specified format and no file link. "
    "A filename, completion claim, or draft text is not a delivery. Pass for advice, outlines, "
    "a required different format, or requested delivery elsewhere. Use the latest instruction.",
    (EvidenceRequirement("source", "text"), EvidenceRequirement("candidate", "text")),
)
_VERSION = re.compile(r"(?<![a-z0-9])v\d+(?:\.\d+)+(?!\d|\.\d)", re.I)
# Chromium can print unified CJK glyphs with Kangxi radical code points.
_PRINT_RADICALS = {
    code: unicodedata.normalize("NFKC", chr(code)) for code in range(0x2F00, 0x2FD6)
}


@dataclass(frozen=True, slots=True)
class ReviewedDocument:
    path: str
    sha256: str


@dataclass(frozen=True, slots=True)
class InitialDocumentReview:
    issues: tuple[str, ...] = ()
    reviewed_documents: tuple[ReviewedDocument, ...] = ()


class _ReviewUnavailable(ValueError):
    pass


class _ScrollEnd(_ReviewUnavailable):
    pass


def _read_document(scope: ReadScope, path: str, limit: int) -> bytes:
    if not Path(path).is_absolute() or path != path.strip():
        raise _ReviewUnavailable(
            "Use an authorized absolute link to the final document."
        )
    target = resolve_read_target(scope=scope, raw_path=path)
    descriptor = open_workspace_file_descriptor(
        root_path=target.canonical_root_path, relative_path=target.root_relative_path
    )
    try:
        before = os.fstat(descriptor)
        if not 0 < before.st_size <= limit:
            raise _ReviewUnavailable(
                "The document is empty or exceeds the review limit."
            )
        data = read_leading_bytes(descriptor, target=target, limit=limit + 1)
        after = os.fstat(descriptor)
    finally:
        os.close(descriptor)
    if (len(data), after.st_mtime_ns, after.st_ctime_ns) != (
        before.st_size,
        before.st_mtime_ns,
        before.st_ctime_ns,
    ):
        raise _ReviewUnavailable("The document changed while it was copied for review.")
    return data


def _requires_reference(text: str) -> bool:
    return bool(
        (_REFERENCE.search(text) or ".pdf" in text.casefold()) and _STYLE.search(text)
    )


def _reference_path(request: str, paths: tuple[str, ...]) -> str | None:
    """Use an identified, actually rendered source, never an invented path."""
    text = unicodedata.normalize("NFC", request).casefold()
    if not _requires_reference(text):
        return None
    versions = set(_VERSION.findall(text))
    matching = tuple(
        path
        for path in paths
        if not versions
        or versions.intersection(_VERSION.findall(Path(path).name.casefold()))
    )
    named = tuple(
        path
        for path in matching
        if unicodedata.normalize("NFC", Path(path).name).casefold() in text
    )
    candidates = named if ".pdf" in text else (named or matching)
    if len(candidates) == 1:
        return candidates[0]
    if not candidates or versions or not re.search(r"\blatest\b|最新", text):
        return None

    ranked: list[tuple[tuple[int, ...], str]] = []
    family: set[tuple[Path, str]] = set()
    for path in candidates:
        name = Path(path)
        version = _VERSION.search(name.stem.casefold())
        if version is None:
            return None
        family.add((name.parent, _VERSION.sub("", name.stem.casefold())))
        ranked.append((tuple(map(int, version.group()[1:].split("."))), path))
    if len(family) != 1 or len({version for version, _ in ranked}) != len(ranked):
        return None
    return max(ranked)[1]


def _read_inputs(
    db_path: Path,
    timeout: int,
    user_id: str,
    action_id: str,
    process_id: str,
    request: str,
    paths: tuple[str, ...],
) -> tuple[dict[str, bytes], tuple[str, bytes] | None]:
    authority = load_terminal_artifact_scope(
        db_path=db_path, busy_timeout_ms=timeout, user_id=user_id, action_id=action_id
    )
    if authority is None:
        raise _ReviewUnavailable("The Action has no authorized workspace for review.")
    storage, manifest_scope = authority
    scope = action_output_read_scope(manifest_scope)
    with closing(
        sqlite3.connect(
            f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=timeout / 1000
        )
    ) as db:
        owner = db.execute(
            "SELECT 1 FROM processes WHERE process_id=? AND action_id=? AND user_id=? "
            "AND kind='action' AND status='running'",
            (process_id, action_id, user_id),
        ).fetchone()
        if owner is None:
            raise _ReviewUnavailable("The Action no longer owns this review.")
        renders = db.execute(
            """
            SELECT DISTINCT json_extract(o.output_json, '$.path')
              FROM tool_invocations i JOIN tool_outputs o USING (invocation_id)
             WHERE i.action_id=? AND i.user_id=? AND i.tool_id='render_pdf_page'
               AND i.status='completed' AND o.redaction_applied=0
               AND json_extract(o.output_json, '$.kind')='pdf_pages'
            """,
            (action_id, user_id),
        ).fetchall()
    files: dict[str, bytes] = {}
    remaining = MAX_DOCUMENT_BYTES
    for path in paths:
        files[path] = _read_document(scope, path, remaining)
        remaining -= len(files[path])
    rendered = tuple(
        path
        for (path,) in renders
        if isinstance(path, str)
        and Path(path).suffix.casefold() == ".pdf"
        and path not in files
        and not Path(path).is_relative_to(storage.workspace)
    )
    reference = _reference_path(request, rendered)
    return files, None if reference is None else (
        Path(reference).name,
        _read_document(scope, reference, MAX_DOCUMENT_BYTES),
    )


async def _capture_html(
    directory: Path,
    data: bytes,
    *,
    stack: AsyncExitStack,
    db_path: Path,
    timeout: int,
    user_id: str,
    process_id: str,
    artifact_id: str,
) -> tuple[bytes, tuple[ReviewEvidence, ...]]:
    path = directory / "document.html"
    await asyncio.to_thread(path.write_bytes, data)
    policy = browser.BrowserPagePolicy(
        allow_network=False,
        file_roots=[str(directory)],
        private_roots=[],
        private_root_exceptions=[],
        secret_paths=[],
        write_hosts=[],
    )

    async def operate(operation: browser.BrowserOperation) -> BrowserOperationDone:
        result = await request_browser_operation(
            db_path=db_path,
            busy_timeout_ms=timeout,
            user_id=user_id,
            owner_process_id=process_id,
            browser="pantaray",
            user_browser=None,
            operation=operation,
            policy=policy,
            action_id=None,
        )
        if isinstance(result, BrowserRelayFailed):
            if (
                operation.action == "scroll"
                and result.code == "BROWSER_ACTION_FAILED"
                and result.message.startswith("Nothing scrolled")
            ):
                raise _ScrollEnd(str(result.message))
            raise _ReviewUnavailable(
                f"Offline browser {operation.action} failed ({result.code})."
            )
        if result.result.page_data.blocked or result.result.truncated:
            raise _ReviewUnavailable(
                "The HTML relies on unavailable resources or was truncated."
            )
        return result

    await close_browser_session(owner_process_id=process_id, browser="pantaray")
    try:
        await operate(
            browser.BrowserNavigateOperation(
                action="navigate",
                target=browser.BrowserFileTarget(kind="file", path=str(path)),
            )
        )
        full = await operate(
            browser.BrowserScreenshotOperation(action="screenshot", full_page=True)
        )
        surface = await operate(browser.BrowserScreenshotOperation(action="screenshot"))
        full_claim, viewport = full.result.artifact, surface.result.artifact
        if not isinstance(full_claim, BrowserPngClaim) or not isinstance(
            viewport, BrowserPngClaim
        ):
            raise _ReviewUnavailable("The browser returned no usable screenshots.")
        scrolls = math.ceil(
            max(0, full_claim.height_px - viewport.height_px)
            / (0.8 * viewport.height_px)
        )
        # Design limit: 12 viewport views cover ordinary six-slide browser decks.
        # Increase if legitimate longer screen checks routinely need splitting.
        if scrolls >= 12:
            raise _ReviewUnavailable(
                "Split the HTML into documents short enough for complete screen review."
            )
        screens = [surface]
        for _ in range(scrolls):
            try:
                await operate(
                    browser.BrowserScrollOperation(action="scroll", direction="down")
                )
            except _ScrollEnd:
                # A final scroll-snap can reach the end in fewer than the maximum
                # estimated moves. Full-page geometry still covers static content.
                break
            screens.append(
                await operate(browser.BrowserScreenshotOperation(action="screenshot"))
            )
        pdf = (await operate(browser.BrowserPrintOperation(action="print"))).artifact
        if not pdf:
            raise _ReviewUnavailable("The browser returned no printable document.")
        evidence: list[ReviewEvidence] = []
        for number, screenshot in enumerate((full, *screens)):
            evidence.extend(
                await stack.enter_async_context(
                    action_feedback_html_screen_evidence(
                        user_id=user_id,
                        capture=screenshot,
                        artifact_id=f"{artifact_id}:view:{number}",
                    )
                )
            )
        return pdf, tuple(evidence)
    finally:
        await close_browser_session(owner_process_id=process_id, browser="pantaray")


async def review_initial_documents(
    *,
    user_id: str,
    action_id: str,
    process_id: str,
    request: str,
    answer: str,
    send_tool_call: QualityReviewSender,
) -> InitialDocumentReview:
    paths = action_feedback_document_links(
        answer, allowed_suffixes=COMMENTARY_EVIDENCE_SUFFIXES
    )
    needs_reference = _requires_reference(request)
    if not (_SLIDE_REQUEST.search(request) or needs_reference):
        return InitialDocumentReview()
    request_evidence = ReviewEvidence("request", "source", "User request", text=request)
    try:
        verify_current_owner(user_id)
        if not paths:
            reply = ReviewEvidence("reply", "candidate", "Exact reply", text=answer)
            verdict = await review_artifact_quality(
                QualityReviewRequest((_DOCUMENT_DELIVERY,), (request_evidence, reply)),
                send_tool_call=send_tool_call,
            )
            verify_current_owner(user_id)
            return InitialDocumentReview(
                tuple(
                    finding.reason
                    for finding in verdict.findings
                    if finding.status != "pass"
                )
            )
        db_path, timeout = read_local_runtime_db_config()
        files, reference = await asyncio.to_thread(
            _read_inputs,
            db_path,
            timeout,
            user_id,
            action_id,
            process_id,
            request,
            paths,
        )
        if reference is None and needs_reference:
            raise _ReviewUnavailable(
                "Render the exact requested PDF reference before resubmitting. The authorized reference was missing or ambiguous."
            )
        verified_python = await asyncio.to_thread(
            load_and_verify_app_runtime_python_from_env
        )
        python = Path(sys.executable).absolute()
        if python.resolve(strict=True) != verified_python:
            raise _ReviewUnavailable("The verified rendering runtime changed.")
        issues: list[str] = []
        async with AsyncExitStack() as stack:
            source = [request_evidence]
            if reference:
                name, data = reference
                extracted = await asyncio.to_thread(
                    extract_document, source=BytesIO(data), document_format="pdf"
                )
                reference_pages = dict.fromkeys(
                    min(page, extracted.total_units) for page in (1, 2, 11)
                )
                rendered = await stack.enter_async_context(
                    action_feedback_pdf_evidence(
                        user_id=user_id,
                        pdf_bytes=data,
                        artifact_id="reference",
                        role="source",
                        python_executable=python,
                        pages=tuple(reference_pages),
                    )
                )
                source.extend(
                    replace(page, locator=f"{name}: {page.locator}")
                    for page in rendered.evidence
                )
            for index, (path, data) in enumerate(files.items(), 1):
                artifact_id = f"candidate:{index}"
                pdf = data
                evidence: tuple[ReviewEvidence, ...] = ()
                if Path(path).suffix.casefold() != ".pdf":
                    with TemporaryDirectory(
                        prefix="action-initial-review-"
                    ) as directory:
                        pdf, evidence = await _capture_html(
                            Path(directory).resolve(),
                            data,
                            stack=stack,
                            db_path=db_path,
                            timeout=timeout,
                            user_id=user_id,
                            process_id=process_id,
                            artifact_id=artifact_id,
                        )
                extracted = await asyncio.to_thread(
                    extract_document, source=BytesIO(pdf), document_format="pdf"
                )
                # Design limit: at most eight renderer batches per document. Revisit
                # if normal longer decks fit the review deadline with fewer renders.
                total = extracted.total_units
                if not 1 <= total <= MAX_RENDERED_PAGES * 8:
                    raise _ReviewUnavailable(
                        "The document exceeds the page review limit."
                    )
                printed: list[ReviewEvidence] = []
                for first in range(1, total + 1, MAX_RENDERED_PAGES):
                    stop = min(first + MAX_RENDERED_PAGES, total + 1)
                    rendered = await stack.enter_async_context(
                        action_feedback_pdf_evidence(
                            user_id=user_id,
                            pdf_bytes=pdf,
                            artifact_id=artifact_id,
                            role="candidate",
                            python_executable=python,
                            pages=tuple(range(first, stop)),
                        )
                    )
                    printed.extend(rendered.evidence)
                pages = (*printed, *evidence)
                contents = ReviewEvidence(
                    f"{artifact_id}:text",
                    "candidate",
                    Path(path).name,
                    text=extracted.text.translate(_PRINT_RADICALS)
                    if Path(path).suffix.casefold() != ".pdf"
                    and request.translate(_PRINT_RADICALS) == request
                    else extracted.text,
                )
                if extracted.content_truncated or not extracted.text.strip():
                    raise _ReviewUnavailable(
                        "Could not verify the complete content of the document."
                    )
                style = (EvidenceRequirement("source", "visual"),) if reference else ()
                criteria = (
                    ReviewCriterion(
                        "content",
                        "Check the requested facts, scope, language, order, and audience decision. Identify unsupported claims and missing document content. The runtime verified the attachment link separately. The document does not need a link to itself. If the style of a separate reference is requested and no images of that source are supplied, return missing_evidence.",
                        (
                            EvidenceRequirement("source", "text", ("request",)),
                            EvidenceRequirement(
                                "candidate", "text", (contents.evidence_id,)
                            ),
                        ),
                    ),
                    *(
                        ReviewCriterion(
                            f"layout:{page.evidence_id}",
                            "Assess this printed page for readability, clipping, overlaps, consistent page numbers between heading and footer, and design against its reference when supplied. Distinguish numbered sections from page indicators."
                            if page in printed
                            else "Assess the visible screen region for readable text and controls, including page indicators. Check text contrast against its actual background and whether fixed controls cover content. If two page indicators are visible, they must agree. Ignore content beyond the viewport edge.",
                            (
                                EvidenceRequirement(
                                    "candidate", "visual", (page.evidence_id,)
                                ),
                                *(style if page in printed else ()),
                            ),
                        )
                        for page in pages
                    ),
                )
                verify_current_owner(user_id)
                verdict = await review_artifact_quality(
                    QualityReviewRequest(criteria, (*source, contents, *pages)),
                    send_tool_call=send_tool_call,
                )
                issues.extend(
                    f"{Path(path).name}: {finding.reason}"
                    for finding in verdict.findings
                    if finding.status != "pass"
                )
        verify_current_owner(user_id)
        if issues:
            return InitialDocumentReview(tuple(issues[:8]))
        return InitialDocumentReview(
            reviewed_documents=tuple(
                ReviewedDocument(path, hashlib.sha256(data).hexdigest())
                for path, data in files.items()
            )
        )
    except _ReviewUnavailable as error:
        return InitialDocumentReview((str(error),))
    except QualityReviewError as error:
        issue = f"The independent verdict could not be validated. {error} Resubmit for review."
        return InitialDocumentReview((issue,))
    except (
        BrokerPolicyError,
        DocumentExtractionError,
        MigrationError,
        OSError,
        sqlite3.Error,
    ):
        issue = "Document review could not obtain trustworthy evidence. Check the authorized files and the offline renderer, then resubmit."
        return InitialDocumentReview((issue,))
