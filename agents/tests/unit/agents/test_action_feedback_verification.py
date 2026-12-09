from __future__ import annotations

import hashlib
from collections.abc import Callable, Coroutine
from dataclasses import replace

import pytest

from pantaray_agents.agents.action_feedback.verification import (
    EvidenceRequirement,
    QualityReview,
    QualityReviewError,
    QualityReviewRequest,
    ReviewCriterion,
    ReviewEvidence,
    review_artifact_quality,
)
from pantaray_agents.agents.core.llm_file_inputs import (
    LlmFileInput,
    interleave_file_inputs,
)
from pantaray_agents.agents.core.mixins.llm_tool_use_mixin import LlmToolCallTurn
from pantaray_llm.contracts.json_value import JSONValue
from pantaray_llm.contracts.tool_use import LlmToolCall, LlmToolDefinition


def _image(name: str) -> LlmFileInput:
    sha = hashlib.sha256(name.encode()).hexdigest()
    return {
        "source_kind": "workspace_file",
        "ref": f"tool_attachment:{sha[:24]}",
        "blob_ref": f"attachment_blob_{sha[:24]}",
        "mime_type": "image/webp",
        "byte_size": len(name),
        "sha256": sha,
        "workspace_root_path": "/snapshot",
        "workspace_relative_path": f"{name}.webp",
    }


def _request() -> QualityReviewRequest:
    cover = _image("cover")
    return QualityReviewRequest(
        criteria=(
            ReviewCriterion(
                criterion_id="scope",
                description="Give the contract duration specified in the negotiation notes.",
                requires=(
                    EvidenceRequirement("candidate", "text"),
                    EvidenceRequirement("source", "text"),
                ),
            ),
            ReviewCriterion(
                criterion_id="hierarchy",
                description="Preserve the cover's visible section hierarchy.",
                requires=(
                    EvidenceRequirement("baseline", "visual"),
                    EvidenceRequirement("candidate", "visual"),
                ),
            ),
        ),
        evidence=(
            ReviewEvidence(
                evidence_id="notes",
                role="source",
                locator="Negotiation notes, section 2",
                text="The agreed term was four months, starting in February.",
            ),
            ReviewEvidence(
                evidence_id="old-cover",
                role="baseline",
                locator="Original PDF, page 1",
                image=cover,
            ),
            ReviewEvidence(
                evidence_id="new-cover",
                role="candidate",
                locator="Revised PDF, page 1",
                image=cover,
            ),
            ReviewEvidence(
                evidence_id="new-terms",
                role="candidate",
                locator="Revised PDF, page 2",
                text="The delivery term is four\nmonths.",
            ),
        ),
    )


def _scope(
    *,
    citations: list[JSONValue] | None = None,
) -> dict[str, JSONValue]:
    return {
        "criterion_id": "scope",
        "status": "pass",
        "reason": "The term matches the negotiation notes.",
        "citations": (
            [
                {"evidence_id": "notes", "modality": "text", "quote": "four months"},
                {
                    "evidence_id": "new-terms",
                    "modality": "text",
                    "quote": "four months",
                },
            ]
            if citations is None
            else citations
        ),
    }


def _hierarchy(*, candidate: str = "new-cover") -> dict[str, JSONValue]:
    return {
        "criterion_id": "hierarchy",
        "status": "pass",
        "reason": "Both covers place the section below the main title.",
        "citations": [
            {"evidence_id": "old-cover", "modality": "visual", "quote": None},
            {"evidence_id": candidate, "modality": "visual", "quote": None},
        ],
    }


def _turn(*findings: dict[str, JSONValue]) -> LlmToolCallTurn:
    return LlmToolCallTurn(
        calls=(
            LlmToolCall(
                call_id="review",
                name="submit_quality_review",
                arguments={"findings": list(findings)},
            ),
        )
    )


async def _review(
    request: QualityReviewRequest, turn: LlmToolCallTurn
) -> QualityReview:
    async def send(
        *,
        prompt: str,
        system_instruction: str,
        tools: tuple[LlmToolDefinition, ...],
        file_inputs: list[LlmFileInput],
        stage: str,
    ) -> LlmToolCallTurn:
        return turn

    return await review_artifact_quality(request, send_tool_call=send)


@pytest.fixture
def review() -> Callable[[LlmToolCallTurn], Coroutine[object, object, QualityReview]]:
    async def run(turn: LlmToolCallTurn) -> QualityReview:
        return await _review(_request(), turn)

    return run


async def test_reviews_text_and_renders_against_the_supplied_criteria() -> None:
    request = _request()
    deliveries = 0

    async def send(
        *,
        prompt: str,
        system_instruction: str,
        tools: tuple[LlmToolDefinition, ...],
        file_inputs: list[LlmFileInput],
        stage: str,
    ) -> LlmToolCallTurn:
        nonlocal deliveries
        deliveries += 1
        contents = interleave_file_inputs(prompt=prompt, file_inputs=file_inputs)
        assert len(file_inputs) == 1
        assert len(contents) == 3
        assert isinstance(contents[1], dict)
        assert (
            contents[1]["file_data"]["sha256"] == hashlib.sha256(b"cover").hexdigest()
        )
        assert isinstance(contents[2], str)
        assert "Revised PDF, page 2" in contents[2]
        assert "Negotiation notes, section 2" in contents[2]
        assert "The agreed term was four months" in contents[2]
        assert "Preserve the cover's visible section hierarchy." in contents[2]
        assert tools[0].name == "submit_quality_review"
        return _turn(_hierarchy(), _scope())

    result = await review_artifact_quality(request, send_tool_call=send)

    assert deliveries == 1
    assert result.passed
    assert [finding.criterion_id for finding in result.findings] == [
        "scope",
        "hierarchy",
    ]


@pytest.mark.parametrize(
    "findings",
    [
        (_scope(),),
        (_scope(), _scope(), _hierarchy()),
        (_scope(), {**_hierarchy(), "criterion_id": "different-rule"}),
    ],
)
async def test_will_not_pass_a_missing_duplicate_or_replaced_criterion(
    findings: tuple[dict[str, JSONValue], ...],
    review: Callable[[LlmToolCallTurn], Coroutine[object, object, QualityReview]],
) -> None:
    with pytest.raises(QualityReviewError, match="every supplied criterion"):
        await review(_turn(*findings))


@pytest.mark.parametrize(
    ("candidate_citation", "message"),
    [
        (
            {"evidence_id": "new-terms", "modality": "text", "quote": "one week"},
            "does not appear",
        ),
        (
            {
                "evidence_id": "new-terms",
                "modality": "text",
                "quote": "starting in February",
            },
            "does not appear",
        ),
        (
            {
                "evidence_id": "notes",
                "modality": "text",
                "quote": "starting in February",
            },
            "missing its required evidence",
        ),
        (
            {
                "evidence_id": "page-that-does-not-exist",
                "modality": "text",
                "quote": "four months",
            },
            "unknown evidence",
        ),
    ],
)
async def test_will_not_pass_a_fabricated_misattributed_or_incomplete_quote(
    candidate_citation: dict[str, JSONValue],
    message: str,
    review: Callable[[LlmToolCallTurn], Coroutine[object, object, QualityReview]],
) -> None:
    scope = _scope(
        citations=[
            {"evidence_id": "notes", "modality": "text", "quote": "four months"},
            candidate_citation,
        ]
    )
    with pytest.raises(QualityReviewError, match=message):
        await review(_turn(scope, _hierarchy()))


@pytest.mark.parametrize(
    ("candidate", "message"),
    [("new-terms", "attached rendered image"), ("fake-page", "unknown evidence")],
)
async def test_visual_citation_requires_an_image_in_the_request(
    candidate: str,
    message: str,
    review: Callable[[LlmToolCallTurn], Coroutine[object, object, QualityReview]],
) -> None:
    with pytest.raises(QualityReviewError, match=message):
        await review(_turn(_scope(), _hierarchy(candidate=candidate)))


async def test_requires_every_named_page_before_passing_a_visual_criterion() -> None:
    required_pages = tuple(f"candidate-page-{page}" for page in range(2, 6))
    request = QualityReviewRequest(
        criteria=(
            ReviewCriterion(
                criterion_id="section-sequence",
                description="Show the three sections in order after the overview.",
                requires=(EvidenceRequirement("candidate", "visual", required_pages),),
            ),
        ),
        evidence=tuple(
            ReviewEvidence(
                evidence_id=evidence_id,
                role="candidate",
                locator=f"Revised PDF, page {page}",
                image=_image(evidence_id),
            )
            for page, evidence_id in enumerate(required_pages, start=2)
        ),
    )
    citations: list[JSONValue] = [
        {"evidence_id": page, "modality": "visual", "quote": None}
        for page in required_pages
    ]
    finding: dict[str, JSONValue] = {
        "criterion_id": "section-sequence",
        "status": "pass",
        "reason": "The overview introduces the sections in the order they appear.",
        "citations": citations,
    }

    with pytest.raises(QualityReviewError, match="missing its required evidence"):
        await _review(request, _turn({**finding, "citations": citations[:1]}))
    assert (await _review(request, _turn(finding))).passed

    incomplete = replace(request, evidence=request.evidence[:-1])
    with pytest.raises(QualityReviewError, match="missing its required evidence"):
        await _review(incomplete, _turn({**finding, "citations": citations[:-1]}))
    result = await _review(
        incomplete,
        _turn(
            {
                **finding,
                "status": "missing_evidence",
                "reason": "The final section's page could not be rendered.",
                "citations": citations[:-1],
            },
        ),
    )
    assert not result.passed
    assert result.findings[0].status == "missing_evidence"


@pytest.mark.parametrize("status", ["fail", "missing_evidence"])
async def test_returns_a_failed_review_with_each_reason(
    status: str,
    review: Callable[[LlmToolCallTurn], Coroutine[object, object, QualityReview]],
) -> None:
    finding: dict[str, JSONValue] = {
        "criterion_id": "hierarchy",
        "status": status,
        "reason": "The candidate's cover could not be verified.",
        "citations": [],
    }
    result = await review(_turn(_scope(), finding))

    assert not result.passed
    assert result.findings[1].status == status
    assert result.findings[1].reason == finding["reason"]


async def test_rejects_a_truncated_or_malformed_submission(
    review: Callable[[LlmToolCallTurn], Coroutine[object, object, QualityReview]],
) -> None:
    turn = _turn(_scope(), _hierarchy())
    with pytest.raises(QualityReviewError, match="one complete"):
        await review(LlmToolCallTurn(calls=turn.calls, dropped_call_names=("other",)))

    with pytest.raises(QualityReviewError, match="invalid shape"):
        await review(_turn(_scope(), {**_hierarchy(), "status": "approved"}))
