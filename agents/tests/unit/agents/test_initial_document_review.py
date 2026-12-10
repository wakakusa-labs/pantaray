from __future__ import annotations

import pytest

from pantaray_agents.agents.action_agent.runtime.initial_document_review import (
    _PRINT_RADICALS,
    _reference_path,
)


@pytest.mark.parametrize(
    ("request_text", "paths", "expected"),
    [
        (
            "配色を「Guide v4.2.pdf」に合わせてください。",
            ("/reports/Guide v4.2.pdf", "/reports/Guide v4.20.pdf"),
            "/reports/Guide v4.2.pdf",
        ),
        (
            "Match the reference deck's design, v4.2.",
            ("/reports/Guide v4.20.pdf",),
            None,
        ),
        (
            "Match the design of Guide v4.2.pdf.",
            ("/reports/Other v4.2.pdf",),
            None,
        ),
        (
            "いつもの汎用資料に合わせてください。",
            ("/reports/Guide v4.2.pdf", "/reports/Guide v4.20.pdf"),
            None,
        ),
        (
            "いつもの汎用資料に合わせてください。",
            ("/reports/Guide v4.2.pdf",),
            "/reports/Guide v4.2.pdf",
        ),
        (
            "いつもの汎用資料の最新版に合わせてください。",
            ("/reports/Guide v4.2.pdf", "/reports/Guide v4.20.pdf"),
            "/reports/Guide v4.20.pdf",
        ),
        (
            "Match the design of the latest reference.",
            ("/reports/One v4.2.pdf", "/reports/Other v4.20.pdf"),
            None,
        ),
        (
            "Summarize the data in Guide v4.2.pdf.",
            ("/reports/Guide v4.2.pdf",),
            None,
        ),
    ],
)
def test_reference_must_identify_one_actually_rendered_pdf(
    request_text: str, paths: tuple[str, ...], expected: str | None
) -> None:
    assert _reference_path(request_text, paths) == expected


def test_print_radical_normalization_keeps_fullwidth_numbers_and_punctuation() -> None:
    assert (
        "試⾏運⽤（２チーム）。".translate(_PRINT_RADICALS) == "試行運用（２チーム）。"
    )
