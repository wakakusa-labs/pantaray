from __future__ import annotations

import hashlib
import json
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
                {"evidence_id": "notes", "modality": "text", "line": 1},
                {"evidence_id": "new-terms", "modality": "text", "line": 1},
                {"evidence_id": "new-terms", "modality": "text", "line": 2},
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
            {"evidence_id": "old-cover", "modality": "visual", "line": None},
            {"evidence_id": candidate, "modality": "visual", "line": None},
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


@pytest.mark.parametrize("line", [4, 2, 5])
async def test_japanese_citation_uses_original_evidence_text(line: int) -> None:
    first_segment = "概" * 4000
    exact = "  試行は６週間（対象は２チーム）。\r\n"
    request = QualityReviewRequest(
        criteria=(
            ReviewCriterion(
                "duration",
                "Confirm the duration.",
                (EvidenceRequirement("candidate", "text", ("plan",)),),
            ),
        ),
        evidence=(
            ReviewEvidence(
                "plan",
                "candidate",
                "Plan",
                f"承認事項：試行。\n\n{first_segment}{exact}",
            ),
        ),
    )

    async def send(
        *,
        prompt: str,
        system_instruction: str,
        tools: tuple[LlmToolDefinition, ...],
        file_inputs: list[LlmFileInput],
        stage: str,
    ) -> LlmToolCallTurn:
        supplied = json.loads(
            prompt.split("Acceptance criteria and evidence units\n", 1)[1]
        )
        (unit,) = supplied["evidence"]
        assert "text" not in unit
        assert unit["text_lines"] == [
            {"line": 1, "text": "承認事項：試行。\n"},
            {"line": 2, "text": "\n"},
            {"line": 3, "text": first_segment},
            {"line": 4, "text": exact},
        ]
        return _turn(
            {
                "criterion_id": "duration",
                "status": "pass",
                "reason": "The trial lasts six weeks.",
                "citations": [
                    {"evidence_id": "plan", "modality": "text", "line": line}
                ],
            }
        )

    if line != 4:
        with pytest.raises(QualityReviewError, match="must select a nonblank line"):
            await review_artifact_quality(request, send_tool_call=send)
    else:
        result = await review_artifact_quality(request, send_tool_call=send)
        assert result.passed
        assert result.findings[0].citations[0].quote == exact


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
            {"evidence_id": "new-terms", "modality": "text", "line": 3},
            "must select a nonblank line",
        ),
        (
            {
                "evidence_id": "new-cover",
                "modality": "text",
                "line": 1,
            },
            "must select a nonblank line",
        ),
        (
            {
                "evidence_id": "notes",
                "modality": "text",
                "line": 1,
            },
            "missing its required evidence",
        ),
        (
            {
                "evidence_id": "page-that-does-not-exist",
                "modality": "text",
                "line": 1,
            },
            "unknown evidence",
        ),
    ],
)
async def test_will_not_pass_a_missing_misattributed_or_incomplete_line(
    candidate_citation: dict[str, JSONValue],
    message: str,
    review: Callable[[LlmToolCallTurn], Coroutine[object, object, QualityReview]],
) -> None:
    scope = _scope(
        citations=[
            {"evidence_id": "notes", "modality": "text", "line": 1},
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
        {"evidence_id": page, "modality": "visual", "line": None}
        for page in required_pages
    ]
    finding: dict[str, JSONValue] = {
        "criterion_id": "section-sequence",
        "status": "pass",
        "reason": "The overview introduces the sections in the order they appear.",
        "citations": citations,
    }

    with pytest.raises(
        QualityReviewError,
        match=r"'section-sequence'.*candidate visual.*'candidate-page-3'.*'candidate-page-5'",
    ):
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


def _long_request() -> QualityReviewRequest:
    first_pages = tuple(f"page-{number}" for number in range(1, 8))
    last_pages = tuple(f"page-{number}" for number in range(9, 15))
    return QualityReviewRequest(
        criteria=(
            ReviewCriterion(
                "title",
                "Preserve the cover hierarchy on the opening pages.",
                (
                    EvidenceRequirement("baseline", "visual"),
                    EvidenceRequirement("candidate", "visual", first_pages),
                    EvidenceRequirement("candidate", "visual"),
                ),
            ),
            ReviewCriterion(
                "milestone",
                "Make the milestone on page 8 legible.",
                (EvidenceRequirement("candidate", "visual", ("page-8",)),),
            ),
            ReviewCriterion(
                "footer",
                "Keep the milestone dates in the final pages' footers.",
                (
                    EvidenceRequirement("candidate", "visual", last_pages),
                    EvidenceRequirement("source", "text", ("milestone-dates",)),
                ),
            ),
        ),
        evidence=(
            ReviewEvidence(
                "old-cover", "baseline", "Original cover", image=_image("page-1")
            ),
            ReviewEvidence(
                "milestone-dates",
                "source",
                "Updated schedule",
                text="Delivery begins in February.",
            ),
            *(
                ReviewEvidence(
                    evidence_id=f"page-{number}",
                    role="candidate",
                    locator=f"Revised PDF, page {number}",
                    text="Delivery begins in February." if number == 9 else None,
                    image=_image(f"page-{number}"),
                )
                for number in range(1, 15)
            ),
        ),
    )


def _visual_finding(
    criterion_id: str, page_ids: tuple[str, ...]
) -> dict[str, JSONValue]:
    return {
        "criterion_id": criterion_id,
        "status": "pass",
        "reason": "The rendered pages show the requested layout.",
        "citations": [
            {"evidence_id": page_id, "modality": "visual", "line": None}
            for page_id in page_ids
        ],
    }


@pytest.mark.parametrize(
    "second_verdict",
    ["pass", "fail", "missing", "unattached", "incomplete", "corrected_citation"],
)
async def test_reviews_long_documents_in_complete_ordered_batches(
    second_verdict: str,
) -> None:
    request = _long_request()
    title = _visual_finding(
        "title", ("old-cover", *(f"page-{number}" for number in range(1, 8)))
    )
    milestone = _visual_finding("milestone", ("page-8",))
    last_pages = tuple(f"page-{number}" for number in range(9, 15))
    footer_citations: list[JSONValue] = [
        {
            "evidence_id": "milestone-dates",
            "modality": "text",
            "line": 1,
        },
        *(
            {"evidence_id": page, "modality": "visual", "line": None}
            for page in last_pages
        ),
    ]
    footer = {**_visual_finding("footer", last_pages), "citations": footer_citations}
    if second_verdict == "incomplete":
        request = replace(request, evidence=request.evidence[:-1])
        footer = {**footer, "citations": footer_citations[:-1]}
    elif second_verdict == "unattached":
        footer = {
            **footer,
            "citations": [
                *footer_citations,
                {"evidence_id": "old-cover", "modality": "visual", "line": None},
            ],
        }
    elif second_verdict == "fail":
        footer = {
            **footer,
            "status": "fail",
            "reason": "The last page's footer omits the milestone date.",
        }

    delivered: list[list[str]] = []

    async def send(
        *,
        prompt: str,
        system_instruction: str,
        tools: tuple[LlmToolDefinition, ...],
        file_inputs: list[LlmFileInput],
        stage: str,
    ) -> LlmToolCallTurn:
        data = json.loads(
            prompt.split("Acceptance criteria and evidence units\n", 1)[1]
        )
        criteria = [criterion["criterion_id"] for criterion in data["criteria"]]
        delivered.append(criteria)
        units = {unit["evidence_id"]: unit for unit in data["evidence"]}
        assert units["milestone-dates"]["text_lines"] == [
            {"line": 1, "text": "Delivery begins in February."}
        ]
        if criteria == ["title", "milestone"]:
            expected_images = tuple(f"page-{number}" for number in range(1, 9))
            assert units["old-cover"]["image_ref"] == units["page-1"]["image_ref"]
            assert (
                'Attached image for evidence IDs ["old-cover", "page-1"]: '
                + units["page-1"]["image_ref"]
            ) in prompt
            assert units["page-9"]["image_ref"] is None
            assert units["page-9"]["text_lines"] == [
                {"line": 1, "text": "Delivery begins in February."}
            ]
            turn = _turn(milestone, title)
        else:
            assert criteria == ["footer"]
            assert "old-cover" not in units
            expected_images = (
                last_pages[:-1] if second_verdict == "incomplete" else last_pages
            )
            if second_verdict == "corrected_citation" and len(delivered) == 2:
                turn = _turn(
                    {
                        **footer,
                        "citations": [
                            {
                                "evidence_id": "milestone-dates",
                                "modality": "text",
                                "line": 2,
                            },
                            *footer_citations[1:],
                        ],
                    }
                )
            else:
                if second_verdict == "corrected_citation":
                    assert "must select a nonblank line" in system_instruction
                turn = _turn() if second_verdict == "missing" else _turn(footer)
        assert [item["ref"] for item in file_inputs] == [
            _image(page)["ref"] for page in expected_images
        ]
        return turn

    errors = {
        "missing": "every supplied criterion",
        "unattached": "unknown evidence",
        "incomplete": "missing its required evidence",
    }
    if second_verdict in errors:
        with pytest.raises(QualityReviewError, match=errors[second_verdict]):
            await review_artifact_quality(request, send_tool_call=send)
    else:
        result = await review_artifact_quality(request, send_tool_call=send)
        assert result.passed is (second_verdict in {"pass", "corrected_citation"})
        assert [finding.criterion_id for finding in result.findings] == [
            "title",
            "milestone",
            "footer",
        ]
    expected = [["title", "milestone"], ["footer"]]
    if second_verdict in errors or second_verdict == "corrected_citation":
        expected.append(["footer"])
    assert delivered == expected


@pytest.mark.parametrize(
    ("required_ids", "needed"),
    [(tuple(f"page-{number}" for number in range(1, 10)), 9), ((), 14)],
)
async def test_rejects_an_unsplittable_criterion_before_any_model_call(
    required_ids: tuple[str, ...], needed: int
) -> None:
    request = _long_request()
    request = replace(
        request,
        criteria=(
            request.criteria[0],
            ReviewCriterion(
                "progression",
                "Compare the entire sequence before deciding.",
                (EvidenceRequirement("candidate", "visual", required_ids),),
            ),
        ),
    )

    async def send(
        *,
        prompt: str,
        system_instruction: str,
        tools: tuple[LlmToolDefinition, ...],
        file_inputs: list[LlmFileInput],
        stage: str,
    ) -> LlmToolCallTurn:
        pytest.fail("The verifier cannot start a review that it cannot finish.")

    with pytest.raises(QualityReviewError, match=f"'progression' needs {needed}"):
        await review_artifact_quality(request, send_tool_call=send)
