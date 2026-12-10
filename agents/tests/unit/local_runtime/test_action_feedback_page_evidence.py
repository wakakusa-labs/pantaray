from __future__ import annotations

import asyncio
import sys
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image
from pypdf import PdfWriter

from pantaray_agents.agents.core.llm_file_inputs import build_blob_file_block
from pantaray_agents.local_runtime.llm_proxy.content_files import (
    FileInputAccessError,
    prepare_content_file,
)
from pantaray_agents.local_runtime.runtime.action_feedback_page_evidence import (
    action_feedback_pdf_evidence,
)
from pantaray_agents.local_runtime.tooling.documents import (
    MAX_RENDERED_PAGES,
    DocumentExtractionError,
    PageOutOfRangeError,
)


@pytest.fixture
def image_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("LOCAL_ARTIFACT_ROOT", str(tmp_path))
    return tmp_path / "generated" / "images"


def _pdf(*, page_count: int) -> bytes:
    writer = PdfWriter()
    for index in range(page_count):
        width, height = (200, 400) if index % 2 == 0 else (400, 200)
        writer.add_blank_page(width=width, height=height)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


async def test_selected_pages_supply_exact_owner_bound_media(image_root: Path) -> None:
    async with action_feedback_pdf_evidence(
        user_id="owner",
        pdf_bytes=_pdf(page_count=3),
        artifact_id="candidate:report",
        role="candidate",
        python_executable=Path(sys.executable),
        pages=(2, 1),
    ) as rendered:
        assert rendered.page_count == 3
        assert tuple(unit.evidence_id for unit in rendered.evidence) == (
            "candidate:report:page:2",
            "candidate:report:page:1",
        )
        dimensions: list[tuple[int, int]] = []
        for unit in rendered.evidence:
            assert unit.role == "candidate"
            image = unit.image
            assert image is not None and image["source_kind"] == "local_image_blob"
            data = build_blob_file_block(image)["file_data"]
            file = prepare_content_file(user_id="owner", file_data=data)
            with Image.open(BytesIO(file.payload)) as raster:
                dimensions.append(raster.size)
            with pytest.raises(FileInputAccessError, match="invalid storage_path"):
                prepare_content_file(user_id="another-user", file_data=data)
        assert dimensions == [(1568, 784), (784, 1568)]
        assert rendered.evidence[0].locator.endswith(
            "(1568 × 784 px; width/height 2.000)"
        )
        assert rendered.evidence[1].locator.endswith(
            "(784 × 1568 px; width/height 0.500)"
        )
    assert list(image_root.rglob("*.webp")) == []
    with pytest.raises(FileInputAccessError, match="was not found"):
        prepare_content_file(user_id="owner", file_data=data)


async def test_all_pages_refuses_a_document_beyond_the_batch(image_root: Path) -> None:
    pdf = _pdf(page_count=MAX_RENDERED_PAGES + 1)
    with pytest.raises(DocumentExtractionError, match="Cannot include all"):
        async with action_feedback_pdf_evidence(
            user_id="owner",
            pdf_bytes=pdf,
            artifact_id="report",
            role="baseline",
            python_executable=Path(sys.executable),
        ):
            pytest.fail("a partial document cannot fulfill an all-pages request")

    async with action_feedback_pdf_evidence(
        user_id="owner",
        pdf_bytes=pdf,
        artifact_id="report",
        role="baseline",
        python_executable=Path(sys.executable),
        pages=(MAX_RENDERED_PAGES + 1,),
    ) as rendered:
        assert rendered.page_count == MAX_RENDERED_PAGES + 1
        assert [unit.evidence_id for unit in rendered.evidence] == [
            f"report:page:{MAX_RENDERED_PAGES + 1}"
        ]
    assert list(image_root.rglob("*.webp")) == []


async def test_missing_required_page_keeps_any_partial_images_out_of_review(
    image_root: Path,
) -> None:
    with pytest.raises(PageOutOfRangeError):
        async with action_feedback_pdf_evidence(
            user_id="owner",
            pdf_bytes=_pdf(page_count=1),
            artifact_id="report",
            role="baseline",
            python_executable=Path(sys.executable),
            pages=(1, 2),
        ):
            pytest.fail("a missing page cannot become review evidence")
    assert list(image_root.rglob("*.webp")) == []


async def test_tampered_render_fails_and_scope_cleans_up_on_cancellation(
    image_root: Path,
) -> None:
    receiving = asyncio.Event()

    async def wait_for_judge() -> None:
        async with action_feedback_pdf_evidence(
            user_id="owner",
            pdf_bytes=_pdf(page_count=1),
            artifact_id="report",
            role="source",
            python_executable=Path(sys.executable),
        ) as rendered:
            assert rendered.page_count == 1
            (unit,) = rendered.evidence
            image = unit.image
            assert image is not None and image["source_kind"] == "local_image_blob"
            path = image_root / image["storage_path"]
            path.write_bytes(b"x" * image["byte_size"])
            with pytest.raises(RuntimeError, match="sha256 mismatch"):
                prepare_content_file(
                    user_id="owner",
                    file_data=build_blob_file_block(image)["file_data"],
                )
            receiving.set()
            await asyncio.Future[None]()

    task = asyncio.create_task(wait_for_judge())
    started = asyncio.create_task(receiving.wait())
    done, _ = await asyncio.wait((task, started), return_when=asyncio.FIRST_COMPLETED)
    if task in done:
        started.cancel()
        await task
        pytest.fail("judge exited before cancellation")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert list(image_root.rglob("*.webp")) == []
