"""Rebuild and check the files linked by a corrected Action."""

from __future__ import annotations

import asyncio
import hashlib
import os
import sys
from collections import defaultdict, deque
from collections.abc import Callable
from contextlib import AsyncExitStack, contextmanager
from dataclasses import dataclass, replace
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from pantaray_agents.agents.action_feedback.document_maker import (
    DocumentFeedbackRequest,
    DocumentFeedbackSend,
    DocumentFeedbackWorkspace,
    StagedFeedbackDocument,
    make_action_feedback_documents,
)
from pantaray_agents.agents.action_feedback.repair import (
    ActionFeedbackRepairCase,
    ExhaustedRepair,
    InvalidRepairCandidateError,
    RepairArtifact,
    RepairAttempt,
    RepairCandidate,
    VerifiedRepair,
    repair_action_feedback,
)
from pantaray_agents.agents.action_feedback.verification import (
    CriterionFinding,
    EvidenceRequirement,
    EvidenceRole,
    QualityReviewSender,
    ReviewCriterion,
    ReviewEvidence,
)
from pantaray_agents.conversation.budget import UsageTotals
from pantaray_agents.local_runtime.app_runtime_verification import (
    load_and_verify_app_runtime_python_from_env,
)
from pantaray_agents.local_runtime.descriptor_access import (
    DescriptorPathError,
    open_directory_descriptor,
    open_regular_file_at_descriptor,
)
from pantaray_agents.local_runtime.runtime.action_feedback_evidence import (
    ActionFeedbackEvidence,
)
from pantaray_agents.local_runtime.runtime.action_feedback_page_evidence import (
    action_feedback_pdf_evidence,
)
from pantaray_agents.local_runtime.runtime.action_feedback_queue import (
    ActionFeedbackJobPayload,
)
from pantaray_agents.local_runtime.runtime.browser_relay import BrowserOperationDone
from pantaray_agents.local_runtime.tooling.action_feedback_document_tools import (
    build_feedback_document_tools,
)
from pantaray_agents.local_runtime.tooling.documents import (
    MAX_DOCUMENT_BYTES,
    MAX_RENDERED_PAGES,
    DocumentExtractionError,
    ExtractedDocument,
    extract_document,
)
from pantaray_agents.local_runtime.tooling.suggestion_research.commands import (
    PinnedFolder,
)
from pantaray_agents.schema.agent.action_message_codec import (
    render_action_user_visible_text,
)
from pantaray_agents.tools.contract import BrokerPolicyError

from .action_feedback_document_baseline import (
    ActionFeedbackDocumentEvidenceError,
    ActionFeedbackDocumentFile,
    FeedbackDocumentFormat,
    feedback_document_format,
)
from .action_feedback_html_screen_evidence import action_feedback_html_screen_evidence
from .action_feedback_visual_reference import FeedbackVisualReference

if TYPE_CHECKING:
    from collections.abc import Iterator

    from .action_feedback import ActionFeedbackBrief

_CORRECTION = "source:correction"
# Design limit: eight batches of eight pages per attempt. Revisit when longer
# documents are routinely revised without exhausting the background job budget.
_MAX_REVIEW_PAGES = 8 * MAX_RENDERED_PAGES


@dataclass(frozen=True, slots=True)
class ActionFeedbackDocumentRevision:
    repair: VerifiedRepair
    files: tuple[ActionFeedbackDocumentFile, ...]

    @property
    def criteria(self) -> tuple[ReviewCriterion, ...]:
        return self.repair.criteria


async def revise_action_feedback_documents(
    *,
    evidence: ActionFeedbackEvidence,
    brief: ActionFeedbackBrief,
    baseline: tuple[ActionFeedbackDocumentFile, ...],
    payload: ActionFeedbackJobPayload,
    db_path: Path,
    busy_timeout_ms: int,
    send: DocumentFeedbackSend,
    usage: Callable[[], UsageTotals],
    send_tool_call: QualityReviewSender,
    reference: FeedbackVisualReference | None = None,
) -> ActionFeedbackDocumentRevision | ExhaustedRepair:
    """Keep the original files fixed and return only the reviewed candidate bytes."""

    if (evidence.action_id, evidence.feedback_step_id) != (
        payload["action_id"],
        payload["feedback_step_id"],
    ):
        raise ActionFeedbackDocumentEvidenceError(
            "Correction belongs to another Action"
        )
    verified_python = await asyncio.to_thread(
        load_and_verify_app_runtime_python_from_env
    )
    # In a development virtualenv the launch path, like draw_pdf's, carries
    # the renderer packages. Use it only if it still names the verified binary.
    python = Path(sys.executable).absolute()
    if python.resolve(strict=True) != verified_python:
        raise ActionFeedbackDocumentEvidenceError("The verified PDF runtime changed")
    prior, correction = evidence.prior_request, evidence.feedback_message
    original_request = render_action_user_visible_text(
        content=prior.content, supplement=prior.supplement
    )
    feedback = render_action_user_visible_text(
        content=correction.content, supplement=correction.supplement
    )

    with TemporaryDirectory(prefix="action-feedback-") as directory:
        root = Path(directory).resolve(strict=True)
        context = DocumentFeedbackWorkspace(
            db_path=db_path,
            busy_timeout_ms=busy_timeout_ms,
            user_id=payload["user_id"],
            owner_process_id=payload["process_id"],
            input_folder=root / "inputs",
            candidate_folder=root / "candidate",
            spill_root=root / "spill",
        )
        input_paths = await asyncio.to_thread(
            _stage_baseline, context.input_folder, baseline
        )
        fixed: list[ReviewEvidence] = [
            ReviewEvidence("source:request", "source", "Request", original_request),
            ReviewEvidence(_CORRECTION, "source", "User correction", text=feedback),
        ]
        for slot, file in enumerate(baseline, start=1):
            pdf, _ = await _capture_document(
                file, context=context, root=root, include_screen=False
            )
            extracted = await asyncio.to_thread(_extract_pdf, pdf)
            evidence_id = _text_id("baseline", slot)
            fixed.append(
                ReviewEvidence(evidence_id, "baseline", file.key, text=extracted.text)
            )
        formats = tuple(feedback_document_format(file.key) for file in baseline)
        latest: tuple[ActionFeedbackDocumentFile, ...] = ()

        async with AsyncExitStack() as references, AsyncExitStack() as pages:
            visual_reference: tuple[ReviewEvidence, ...] = ()
            if reference is not None:
                try:
                    source = await references.enter_async_context(
                        action_feedback_pdf_evidence(
                            user_id=context.user_id,
                            pdf_bytes=reference.pdf,
                            artifact_id=f"reference:{hashlib.sha256(reference.pdf).hexdigest()}",
                            role="source",
                            python_executable=python,
                            pages="reference_sample",
                        )
                    )
                except DocumentExtractionError as exc:
                    raise ActionFeedbackDocumentEvidenceError(
                        "The reference PDF could not be rendered"
                    ) from exc
                visual_reference = tuple(
                    replace(
                        page,
                        locator=f"Style reference {reference.name}, PDF page {page.evidence_id.rsplit(':', 1)[-1]}",
                    )
                    for page in source.evidence
                )
                fixed.extend(visual_reference)
                fixed.append(
                    ReviewEvidence(
                        "source:visual-reference-binding",
                        "source",
                        "Bound style reference",
                        text="The named style reference is compared independently in the per-page layout criteria.",
                    )
                )
            reference_ids = tuple(page.evidence_id for page in visual_reference)
            criteria = _content_criteria(brief, formats)

            async def build_candidate(attempt: RepairAttempt) -> RepairCandidate:
                nonlocal latest
                # The preceding review finished before the repair loop asks again.
                await pages.aclose()
                with _attempt_workspace(root, context) as workspace:
                    pinned = PinnedFolder.pin(workspace.candidate_folder)
                    staged = await make_action_feedback_documents(
                        DocumentFeedbackRequest(
                            original_request=original_request,
                            feedback=feedback,
                            criteria=criteria,
                            previous_unmet=tuple(
                                CriterionFinding(
                                    criterion_id=finding.criterion_id,
                                    status=finding.status,
                                    reason=finding.reason,
                                    citations=(),
                                )
                                for finding in attempt.failed_findings
                            ),
                            input_paths=input_paths,
                            visual_reference=visual_reference,
                        ),
                        workspace=workspace,
                        send=send,
                        usage=usage,
                    )
                    latest = await asyncio.to_thread(_freeze_candidate, pinned, staged)
                latest = _match_deliverables(latest, formats)
                artifacts = []
                page_count = 0
                for slot, file in enumerate(latest, start=1):
                    html = feedback_document_format(file.key) == "html"
                    pdf, screen = await _capture_document(
                        file, context=context, root=root, include_screen=html
                    )
                    screen_artifact = f"candidate:{slot}"
                    tiles: tuple[ReviewEvidence, ...] = ()
                    if html:
                        if screen is None:
                            raise ActionFeedbackDocumentEvidenceError(
                                "HTML browser screen was not captured"
                            )
                        try:
                            tiles = await pages.enter_async_context(
                                action_feedback_html_screen_evidence(
                                    user_id=context.user_id,
                                    capture=screen,
                                    artifact_id=screen_artifact,
                                )
                            )
                        except DocumentExtractionError as exc:
                            raise ActionFeedbackDocumentEvidenceError(str(exc)) from exc
                    extracted = await asyncio.to_thread(_extract_pdf, pdf)
                    page_count += extracted.total_units + len(tiles)
                    if page_count > _MAX_REVIEW_PAGES:
                        raise ActionFeedbackDocumentEvidenceError(
                            "The candidate has too many pages to verify completely"
                        )
                    rendered = list(tiles)
                    print_artifact = (
                        f"{screen_artifact}:print" if html else screen_artifact
                    )
                    for start in range(
                        1, extracted.total_units + 1, MAX_RENDERED_PAGES
                    ):
                        stop = min(
                            start + MAX_RENDERED_PAGES, extracted.total_units + 1
                        )
                        try:
                            review_pages = await pages.enter_async_context(
                                action_feedback_pdf_evidence(
                                    user_id=context.user_id,
                                    pdf_bytes=pdf,
                                    artifact_id=print_artifact,
                                    role="candidate",
                                    python_executable=python,
                                    pages=tuple(range(start, stop)),
                                )
                            )
                        except DocumentExtractionError as exc:
                            raise ActionFeedbackDocumentEvidenceError(
                                "The candidate could not be completely rendered"
                            ) from exc
                        if review_pages.page_count != extracted.total_units:
                            raise ActionFeedbackDocumentEvidenceError(
                                "Document page count changed during review"
                            )
                        if html:
                            rendered.extend(
                                replace(
                                    item,
                                    locator=f"{screen_artifact}, HTML print page {number}",
                                )
                                for number, item in enumerate(
                                    review_pages.evidence, start=start
                                )
                            )
                        else:
                            rendered.extend(review_pages.evidence)
                    text_id = _text_id("candidate", slot)
                    text = ReviewEvidence(
                        text_id, "candidate", file.key, text=extracted.text
                    )
                    artifacts.append(
                        RepairArtifact(
                            key=file.key,
                            sha256=hashlib.sha256(file.content).hexdigest(),
                            evidence=(text, *rendered),
                            review_all_pages=True,
                        )
                    )
                return RepairCandidate(artifacts=tuple(artifacts))

            async def produce(attempt: RepairAttempt) -> RepairCandidate:
                try:
                    return await build_candidate(attempt)
                except ActionFeedbackDocumentEvidenceError as exc:
                    raise InvalidRepairCandidateError(str(exc)) from exc

            repair = await repair_action_feedback(
                ActionFeedbackRepairCase(
                    original_request=original_request,
                    feedback=feedback,
                    criteria=criteria,
                    evidence=tuple(fixed),
                    style_reference_evidence_ids=reference_ids,
                ),
                make_candidate=produce,
                send_tool_call=send_tool_call,
            )
    if isinstance(repair, ExhaustedRepair):
        return repair
    return ActionFeedbackDocumentRevision(repair, latest)


def _stage_baseline(
    directory: Path, files: tuple[ActionFeedbackDocumentFile, ...]
) -> tuple[str, ...]:
    directory.mkdir(mode=0o700)
    paths = []
    for index, file in enumerate(files, start=1):
        relative = f"original-{index}/{file.key}"
        path = directory / relative
        path.parent.mkdir(mode=0o700)
        path.write_bytes(file.content)
        paths.append(relative)
    return tuple(paths)


@contextmanager
def _attempt_workspace(
    root: Path, context: DocumentFeedbackWorkspace
) -> Iterator[DocumentFeedbackWorkspace]:
    with TemporaryDirectory(dir=root, prefix="attempt-") as directory:
        attempt = Path(directory)
        candidate, spill = attempt / "candidate", attempt / "spill"
        candidate.mkdir(mode=0o700)
        spill.mkdir(mode=0o700)
        yield replace(context, candidate_folder=candidate, spill_root=spill)


def _freeze_candidate(
    folder: PinnedFolder, staged: tuple[StagedFeedbackDocument, ...]
) -> tuple[ActionFeedbackDocumentFile, ...]:
    if sum(file.byte_size for file in staged) > MAX_DOCUMENT_BYTES:
        raise ActionFeedbackDocumentEvidenceError(
            "Candidate documents exceed the byte budget"
        )
    try:
        fd = open_directory_descriptor(root_path=folder.path)
        try:
            identity = os.fstat(fd)
            if (identity.st_dev, identity.st_ino) != (folder.device, folder.inode):
                raise ActionFeedbackDocumentEvidenceError("Candidate folder changed")
            return tuple(
                ActionFeedbackDocumentFile(
                    file.relative_path,
                    _read_file(fd, file.relative_path, file.byte_size),
                )
                for file in staged
            )
        finally:
            os.close(fd)
    except (DescriptorPathError, OSError) as exc:
        raise ActionFeedbackDocumentEvidenceError(
            "Candidate files could not be frozen for review"
        ) from exc


def _read_file(folder_fd: int, name: str, size_limit: int) -> bytes:
    fd = open_regular_file_at_descriptor(
        parent_descriptor=folder_fd, relative_path=name
    )
    with os.fdopen(fd, "rb") as handle:
        if os.fstat(handle.fileno()).st_nlink != 1:
            raise ActionFeedbackDocumentEvidenceError("Candidate refers to a hard link")
        content = handle.read(size_limit + 1)
    if not content or len(content) != size_limit:
        raise ActionFeedbackDocumentEvidenceError(
            "Candidate size changed or exceeds the byte budget"
        )
    return content


def _match_deliverables(
    files: tuple[ActionFeedbackDocumentFile, ...],
    formats: tuple[FeedbackDocumentFormat, ...],
) -> tuple[ActionFeedbackDocumentFile, ...]:
    groups: dict[FeedbackDocumentFormat, deque[ActionFeedbackDocumentFile]] = (
        defaultdict(deque)
    )
    for file in files:
        groups[feedback_document_format(file.key)].append(file)
    try:
        ordered = tuple(groups[kind].popleft() for kind in formats)
    except IndexError as exc:
        raise ActionFeedbackDocumentEvidenceError(
            "Candidate deliverable is missing"
        ) from exc
    if any(groups.values()):
        raise ActionFeedbackDocumentEvidenceError("Unexpected candidate deliverables")
    return ordered


async def _capture_document(
    file: ActionFeedbackDocumentFile,
    *,
    context: DocumentFeedbackWorkspace,
    root: Path,
    include_screen: bool,
) -> tuple[bytes, BrowserOperationDone | None]:
    if feedback_document_format(file.key) == "pdf":
        return file.content, None
    with _attempt_workspace(root, context) as workspace:
        inputs = workspace.candidate_folder.parent / "html-input"
        inputs.mkdir(mode=0o700)
        frozen = inputs / "document.html"
        frozen.write_bytes(file.content)
        tools = await asyncio.to_thread(
            build_feedback_document_tools,
            replace(workspace, input_folder=inputs),
            input_paths=(frozen.name,),
        )
        try:
            _, capture = await tools.html_pages.capture(
                str(frozen), include_screen=include_screen
            )
        except BrokerPolicyError as exc:
            if exc.code not in (
                "BROWSER_NAVIGATION_FAILED",
                "BROWSER_TIMED_OUT",
                "BROWSER_RENDERER_CRASHED",
                "BROWSER_ACTION_FAILED",
            ):
                raise
            raise ActionFeedbackDocumentEvidenceError(
                "The browser could not capture or print the standalone HTML"
            ) from exc
        if capture.blocked:
            raise ActionFeedbackDocumentEvidenceError(
                "HTML could not be checked as a standalone offline document"
            )
        if len(capture.pdf) > MAX_DOCUMENT_BYTES:
            raise ActionFeedbackDocumentEvidenceError(
                "The printed HTML exceeds the document byte budget"
            )
        return capture.pdf, capture.screen


def _extract_pdf(pdf: bytes) -> ExtractedDocument:
    try:
        extracted = extract_document(source=BytesIO(pdf), document_format="pdf")
    except DocumentExtractionError as exc:
        raise ActionFeedbackDocumentEvidenceError(
            "The document could not be read"
        ) from exc
    if (
        extracted.content_truncated
        or extracted.total_units < 1
        or len(extracted.pages_without_text) == extracted.total_units
    ):
        raise ActionFeedbackDocumentEvidenceError(
            "A complete text extraction is required to verify the document content"
        )
    return extracted


def _text_id(role: EvidenceRole, slot: int) -> str:
    return f"{role}:{slot}:text"


def _content_criteria(
    brief: ActionFeedbackBrief,
    formats: tuple[FeedbackDocumentFormat, ...],
) -> tuple[ReviewCriterion, ...]:
    return tuple(
        ReviewCriterion(
            criterion_id=f"content:{slot}:{number}",
            description=f"In revised document {slot} ({kind.upper()}), confirm: {criterion}",
            requires=(
                EvidenceRequirement("source", "text", (_CORRECTION,)),
                EvidenceRequirement("baseline", "text", (_text_id("baseline", slot),)),
                EvidenceRequirement(
                    "candidate", "text", (_text_id("candidate", slot),)
                ),
                *(
                    (
                        EvidenceRequirement(
                            "candidate", "visual", (f"candidate:{slot}:screen:1",)
                        ),
                    )
                    if kind == "html"
                    else ()
                ),
            ),
        )
        for slot, kind in enumerate(formats, start=1)
        for number, criterion in enumerate(brief.criteria, start=1)
    )
