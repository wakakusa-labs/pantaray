from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

import pytest

from pantaray_agents.local_runtime.runtime.browser_contract import (
    BrowserBlockedRequest,
    BrowserOperationSucceeded,
    BrowserPageData,
    BrowserPngClaim,
)
from pantaray_agents.local_runtime.runtime.browser_relay import BrowserOperationDone
from pantaray_agents.local_runtime.runtime.html_review_viewports import (
    HtmlReviewCoverageError,
    HtmlReviewScrollEnd,
    capture_html_review_viewports,
)
from pantaray_agents.schema.websocket.server_messages import BrowserOperation


@dataclass
class _Page:
    # Each pair supplies the visible words and independent PNG identity.
    pages: tuple[tuple[str, bytes], ...]
    full_height: int = 800
    buttons: tuple[str, ...] = ()
    arrows: bool = True
    missing_png: bool = False
    blocked: bool = False
    stops_scroll_after: int | None = None
    next_button_only_at: int | None = None
    position: int = 0
    snapshots: int = 0
    clicks: list[str] = field(default_factory=list)

    async def operate(self, op: BrowserOperation) -> BrowserOperationDone:
        claim = None
        png = None
        tree = None
        if op.action == "press":
            if op.key == "End":
                self.position = len(self.pages) - 1
            else:
                assert op.key == "ArrowRight"
                if self.arrows:
                    self.position = (self.position + 1) % len(self.pages)
        elif op.action == "click":
            self.clicks.append(op.ref)
            self.position += 1
        elif op.action == "scroll":
            assert op.direction == "down"
            if (
                self.position + 1 >= len(self.pages)
                or self.position == self.stops_scroll_after
            ):
                raise HtmlReviewScrollEnd
            self.position += 1
        elif op.action == "screenshot":
            png = b"full" if op.full_page else self.pages[self.position][1]
            claim = BrowserPngClaim(
                kind="png",
                byte_size=len(png),
                sha256=hashlib.sha256(png).hexdigest(),
                width_px=1280,
                height_px=self.full_height if op.full_page else 800,
            )
            if self.missing_png:
                png = None
        elif op.action == "snapshot":
            self.snapshots += 1
            tree = f'- heading "{self.pages[self.position][0]}" [ref=e{self.snapshots + 20}]'
            disabled = " [disabled]" if self.position + 1 == len(self.pages) else ""
            if self.next_button_only_at in (None, self.position):
                tree += "".join(
                    f'\n- button "{label}"{disabled} [ref=e{index}]'
                    for index, label in enumerate(self.buttons, 1)
                )
        else:
            raise AssertionError(op.action)
        return BrowserOperationDone(
            session_id="offline-browser",
            artifact=png,
            result=BrowserOperationSucceeded(
                status="ok",
                page_data=BrowserPageData(
                    title="Synthetic deck",
                    url="file:///deck.html",
                    snapshot=tree,
                    console=None,
                    popups=[],
                    blocked=[
                        BrowserBlockedRequest(
                            reason="network_off",
                            url="https://example.com/unavailable.css",
                        )
                    ]
                    if self.blocked
                    else [],
                ),
                notes=[],
                truncated=None,
                network=[],
                artifact=claim,
                opened_host=None,
            ),
        )


def _pages(count: int) -> tuple[tuple[str, bytes], ...]:
    return tuple((f"Slide {n}", f"view {n}".encode()) for n in range(1, count + 1))


async def test_six_printed_pages_get_six_observed_viewport_images() -> None:
    page = _Page(_pages(6))
    views = await capture_html_review_viewports(page.operate, printed_pages=6)

    assert tuple(view.artifact for view in views) == tuple(png for _, png in page.pages)
    assert not page.clicks


@pytest.mark.parametrize(
    "pages",
    [
        (("Opening", b"one"), ("Closing", b"one")),
        (("Opening", b"one"), ("Opening", b"two")),
        _pages(2),
    ],
)
async def test_repeated_pixels_repeated_content_and_cycles_do_not_count(
    pages: tuple[tuple[str, bytes], ...],
) -> None:
    page = _Page(pages)
    with pytest.raises(HtmlReviewCoverageError, match="distinct slides"):
        await capture_html_review_viewports(page.operate, printed_pages=3)


@pytest.mark.parametrize("label", ["NeXt SlIdE", "次のスライド"])
async def test_one_accessible_next_button_advances_a_click_only_deck(
    label: str,
) -> None:
    page = _Page(_pages(3), buttons=(label,), arrows=False)
    views = await capture_html_review_viewports(page.operate, printed_pages=3)

    assert tuple(view.artifact for view in views) == (b"view 1", b"view 2", b"view 3")
    assert set(page.clicks) == {"e1"}


@pytest.mark.parametrize("buttons", [("Next slide", "次のスライド"), ("Next",), ()])
async def test_noop_arrow_never_clicks_ambiguous_or_unrelated_buttons(
    buttons: tuple[str, ...],
) -> None:
    page = _Page(_pages(3), buttons=buttons, arrows=False)
    with pytest.raises(
        HtmlReviewCoverageError, match="one accessible Next slide button"
    ):
        await capture_html_review_viewports(page.operate, printed_pages=3)

    assert not page.clicks


async def test_single_page_needs_no_pagination_evidence() -> None:
    page = _Page(_pages(1))
    views = await capture_html_review_viewports(page.operate, printed_pages=1)

    assert tuple(view.artifact for view in views) == (b"view 1",)
    assert not page.clicks


@pytest.mark.parametrize("printed_pages", [1, 2])
@pytest.mark.parametrize("arrows", [True, False])
async def test_print_must_include_all_pages_for_a_paginated_deck(
    printed_pages: int, arrows: bool
) -> None:
    page = _Page(_pages(3), buttons=() if arrows else ("Next slide",), arrows=arrows)
    with pytest.raises(HtmlReviewCoverageError, match="Print all the slides"):
        await capture_html_review_viewports(page.operate, printed_pages=printed_pages)


async def test_long_page_keeps_full_capture_and_each_reached_scroll_position() -> None:
    # The screen snaps to the bottom before the estimated third scroll.
    page = _Page(_pages(3), full_height=2600, arrows=False)
    views = await capture_html_review_viewports(page.operate, printed_pages=17)

    assert tuple(view.artifact for view in views) == (
        b"full",
        b"view 1",
        b"view 2",
        b"view 3",
    )


@pytest.mark.parametrize("arrows", [True, False])
async def test_a_tall_deck_with_additional_paginated_views_is_incomplete(
    arrows: bool,
) -> None:
    page = _Page(
        _pages(3),
        full_height=2080,
        buttons=() if arrows else ("次のスライド",),
        arrows=arrows,
    )
    with pytest.raises(HtmlReviewCoverageError, match="single scrollable deck"):
        await capture_html_review_viewports(page.operate, printed_pages=3)


async def test_next_control_revealed_mid_scroll_does_not_get_ignored() -> None:
    page = _Page(
        _pages(3),
        full_height=2080,
        buttons=("Next slide",),
        arrows=False,
        next_button_only_at=1,
    )
    with pytest.raises(HtmlReviewCoverageError, match="single scrollable deck"):
        await capture_html_review_viewports(page.operate, printed_pages=3)


async def test_a_scroll_that_stalls_before_the_end_is_incomplete() -> None:
    page = _Page(_pages(3), full_height=2080, arrows=False, stops_scroll_after=1)
    with pytest.raises(HtmlReviewCoverageError, match="include the end"):
        await capture_html_review_viewports(page.operate, printed_pages=3)


async def test_a_tall_page_that_never_scrolls_is_incomplete() -> None:
    page = _Page(_pages(1), full_height=1600)
    with pytest.raises(HtmlReviewCoverageError, match="scrollable"):
        await capture_html_review_viewports(page.operate, printed_pages=2)


@pytest.mark.parametrize(
    ("missing_png", "blocked", "message"),
    [(True, False, "did not return a PNG"), (False, True, "unavailable resources")],
)
async def test_nonreviewable_browser_responses_are_rejected(
    missing_png: bool, blocked: bool, message: str
) -> None:
    page = _Page(_pages(1), missing_png=missing_png, blocked=blocked)
    with pytest.raises(HtmlReviewCoverageError, match=message):
        await capture_html_review_viewports(page.operate, printed_pages=1)
