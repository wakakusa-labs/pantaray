"""Draw the exact PDF bytes supplied by an Action feedback job."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from contextlib import ExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from pantaray_agents.agents.action_feedback.verification import (
    EvidenceRole,
    ReviewEvidence,
)
from pantaray_agents.agents.core.llm_file_inputs import LocalImageLlmFileInput
from pantaray_agents.local_runtime.tooling.documents import (
    MAX_DOCUMENT_BYTES,
    MAX_RENDERED_PAGES,
    RENDERED_PAGE_MEDIA_TYPE,
    DocumentExtractionError,
    DocumentTooLargeError,
    render_pdf_pages,
)
from pantaray_agents.tools.files.attachment_reference import build_read_image

from .local_image_store import temporary_local_image_blob
from .runtime_env import read_local_runtime_artifact_root


@dataclass(frozen=True, slots=True)
class ActionFeedbackPdfEvidence:
    page_count: int
    evidence: tuple[ReviewEvidence, ...]


@asynccontextmanager
async def action_feedback_pdf_evidence(
    *,
    user_id: str,
    pdf_bytes: bytes,
    artifact_id: str,
    role: EvidenceRole,
    python_executable: Path,
    pages: tuple[int, ...] | Literal["reference_sample"] | None = None,
) -> AsyncIterator[ActionFeedbackPdfEvidence]:
    """Keep exact visual inputs available while the judge consumes the evidence.

    The caller owns the PDF bytes and assigns a distinct, path-free artifact
    id. Explicit page numbers are 1-based and preserve request order. An
    all-pages request fails if the document cannot fit in one batch. A
    reference sample draws the cover and up to two body pages.
    """

    if re.fullmatch(r"[A-Za-z0-9:_-]{1,128}", artifact_id) is None:
        raise ValueError("PDF evidence requires a path-free artifact id")
    if isinstance(pages, tuple) and (
        not 1 <= len(pages) <= MAX_RENDERED_PAGES
        or any(page < 1 for page in pages)
        or len(set(pages)) != len(pages)
    ):
        raise ValueError(
            f"PDF evidence requires 1 to {MAX_RENDERED_PAGES} distinct positive page numbers"
        )
    if len(pdf_bytes) > MAX_DOCUMENT_BYTES:
        raise DocumentTooLargeError(
            f"document is larger than {MAX_DOCUMENT_BYTES} bytes"
        )

    # Other local Action tools are denied this app-owned root.
    with TemporaryDirectory(
        prefix="feedback-pdf-", dir=read_local_runtime_artifact_root()
    ) as directory:
        pdf_path = Path(directory).resolve(strict=True) / "document.pdf"
        pdf_path.write_bytes(pdf_bytes)
        if pages is None or pages == "reference_sample":
            metadata = await render_pdf_pages(
                pdf_path=pdf_path, pages=(), python_executable=python_executable
            )
            if pages == "reference_sample" and metadata.page_count >= 1:
                # Design limit: a cover and two body examples fit alongside each
                # candidate in one review. Expand when mixed-template decks need it.
                pages = tuple(
                    dict.fromkeys(
                        (1, min(2, metadata.page_count), min(11, metadata.page_count))
                    )
                )
            elif not 1 <= metadata.page_count <= MAX_RENDERED_PAGES:
                raise DocumentExtractionError(
                    f"Cannot include all {metadata.page_count} PDF pages in one "
                    f"review batch of at most {MAX_RENDERED_PAGES} pages"
                )
            else:
                pages = tuple(range(1, metadata.page_count + 1))
        rendered = await render_pdf_pages(
            pdf_path=pdf_path, pages=pages, python_executable=python_executable
        )

    with ExitStack() as images:
        evidence: list[ReviewEvidence] = []
        for page in rendered.pages:
            locator = f"{artifact_id}, PDF page {page.number}"
            blob = images.enter_context(
                temporary_local_image_blob(
                    user_id=user_id,
                    payload=page.payload,
                    mime_type=RENDERED_PAGE_MEDIA_TYPE,
                )
            )
            image = build_read_image(
                display_path=locator, mime_type=blob.mime_type, payload=blob.payload
            )
            file_input: LocalImageLlmFileInput = {
                "source_kind": "local_image_blob",
                "storage_path": blob.storage_path,
                "ref": image.ref,
                "blob_ref": image.blob_ref,
                "mime_type": image.mime_type,
                "sha256": image.sha256,
                "byte_size": image.byte_size,
            }
            evidence.append(
                ReviewEvidence(
                    evidence_id=f"{artifact_id}:page:{page.number}",
                    role=role,
                    locator=locator,
                    image=file_input,
                )
            )
        yield ActionFeedbackPdfEvidence(rendered.page_count, tuple(evidence))
