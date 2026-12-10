"""Collect visible evidence from an authorized, offline HTML review session."""

from __future__ import annotations

import math
import re
from collections.abc import Awaitable, Callable

from pantaray_agents.schema.websocket.server_messages import (
    BrowserClickOperation,
    BrowserOperation,
    BrowserPressOperation,
    BrowserScreenshotOperation,
    BrowserScrollOperation,
    BrowserSnapshotOperation,
)

from .browser_contract import BrowserPngClaim
from .browser_relay import BrowserOperationDone

# Design limit: up to 12 visited viewports per HTML deliverable. Increase it
# if legitimate decks routinely exceed the review budget.
_MAX_VIEWPORTS = 12
# Electron's BrowserScrollOperation moves by 80% of the visible height.
_SCROLL_FRACTION = 0.8
_SNAPSHOT_REF = re.compile(r" \[ref=e\d+\](?=[:\s]|$)")


_NEXT_BUTTON = re.compile(
    r'^ *- button "(?:Next slide|次のスライド)"((?: \[[^\]\n]+\])*) \[ref=(e\d+)\]$',
    flags=re.IGNORECASE | re.MULTILINE,
)


class HtmlReviewCoverageError(ValueError):
    """The browser could not provide the required views of the document."""


class HtmlReviewScrollEnd(HtmlReviewCoverageError):
    """The browser explicitly reported that the page did not scroll."""


def _next_buttons(text: str) -> list[str]:
    return [
        ref for flags, ref in _NEXT_BUTTON.findall(text) if "[disabled]" not in flags
    ]


async def capture_html_review_viewports(
    operate: Callable[[BrowserOperation], Awaitable[BrowserOperationDone]],
    *,
    printed_pages: int,
) -> tuple[BrowserOperationDone, ...]:
    """Capture a long scrolling page or every slide of a viewport-size deck.

    The caller owns the already navigated offline session and the printed page
    count of the same frozen document. A viewport-size deck must support
    ArrowRight or an explicitly named Next slide button and expose distinct
    accessible content and pixels on each slide.
    """
    if printed_pages < 1:
        raise HtmlReviewCoverageError("The HTML did not print any pages.")

    session_id: str | None = None

    async def run(operation: BrowserOperation) -> BrowserOperationDone:
        nonlocal session_id
        capture = await operate(operation)
        if session_id is not None and capture.session_id != session_id:
            raise HtmlReviewCoverageError("The browser session changed during review.")
        session_id = capture.session_id
        if capture.result.page_data.blocked or capture.result.truncated:
            raise HtmlReviewCoverageError(
                "The HTML uses unavailable resources or the browser response was truncated."
            )
        return capture

    async def screenshot(
        *, full_page: bool = False
    ) -> tuple[BrowserOperationDone, BrowserPngClaim]:
        operation = BrowserScreenshotOperation(
            action="screenshot", full_page=True if full_page else None
        )
        capture = await run(operation)
        claim = capture.result.artifact
        if not isinstance(claim, BrowserPngClaim) or not capture.artifact:
            raise HtmlReviewCoverageError(
                "The browser did not return a PNG for review."
            )
        return capture, claim

    async def snapshot() -> str:
        capture = await run(BrowserSnapshotOperation(action="snapshot"))
        text = capture.result.page_data.snapshot
        if text is None or (printed_pages > 1 and not text.strip()):
            raise HtmlReviewCoverageError(
                "Give each slide visible, accessible content so it can be reviewed."
            )
        return text

    scroll_instruction = (
        "Use a single scrollable deck or a slide viewer without scrolling."
    )

    async def check_last(text: str, observed: dict[str, str], *, issue: str) -> None:
        if _next_buttons(text):
            raise HtmlReviewCoverageError(issue)
        await run(BrowserPressOperation(action="press", key="ArrowRight"))
        after = _SNAPSHOT_REF.sub("", await snapshot()).strip()
        _, image = await screenshot()
        if observed.get(after) != image.sha256:
            raise HtmlReviewCoverageError(issue)

    async def click_next(text: str) -> None:
        buttons = _next_buttons(text)
        if len(buttons) != 1:
            raise HtmlReviewCoverageError(
                "Make ArrowRight advance the slides or provide one accessible Next slide button."
            )
        await run(BrowserClickOperation(action="click", ref=buttons[0]))

    full, full_image = await screenshot(full_page=True)
    first, viewport = await screenshot()
    if full_image.width_px != viewport.width_px:
        raise HtmlReviewCoverageError(
            "The page and viewport captures have different widths."
        )

    views = [first]
    if full_image.height_px > viewport.height_px:
        text = await snapshot()
        if _next_buttons(text):
            raise HtmlReviewCoverageError(scroll_instruction)
        last_image = viewport
        scrolls = math.ceil(
            (full_image.height_px - viewport.height_px)
            / (_SCROLL_FRACTION * viewport.height_px)
        )
        if scrolls >= _MAX_VIEWPORTS:
            raise HtmlReviewCoverageError(
                "Split the HTML into shorter documents for screen review."
            )
        for _ in range(scrolls):
            try:
                await run(BrowserScrollOperation(action="scroll", direction="down"))
            except HtmlReviewScrollEnd:
                if len(views) == 1:
                    raise HtmlReviewCoverageError(
                        "Make the long HTML page scrollable so its lower content can be reviewed."
                    ) from None
                # Scroll snapping can reach the end in fewer moves.
                break
            current, last_image = await screenshot()
            views.append(current)
            text = await snapshot()
            if _next_buttons(text):
                raise HtmlReviewCoverageError(scroll_instruction)
        await run(BrowserPressOperation(action="press", key="End"))
        _, end = await screenshot()
        if end.sha256 != last_image.sha256:
            raise HtmlReviewCoverageError(
                "Make the entire HTML reachable by scrolling; the last captured view did not include the end."
            )
        await check_last(
            text,
            {_SNAPSHOT_REF.sub("", text).strip(): last_image.sha256},
            issue=scroll_instruction,
        )
        return (full, *views)

    if printed_pages > _MAX_VIEWPORTS:
        raise HtmlReviewCoverageError(
            "Split the HTML deck into shorter decks for screen review."
        )

    text = await snapshot()
    state, digest = _SNAPSHOT_REF.sub("", text).strip(), viewport.sha256
    states, images = {state: digest}, {digest}
    use_button = False
    for _ in range(1, printed_pages):
        if use_button:
            await click_next(text)
        else:
            await run(BrowserPressOperation(action="press", key="ArrowRight"))
        text = await snapshot()
        updated_state = _SNAPSHOT_REF.sub("", text).strip()
        current, claim = await screenshot()
        if not use_button and updated_state == state and claim.sha256 == digest:
            # Neither signal changed. It is safe to try the button without
            # skipping a potentially unobserved intermediate slide.
            await click_next(text)
            use_button = True
            text = await snapshot()
            updated_state = _SNAPSHOT_REF.sub("", text).strip()
            current, claim = await screenshot()
        if updated_state in states or claim.sha256 in images:
            raise HtmlReviewCoverageError(
                f"Only {len(views)} of {printed_pages} distinct slides were visible. "
                "Make the viewer advance in order and expose each slide's content."
            )
        state, digest = updated_state, claim.sha256
        states[state] = digest
        images.add(digest)
        views.append(current)
    await check_last(
        text,
        states,
        issue="Print all the slides and finish on a view with no further slides.",
    )
    return tuple(views)
