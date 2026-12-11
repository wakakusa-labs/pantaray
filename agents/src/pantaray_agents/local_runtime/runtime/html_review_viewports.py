"""Collect visible evidence from an authorized, offline HTML review session."""

from __future__ import annotations

import math
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from pantaray_agents.schema.websocket.server_messages import (
    BrowserClickOperation,
    BrowserOperation,
    BrowserPressOperation,
    BrowserScreenshotOperation,
    BrowserScrollOperation,
    BrowserSnapshotOperation,
    BrowserWaitOperation,
)

from .browser_contract import BrowserPngClaim
from .browser_relay import BrowserOperationDone

# Design limit: up to 12 slides with the pager or 12 ordinary scroll positions.
# Increase it if legitimate decks routinely exceed the review budget.
_MAX_VIEWPORTS = 12
# Electron's BrowserScrollOperation moves by 80% of the visible height.
_SCROLL_FRACTION = 0.8
# The Chromium viewer can scroll smoothly after an ArrowRight or Next click.
_SCROLL_SETTLE_SECONDS = 0.8
_SNAPSHOT_REF = re.compile(r" \[ref=e\d+\](?=[:\s]|$)")


_NEXT_BUTTON = re.compile(
    r'^ *- button "(?:Next slide|次のスライド)"((?: \[[^\]\n]+\])*) \[ref=(e\d+)\]$',
    flags=re.IGNORECASE | re.MULTILINE,
)


class HtmlReviewCoverageError(ValueError):
    """The browser could not provide the required views of the document."""


class HtmlReviewScrollEnd(HtmlReviewCoverageError):
    """The browser explicitly reported that the page did not scroll."""


@dataclass(frozen=True, slots=True)
class HtmlReviewCoverage:
    screenshots: tuple[BrowserOperationDone, ...]
    # One ordered path per distinct pager result. Compare it with print separately.
    pager_paths: tuple[tuple[BrowserOperationDone, ...], ...]


def _next_buttons(text: str) -> list[str]:
    return [
        ref for flags, ref in _NEXT_BUTTON.findall(text) if "[disabled]" not in flags
    ]


async def capture_html_review_viewports(
    operate: Callable[[BrowserOperation], Awaitable[BrowserOperationDone]],
    *,
    printed_pages: int,
    reset: Callable[[], Awaitable[BrowserOperationDone]],
) -> HtmlReviewCoverage:
    """Collect scrolling and paging views of the same frozen HTML and print.

    The caller owns the offline session. Its reset navigates back to the exact
    already authorized file, so a mixed viewer can be tested from the start.
    """
    if printed_pages < 1:
        raise HtmlReviewCoverageError("The HTML did not print any pages.")

    session_id: str | None = None

    def validate(capture: BrowserOperationDone) -> BrowserOperationDone:
        nonlocal session_id
        if session_id is not None and capture.session_id != session_id:
            raise HtmlReviewCoverageError("The browser session changed during review.")
        session_id = capture.session_id
        if capture.result.page_data.blocked or capture.result.truncated:
            raise HtmlReviewCoverageError(
                "The HTML uses unavailable resources or the browser response was truncated."
            )
        return capture

    async def run(operation: BrowserOperation) -> BrowserOperationDone:
        return validate(await operate(operation))

    async def settle() -> None:
        await run(BrowserWaitOperation(action="wait", seconds=_SCROLL_SETTLE_SECONDS))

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

    async def click_next(text: str) -> None:
        buttons = _next_buttons(text)
        if len(buttons) != 1:
            raise HtmlReviewCoverageError(
                "Make ArrowRight advance the slides or provide one accessible Next slide button."
            )
        await run(BrowserClickOperation(action="click", ref=buttons[0]))

    async def after_movement() -> tuple[str, BrowserOperationDone, BrowserPngClaim]:
        await settle()
        text = await snapshot()
        capture, claim = await screenshot()
        return text, capture, claim

    async def restore_first(image: str) -> None:
        validate(await reset())
        await settle()
        _, start = await screenshot()
        if start.sha256 != image:
            raise HtmlReviewCoverageError(
                "Reloading did not restore the first slide for review."
            )

    async def check_last(
        text: str, image: str, states: dict[str, str], *, mixed: bool, issue: str
    ) -> None:
        def known_view(snapshot_text: str, claim: BrowserPngClaim) -> bool:
            return claim.sha256 in states and (
                mixed or states[claim.sha256] == _state(snapshot_text)
            )

        await run(BrowserPressOperation(action="press", key="ArrowRight"))
        after, _, claim = await after_movement()
        if not known_view(after, claim):
            raise HtmlReviewCoverageError(issue)
        if _next_buttons(text):
            # A click may focus the button and change how key presses paint it.
            # If the key wraps to the beginning, restore the final view before
            # checking the button for an additional, unprinted slide.
            first_image = next(iter(states))
            if claim.sha256 != image:
                if claim.sha256 != first_image:
                    raise HtmlReviewCoverageError(issue)
                await run(BrowserPressOperation(action="press", key="End"))
                after, _, claim = await after_movement()
                if claim.sha256 != image or not known_view(after, claim):
                    raise HtmlReviewCoverageError(issue)
            await click_next(after)
            updated, _, claim = await after_movement()
            if claim.sha256 not in (image, first_image) or not known_view(
                updated, claim
            ):
                raise HtmlReviewCoverageError(issue)

    full, full_image = await screenshot(full_page=True)
    first, viewport = await screenshot()
    if full_image.width_px != viewport.width_px:
        raise HtmlReviewCoverageError(
            "The page and viewport captures have different widths."
        )

    views = {viewport.sha256: first}
    mixed = full_image.height_px > viewport.height_px
    scroll_end: tuple[str, str] | None = None
    if mixed:
        text = await snapshot()
        has_next = bool(_NEXT_BUTTON.search(text))
        last_image = viewport
        scrolls = math.ceil(
            (full_image.height_px - viewport.height_px)
            / (_SCROLL_FRACTION * viewport.height_px)
        )
        if scrolls >= _MAX_VIEWPORTS:
            raise HtmlReviewCoverageError(
                "Split the HTML into shorter documents for screen review."
            )
        moved = False
        for _ in range(scrolls):
            try:
                await run(BrowserScrollOperation(action="scroll", direction="down"))
            except HtmlReviewScrollEnd:
                if not moved:
                    raise HtmlReviewCoverageError(
                        "Make the long HTML page scrollable so its lower content can be reviewed."
                    ) from None
                # Scroll snapping can reach the end in fewer moves.
                break
            moved = True
            current, last_image = await screenshot()
            views.setdefault(last_image.sha256, current)
            text = await snapshot()
            has_next |= bool(_NEXT_BUTTON.search(text))
        # Let the scrollbar finish painting before comparing the two end views.
        await settle()
        current, last_image = await screenshot()
        views.setdefault(last_image.sha256, current)
        await run(BrowserPressOperation(action="press", key="End"))
        text, _, end = await after_movement()
        has_next |= bool(_NEXT_BUTTON.search(text))
        if end.sha256 != last_image.sha256:
            if not has_next:
                raise HtmlReviewCoverageError(
                    "Make the entire HTML reachable by scrolling; the last captured view did not include the end."
                )
            # A pager can reach an end view that ordinary scroll snapping misses.
            # Its final verified slide must match that view before we test for more.
            scroll_end = (end.sha256, _state(text))
        if not has_next:
            await check_last(
                text,
                end.sha256,
                {end.sha256: _state(text)},
                mixed=False,
                issue="Make all views reachable by scrolling or provide a Next slide button.",
            )
            return HtmlReviewCoverage(
                screenshots=(full, *views.values()), pager_paths=()
            )
        await restore_first(viewport.sha256)

    if printed_pages > _MAX_VIEWPORTS:
        raise HtmlReviewCoverageError(
            "Split the HTML deck into shorter decks for screen review."
        )

    text = await snapshot()
    digest = viewport.sha256
    states = {digest: _state(text)}
    use_button = False
    button_fork: int | None = None
    for page_number in range(1, printed_pages):
        can_click_next = not use_button and len(_next_buttons(text)) == 1
        if use_button:
            await click_next(text)
        else:
            await run(BrowserPressOperation(action="press", key="ArrowRight"))
        after, current, claim = await after_movement()
        if not use_button and claim.sha256 == digest and _state(after) == _state(text):
            # Both signals are unchanged, so trying the button cannot skip
            # a view reached by ArrowRight. Keep using that control once focused.
            await click_next(after)
            after, current, claim = await after_movement()
            use_button = True
        elif can_click_next and button_fork is None:
            button_fork = page_number - 1
        # The full accessibility tree can stay unchanged while a horizontal
        # viewer moves to a different viewport. Deduplicate the visible images.
        if claim.sha256 in states:
            raise HtmlReviewCoverageError(
                f"Only {len(states)} of {printed_pages} distinct slides were visible. "
                "Make the viewer advance in order and expose each slide's content."
            )
        text, digest = after, claim.sha256
        states[digest] = _state(text)
        views.setdefault(digest, current)
    if scroll_end is not None and (digest, _state(text)) != scroll_end:
        raise HtmlReviewCoverageError(
            "The pager must reach the last part of the scrolled document."
        )
    final_issue = "Print all the slides and finish on a view with no further slides."
    await check_last(
        text,
        digest,
        states,
        mixed=mixed,
        issue=final_issue,
    )
    primary_views = tuple(states)
    pager_paths = [tuple(views[image] for image in primary_views)]
    if button_fork is not None:
        await restore_first(viewport.sha256)
        text = await snapshot()
        digest = viewport.sha256
        for expected in primary_views[1 : button_fork + 1]:
            await run(BrowserPressOperation(action="press", key="ArrowRight"))
            text, _, claim = await after_movement()
            digest = claim.sha256
            if digest != expected or _state(text) != states[expected]:
                raise HtmlReviewCoverageError(final_issue)
        # From the first slide offering both controls, follow Next independently.
        # Its focus styling can differ, so keep its screenshots as their own evidence.
        button_states = {
            image: states[image] for image in primary_views[: button_fork + 1]
        }
        for _ in range(button_fork + 1, printed_pages):
            if _next_buttons(text):
                await click_next(text)
            else:
                await run(BrowserPressOperation(action="press", key="ArrowRight"))
            text, current, claim = await after_movement()
            digest = claim.sha256
            if digest in button_states:
                raise HtmlReviewCoverageError(final_issue)
            button_states[digest] = _state(text)
            views.setdefault(digest, current)
        if _next_buttons(text):
            await click_next(text)
            after, _, claim = await after_movement()
            if (
                claim.sha256 not in (digest, viewport.sha256)
                or _state(after) != button_states[claim.sha256]
            ):
                raise HtmlReviewCoverageError(final_issue)
        elif digest != primary_views[-1] or _state(text) != states[digest]:
            await check_last(
                text, digest, button_states, mixed=mixed, issue=final_issue
            )
        if tuple(button_states) != primary_views:
            pager_paths.append(tuple(views[image] for image in button_states))
    screenshots = (full, *views.values()) if mixed else tuple(views.values())
    return HtmlReviewCoverage(screenshots=screenshots, pager_paths=tuple(pager_paths))


def _state(text: str) -> str:
    return _SNAPSHOT_REF.sub("", text).strip()
