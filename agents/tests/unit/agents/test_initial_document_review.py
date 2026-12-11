from __future__ import annotations

import pytest

from pantaray_agents.agents.action_agent.runtime import initial_document_review
from pantaray_agents.agents.action_agent.runtime.initial_document_reference import (
    select_rendered_reference,
)
from pantaray_agents.agents.action_agent.runtime.initial_document_review import (
    _PRINT_RADICALS,
)
from pantaray_agents.agents.core.mixins.llm_tool_use_mixin import LlmToolCallTurn
from pantaray_llm.contracts.tool_use import LlmToolCall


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
    assert select_rendered_reference(request_text, paths) == expected


def test_print_radical_normalization_keeps_fullwidth_numbers_and_punctuation() -> None:
    assert (
        "試⾏運⽤（２チーム）。".translate(_PRINT_RADICALS) == "試行運用（２チーム）。"
    )


@pytest.mark.asyncio
async def test_standing_visual_reference_must_exist_before_document_review(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reference = "Match the design of Reference v2.0.pdf for proposal slides."
    document = tmp_path / "proposal.html"
    monkeypatch.setattr(initial_document_review, "verify_current_owner", lambda _: None)
    monkeypatch.setattr(
        initial_document_review,
        "read_local_runtime_db_config",
        lambda: (tmp_path / "db", 10),
    )
    monkeypatch.setattr(
        initial_document_review,
        "_read_inputs",
        lambda *_: ({str(document): b"proposal"}, None),
    )

    async def submit_review(**kwargs: object) -> LlmToolCallTurn:
        assert "reference-exemption" in str(kwargs["prompt"])
        assert reference in str(kwargs["prompt"])
        finding = {
            "criterion_id": "reference-exemption",
            "status": "missing_evidence",
            "reason": "The slide request does not override the project rule.",
            "citations": [],
        }
        call = LlmToolCall(
            call_id="reference-review",
            name="submit_quality_review",
            arguments={"findings": [finding]},
        )
        return LlmToolCallTurn(calls=(call,))

    result = await initial_document_review.review_initial_documents(
        user_id="user",
        action_id="action",
        process_id="process",
        request="Create three HTML proposal slides for the board.",
        answer=f"[Finished slides](pantaray-{document.as_uri()})",
        send_tool_call=submit_review,
        standing_instructions=(reference,),
    )

    assert any("render_pdf_page" in issue for issue in result.issues)
    assert not result.reviewed_documents
