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
from pantaray_agents.schema.websocket.server_messages import (
    BrowserOperation,
    BrowserWaitOperation,
)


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
    next_button_from: int = 0
    next_button_hidden_at: int | None = None
    focus_after_click_at: int | None = None
    clamped: bool = False
    transient_scrollbar: bool = False
    scrollbar_visible: bool = False
    arrow_stops_at: int | None = None
    arrow_targets: tuple[int, ...] = ()
    repaint_on_key_after_click: bool = False
    show_focus_outline: bool = False
    disable_next_at_end: bool = True
    button_end: int | None = None
    button_wraps: bool = False
    end_position: int | None = None
    reset_position: int = 0
    position: int = 0
    snapshots: int = 0
    clicks: list[str] = field(default_factory=list)

    async def reset(self) -> BrowserOperationDone:
        self.position = self.reset_position
        return await self.operate(BrowserWaitOperation(action="wait", seconds=0.01))

    async def operate(self, op: BrowserOperation) -> BrowserOperationDone:
        claim = None
        png = None
        tree = None
        if op.action == "press":
            if self.focus_after_click_at is not None:
                self.show_focus_outline = False
            if op.key == "End":
                self.position = (
                    len(self.pages) - 1
                    if self.end_position is None
                    else self.end_position
                )
            else:
                assert op.key == "ArrowRight"
                button_disabled = self.disable_next_at_end and (
                    self.position + 1 == len(self.pages)
                )
                if (
                    self.repaint_on_key_after_click
                    and self.clicks
                    and not button_disabled
                ):
                    self.show_focus_outline = True
                if self.arrow_targets:
                    self.position = self.arrow_targets[self.position]
                elif self.arrows and self.position != self.arrow_stops_at:
                    next_position = self.position + 1
                    self.position = (
                        min(next_position, len(self.pages) - 1)
                        if self.clamped
                        else next_position % len(self.pages)
                    )
        elif op.action == "click":
            self.clicks.append(op.ref)
            end = len(self.pages) - 1 if self.button_end is None else self.button_end
            self.position = (
                0
                if self.button_wraps and self.position == end
                else min(self.position + 1, end)
            )
            if self.focus_after_click_at is not None:
                self.show_focus_outline = self.position == self.focus_after_click_at
        elif op.action == "scroll":
            assert op.direction == "down"
            if (
                self.position + 1 >= len(self.pages)
                or self.position == self.stops_scroll_after
            ):
                raise HtmlReviewScrollEnd
            self.position += 1
            self.scrollbar_visible = self.transient_scrollbar
        elif op.action == "screenshot":
            png = b"full" if op.full_page else self.pages[self.position][1]
            if not op.full_page and self.show_focus_outline:
                png += b"button focus outline"
            if not op.full_page and self.scrollbar_visible:
                png += b"scrollbar"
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
            disabled = (
                " [disabled]"
                if self.disable_next_at_end and self.position + 1 == len(self.pages)
                else ""
            )
            if (
                self.position >= self.next_button_from
                and self.position != self.next_button_hidden_at
                and self.next_button_only_at in (None, self.position)
            ):
                tree += "".join(
                    f'\n- button "{label}"{disabled} [ref=e{index}]'
                    for index, label in enumerate(self.buttons, 1)
                )
        elif op.action == "wait":
            self.scrollbar_visible = False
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
    coverage = await capture_html_review_viewports(
        page.operate, printed_pages=6, reset=page.reset
    )

    assert tuple(view.artifact for view in coverage.screenshots) == tuple(
        png for _, png in page.pages
    )
    assert not page.clicks


async def test_coverage_keeps_distinct_order_for_each_navigation_route() -> None:
    page = _Page(_pages(4), buttons=("Next slide",), arrow_targets=(2, 3, 1, 3))

    coverage = await capture_html_review_viewports(
        page.operate, printed_pages=4, reset=page.reset
    )

    assert tuple(view.artifact for view in coverage.screenshots) == (
        b"view 1",
        b"view 3",
        b"view 2",
        b"view 4",
    )
    assert tuple(
        tuple(view.artifact for view in path) for path in coverage.pager_paths
    ) == (
        (b"view 1", b"view 3", b"view 2", b"view 4"),
        (b"view 1", b"view 2", b"view 3", b"view 4"),
    )


@pytest.mark.parametrize(
    "pages",
    [
        (("Opening", b"one"), ("Closing", b"one")),
        _pages(2),
    ],
)
async def test_repeated_pixels_and_cycles_do_not_count(
    pages: tuple[tuple[str, bytes], ...],
) -> None:
    page = _Page(pages)
    with pytest.raises(HtmlReviewCoverageError, match="distinct slides"):
        await capture_html_review_viewports(
            page.operate, printed_pages=3, reset=page.reset
        )


async def test_horizontal_viewer_keeps_distinct_images_with_a_static_document_tree() -> (
    None
):
    # CDP snapshots the entire document, including offscreen sections in a CSS track.
    page = _Page(
        tuple(("Scope, operations, decision", png) for _, png in _pages(3)),
        clamped=True,
    )

    coverage = await capture_html_review_viewports(
        page.operate, printed_pages=3, reset=page.reset
    )

    assert tuple(view.artifact for view in coverage.screenshots) == (
        b"view 1",
        b"view 2",
        b"view 3",
    )


@pytest.mark.parametrize("label", ["NeXt SlIdE", "次のスライド"])
async def test_one_accessible_next_button_advances_a_click_only_deck(
    label: str,
) -> None:
    page = _Page(
        _pages(3), buttons=(label,), arrows=False, repaint_on_key_after_click=True
    )
    coverage = await capture_html_review_viewports(
        page.operate, printed_pages=3, reset=page.reset
    )

    assert tuple(view.artifact for view in coverage.screenshots) == (
        b"view 1",
        b"view 2",
        b"view 3",
    )
    assert set(page.clicks) == {"e1"}


@pytest.mark.parametrize("buttons", [("Next slide", "次のスライド"), ("Next",), ()])
async def test_noop_arrow_never_clicks_ambiguous_or_unrelated_buttons(
    buttons: tuple[str, ...],
) -> None:
    page = _Page(_pages(3), buttons=buttons, arrows=False)
    with pytest.raises(
        HtmlReviewCoverageError, match="one accessible Next slide button"
    ):
        await capture_html_review_viewports(
            page.operate, printed_pages=3, reset=page.reset
        )

    assert not page.clicks


async def test_single_page_needs_no_pagination_evidence() -> None:
    page = _Page(_pages(1))
    coverage = await capture_html_review_viewports(
        page.operate, printed_pages=1, reset=page.reset
    )

    assert tuple(view.artifact for view in coverage.screenshots) == (b"view 1",)
    assert not page.clicks


@pytest.mark.parametrize("printed_pages", [1, 2])
@pytest.mark.parametrize("arrows", [True, False])
async def test_print_must_include_all_pages_for_a_paginated_deck(
    printed_pages: int, arrows: bool
) -> None:
    page = _Page(_pages(3), buttons=() if arrows else ("Next slide",), arrows=arrows)
    with pytest.raises(HtmlReviewCoverageError, match="Print all the slides"):
        await capture_html_review_viewports(
            page.operate, printed_pages=printed_pages, reset=page.reset
        )


@pytest.mark.parametrize("printed_pages", [3, 17])
async def test_long_page_keeps_full_capture_and_each_reached_scroll_position(
    printed_pages: int,
) -> None:
    # The screen snaps to the bottom before the estimated third scroll.
    page = _Page(_pages(3), full_height=2600, arrows=False)
    coverage = await capture_html_review_viewports(
        page.operate, printed_pages=printed_pages, reset=page.reset
    )

    assert tuple(view.artifact for view in coverage.screenshots) == (
        b"full",
        b"view 1",
        b"view 2",
        b"view 3",
    )
    assert coverage.pager_paths == ()


async def test_scroll_end_accepts_the_last_view_after_the_scrollbar_hides() -> None:
    page = _Page(_pages(3), full_height=2600, arrows=False, transient_scrollbar=True)

    coverage = await capture_html_review_viewports(
        page.operate, printed_pages=3, reset=page.reset
    )

    assert b"view 3" in tuple(view.artifact for view in coverage.screenshots)
    assert not coverage.pager_paths


@pytest.mark.parametrize("stops_scroll_after", [None, 4])
async def test_scrollable_six_slide_viewer_keeps_overlapping_views_from_both_paths(
    stops_scroll_after: int | None,
) -> None:
    page = _Page(
        tuple(
            ("Every slide is in the accessibility tree", png) for _, png in _pages(6)
        ),
        full_height=4800,
        buttons=("次のスライド",),
        clamped=True,
        stops_scroll_after=stops_scroll_after,
        repaint_on_key_after_click=True,
        disable_next_at_end=False,
    )
    coverage = await capture_html_review_viewports(
        page.operate, printed_pages=6, reset=page.reset
    )

    assert tuple(view.artifact for view in coverage.screenshots) == (
        b"full",
        *(png for _, png in page.pages),
    )
    assert tuple(
        tuple(view.artifact for view in path) for path in coverage.pager_paths
    ) == (tuple(png for _, png in page.pages),)


async def test_scrollable_viewer_rejects_page_reachable_only_by_keyboard() -> None:
    page = _Page(
        _pages(4),
        full_height=2720,
        buttons=("Next slide",),
        button_end=2,
        clamped=True,
        disable_next_at_end=False,
    )
    with pytest.raises(HtmlReviewCoverageError, match="Print all the slides"):
        await capture_html_review_viewports(
            page.operate, printed_pages=3, reset=page.reset
        )


@pytest.mark.parametrize("stops_scroll_after", [None, 1])
async def test_scroll_alone_cannot_cover_unreachable_pager_state(
    stops_scroll_after: int | None,
) -> None:
    page = _Page(
        _pages(3),
        full_height=2080,
        buttons=("Next slide",),
        button_end=1,
        arrows=False,
        stops_scroll_after=stops_scroll_after,
        clamped=True,
        disable_next_at_end=False,
    )
    with pytest.raises(HtmlReviewCoverageError, match="Only 2 of 3 distinct slides"):
        await capture_html_review_viewports(
            page.operate, printed_pages=3, reset=page.reset
        )


async def test_terminal_key_wrap_does_not_click_next_on_an_earlier_slide() -> None:
    page = _Page(
        _pages(3), buttons=("Next slide",), disable_next_at_end=False, end_position=1
    )
    with pytest.raises(HtmlReviewCoverageError, match="Print all the slides"):
        await capture_html_review_viewports(
            page.operate, printed_pages=3, reset=page.reset
        )

    assert not page.clicks


@pytest.mark.parametrize("next_button_from", [0, 1])
async def test_alternate_next_route_cannot_hide_a_screen_only_page(
    next_button_from: int,
) -> None:
    page = _Page(
        _pages(4),
        buttons=("Next slide",),
        arrow_targets=(1, 3, 3, 3),
        next_button_from=next_button_from,
    )

    with pytest.raises(HtmlReviewCoverageError, match="Print all the slides"):
        await capture_html_review_viewports(
            page.operate, printed_pages=3, reset=page.reset
        )


@pytest.mark.parametrize("arrows", [True, False])
async def test_terminal_pager_can_wrap_to_the_first_reviewed_slide(
    arrows: bool,
) -> None:
    page = _Page(
        _pages(3),
        buttons=("Next slide",),
        arrows=arrows,
        disable_next_at_end=False,
        button_wraps=True,
    )
    coverage = await capture_html_review_viewports(
        page.operate, printed_pages=3, reset=page.reset
    )

    assert tuple(view.artifact for view in coverage.screenshots) == (
        b"view 1",
        b"view 2",
        b"view 3",
    )
    assert page.position == 0


async def test_scrollable_viewer_cannot_restart_at_a_different_slide() -> None:
    page = _Page(
        _pages(3),
        full_height=2080,
        buttons=("Next slide",),
        reset_position=1,
    )
    with pytest.raises(HtmlReviewCoverageError, match="restore the first slide"):
        await capture_html_review_viewports(
            page.operate, printed_pages=3, reset=page.reset
        )


async def test_next_control_revealed_mid_scroll_does_not_get_ignored() -> None:
    page = _Page(
        _pages(3),
        full_height=2080,
        buttons=("Next slide",),
        clamped=True,
        arrow_stops_at=1,
        next_button_only_at=1,
    )
    coverage = await capture_html_review_viewports(
        page.operate, printed_pages=3, reset=page.reset
    )

    assert page.clicks == ["e1"]
    assert tuple(view.artifact for view in coverage.screenshots) == (
        b"full",
        b"view 1",
        b"view 2",
        b"view 3",
    )


async def test_a_scroll_that_stalls_before_the_end_is_incomplete() -> None:
    page = _Page(_pages(3), full_height=2080, arrows=False, stops_scroll_after=1)
    with pytest.raises(HtmlReviewCoverageError, match="include the end"):
        await capture_html_review_viewports(
            page.operate, printed_pages=3, reset=page.reset
        )


async def test_pager_must_reach_a_distinct_scroll_end_before_its_next_is_checked() -> (
    None
):
    page = _Page(
        _pages(4),
        full_height=2080,
        buttons=("Next slide",),
        arrows=False,
        stops_scroll_after=1,
        next_button_only_at=2,
        end_position=2,
    )
    with pytest.raises(HtmlReviewCoverageError, match="pager must reach the last part"):
        await capture_html_review_viewports(
            page.operate, printed_pages=1, reset=page.reset
        )


async def test_a_tall_page_that_never_scrolls_is_incomplete() -> None:
    page = _Page(_pages(1), full_height=1600)
    with pytest.raises(HtmlReviewCoverageError, match="scrollable"):
        await capture_html_review_viewports(
            page.operate, printed_pages=2, reset=page.reset
        )


@pytest.mark.parametrize(
    ("missing_png", "blocked", "message"),
    [(True, False, "did not return a PNG"), (False, True, "unavailable resources")],
)
async def test_nonreviewable_browser_responses_are_rejected(
    missing_png: bool, blocked: bool, message: str
) -> None:
    page = _Page(_pages(1), missing_png=missing_png, blocked=blocked)
    with pytest.raises(HtmlReviewCoverageError, match=message):
        await capture_html_review_viewports(
            page.operate, printed_pages=1, reset=page.reset
        )


async def test_alternate_next_route_continues_after_a_keyboard_only_slide() -> None:
    page = _Page(
        _pages(5),
        buttons=("Next slide",),
        arrow_targets=(1, 2, 4, 4, 4),
        next_button_hidden_at=1,
    )

    with pytest.raises(HtmlReviewCoverageError, match="Print all the slides"):
        await capture_html_review_viewports(
            page.operate, printed_pages=4, reset=page.reset
        )


async def test_keyboard_only_slide_preserves_alternate_focus_view() -> None:
    page = _Page(
        _pages(4),
        buttons=("Next slide",),
        clamped=True,
        next_button_hidden_at=1,
        focus_after_click_at=1,
    )

    coverage = await capture_html_review_viewports(
        page.operate, printed_pages=4, reset=page.reset
    )

    assert {view.artifact for view in coverage.screenshots} == {
        *(png for _, png in page.pages),
        b"view 2button focus outline",
    }
