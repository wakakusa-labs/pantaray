"""Make every visible row of an offline HTML capture available to its judge."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import ExitStack, asynccontextmanager
from io import BytesIO

from PIL import Image, UnidentifiedImageError
from PIL.PngImagePlugin import PngImageFile

from pantaray_agents.agents.action_feedback.verification import ReviewEvidence
from pantaray_agents.agents.core.llm_file_inputs import LocalImageLlmFileInput
from pantaray_agents.local_runtime.runtime.browser_contract import BrowserPngClaim
from pantaray_agents.local_runtime.runtime.browser_relay import BrowserOperationDone
from pantaray_agents.local_runtime.runtime.local_image_store import (
    temporary_local_image_blob,
)
from pantaray_agents.local_runtime.tooling.documents import (
    MAX_DOCUMENT_BYTES,
    MAX_RENDERED_PAGES,
    DocumentExtractionError,
)
from pantaray_agents.local_runtime.tooling.documents.page_render import (
    MAX_RENDERED_PAGE_BYTES,
    RENDERED_PAGE_LONG_EDGE_PX,
    RENDERED_PAGE_MEDIA_TYPE,
)
from pantaray_agents.tools.files.attachment_reference import build_read_image

# Keep rows near a tile border visible together in at least one tile.
_TILE_OVERLAP_PX = 96
_TILE_STEP_PX = RENDERED_PAGE_LONG_EDGE_PX - _TILE_OVERLAP_PX


@asynccontextmanager
async def action_feedback_html_screen_evidence(
    *, user_id: str, capture: BrowserOperationDone, artifact_id: str
) -> AsyncIterator[tuple[ReviewEvidence, ...]]:
    claim, data = capture.result.artifact, capture.artifact
    if (
        capture.result.truncated is not None
        or not isinstance(claim, BrowserPngClaim)
        or not data
        or len(data) > MAX_DOCUMENT_BYTES
        or claim.width_px > RENDERED_PAGE_LONG_EDGE_PX
        or claim.height_px
        > RENDERED_PAGE_LONG_EDGE_PX + (MAX_RENDERED_PAGES - 1) * _TILE_STEP_PX
    ):
        raise DocumentExtractionError("The full HTML browser screen is unavailable")
    tiles = await asyncio.to_thread(lambda: tuple(_screen_tiles(claim, data)))
    with ExitStack() as stack:
        evidence = []
        for number, (start, stop, tile) in enumerate(tiles, start=1):
            locator = f"{artifact_id}, HTML browser screen tile {number} (rows {start + 1}–{stop})"
            blob = stack.enter_context(
                temporary_local_image_blob(
                    user_id=user_id, payload=tile, mime_type=RENDERED_PAGE_MEDIA_TYPE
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
                "mime_type": blob.mime_type,
                "sha256": image.sha256,
                "byte_size": image.byte_size,
            }
            evidence.append(
                ReviewEvidence(
                    f"{artifact_id}:screen:{number}",
                    "candidate",
                    locator,
                    image=file_input,
                )
            )
        yield tuple(evidence)


def _screen_tiles(
    claim: BrowserPngClaim, data: bytes
) -> Iterator[tuple[int, int, bytes]]:
    size = (claim.width_px, claim.height_px)
    try:
        with Image.open(BytesIO(data), formats=("PNG",)) as image:
            if (
                not isinstance(image, PngImageFile)
                or image.size != size
                or image.n_frames != 1
            ):
                raise DocumentExtractionError(
                    "The HTML capture differs from its expected screen"
                )
            width, height = size
            for start in range(0, height, _TILE_STEP_PX):
                stop = min(start + RENDERED_PAGE_LONG_EDGE_PX, height)
                with image.crop((0, start, width, stop)) as crop:
                    tile = BytesIO()
                    crop.save(tile, format="WEBP", lossless=True)
                if tile.tell() > MAX_RENDERED_PAGE_BYTES:
                    raise DocumentExtractionError(
                        "The HTML screen tile exceeds the review limit"
                    )
                yield start, stop, tile.getvalue()
                if stop == height:
                    break
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise DocumentExtractionError(
            "The HTML screen image could not be decoded"
        ) from exc
