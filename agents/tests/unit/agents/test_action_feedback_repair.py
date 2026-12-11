from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from typing import cast

import pytest

from pantaray_agents.agents.action_feedback.repair import (
    CANDIDATE_ANSWER_ID,
    ActionFeedbackRepairCase,
    ExhaustedRepair,
    FeedbackRepairError,
    MissingFixedRepairEvidenceError,
    RepairArtifact,
    RepairAttempt,
    RepairCandidate,
    UnmetCriterion,
    VerifiedRepair,
    make_text_repair_candidate,
    repair_action_feedback,
)
from pantaray_agents.agents.action_feedback.verification import (
    EvidenceRequirement,
    EvidenceRole,
    QualityReviewError,
    ReviewCriterion,
    ReviewEvidence,
)
from pantaray_agents.agents.core.llm_file_inputs import LlmFileInput
from pantaray_agents.agents.core.mixins.llm_tool_use_mixin import LlmToolCallTurn
from pantaray_llm.contracts.json_value import JSONValue
from pantaray_llm.contracts.tool_use import LlmToolCall, LlmToolDefinition
from pantaray_llm.providers.tool_call_contract import validate_tool_arguments


def _case() -> ActionFeedbackRepairCase:
    return ActionFeedbackRepairCase(
        original_request="Prepare a notice about the outage.",
        feedback="State when the outage starts, in UTC.",
        criteria=(
            ReviewCriterion(
                criterion_id="time",
                description="Use the approved 09:00 UTC start time.",
                requires=(
                    EvidenceRequirement("source", "text", ("schedule",)),
                    EvidenceRequirement("candidate", "text"),
                ),
            ),
        ),
        evidence=(
            ReviewEvidence(
                evidence_id="schedule",
                role="source",
                locator="Approved outage schedule",
                text="The outage starts at 09:00 UTC.",
            ),
            ReviewEvidence(
                evidence_id="original",
                role="baseline",
                locator="Original notice",
                text="The outage starts tomorrow morning.",
            ),
        ),
    )


def _tool_call(name: str, arguments: dict[str, JSONValue]) -> LlmToolCallTurn:
    return LlmToolCallTurn(
        calls=(LlmToolCall(call_id="test-call", name=name, arguments=arguments),)
    )


def _verdict(
    *,
    status: str,
    reason: str,
    citations: list[JSONValue],
    copy_ready_line: int | None = None,
) -> LlmToolCallTurn:
    findings: list[JSONValue] = [
        {
            "criterion_id": "time",
            "status": status,
            "reason": reason,
            "citations": citations,
        }
    ]
    if copy_ready_line is not None:
        findings.append(
            {
                "criterion_id": "delivery:copy_ready",
                "status": "pass",
                "reason": "The answer contains only the notice.",
                "citations": [
                    {
                        "evidence_id": CANDIDATE_ANSWER_ID,
                        "modality": "text",
                        "line": copy_ready_line,
                    }
                ],
            }
        )
    return _tool_call("submit_quality_review", {"findings": findings})


def _pass(candidate_id: str = CANDIDATE_ANSWER_ID) -> LlmToolCallTurn:
    return _verdict(
        status="pass",
        reason="The candidate includes the time from the schedule.",
        citations=[
            {"evidence_id": "schedule", "modality": "text", "line": 1},
            {"evidence_id": candidate_id, "modality": "text", "line": 1},
        ],
        copy_ready_line=1 if candidate_id == CANDIDATE_ANSWER_ID else None,
    )


def _request_at(prompt: str, delimiter: str) -> dict[str, object]:
    return cast(dict[str, object], json.loads(prompt.split(delimiter, 1)[1]))


async def test_repairs_a_failed_text_attempt_using_an_independent_verdict() -> None:
    case = _case()
    generated = iter(("The outage starts at 09:00.", "The outage starts at 09:00 UTC."))
    repair_prompts: list[dict[str, object]] = []
    review_prompts: list[dict[str, object]] = []

    async def generate(
        *,
        prompt: str,
        system_instruction: str,
        tools: tuple[LlmToolDefinition, ...],
        file_inputs: list[LlmFileInput],
        stage: str,
    ) -> LlmToolCallTurn:
        repair_prompts.append(_request_at(prompt, "repair constraints\n"))
        assert [tool.name for tool in tools] == ["submit_revised_answer"]
        return _tool_call("submit_revised_answer", {"text": next(generated)})

    async def review(
        *,
        prompt: str,
        system_instruction: str,
        tools: tuple[LlmToolDefinition, ...],
        file_inputs: list[LlmFileInput],
        stage: str,
    ) -> LlmToolCallTurn:
        request = _request_at(prompt, "evidence units\n")
        review_prompts.append(request)
        units = cast(list[dict[str, object]], request["evidence"])
        answer = next(
            unit["text_lines"]
            for unit in units
            if unit["evidence_id"] == CANDIDATE_ANSWER_ID
        )
        if answer == [{"line": 1, "text": "The outage starts at 09:00."}]:
            return _verdict(
                status="fail",
                reason="Add the time zone.",
                copy_ready_line=1,
                citations=[
                    {
                        "evidence_id": CANDIDATE_ANSWER_ID,
                        "modality": "text",
                        "line": 1,
                    }
                ],
            )
        assert answer == [{"line": 1, "text": "The outage starts at 09:00 UTC."}]
        return _pass()

    async def make(attempt: RepairAttempt) -> RepairCandidate | None:
        return await make_text_repair_candidate(attempt, send_tool_call=generate)

    result = await repair_action_feedback(
        case, make_candidate=make, send_tool_call=review
    )
    assert isinstance(result, VerifiedRepair)
    assert result.attempts == 2
    assert result.candidate.text == "The outage starts at 09:00 UTC."
    assert result.review.passed
    assert repair_prompts[0]["previous_answer"] is None
    assert repair_prompts[1]["previous_answer"] == "The outage starts at 09:00."
    assert repair_prompts[1]["failed_findings"] == [
        {"criterion_id": "time", "status": "fail", "reason": "Add the time zone."}
    ]
    for field in ("original_request", "feedback", "criteria", "evidence"):
        assert repair_prompts[0][field] == repair_prompts[1][field]
    assert review_prompts[0]["criteria"] == review_prompts[1]["criteria"]


@pytest.mark.parametrize(
    ("generated", "reason", "retry_reason"),
    [
        (({"text": None},), "No supportable revised answer was submitted.", ""),
        (
            ({"text": "  "}, {"text": None}),
            "No supportable revised answer was submitted.",
            "Invalid revised answer text",
        ),
        (
            ({"text": ""}, {"text": "  "}, {"text": "\t"}),
            "Invalid revised answer text",
            "Invalid revised answer text",
        ),
        (
            ({"text": None, "notes": "Please confirm."}, {"text": None, "notes": None}),
            "No supportable revised answer was submitted.",
            "Invalid requester notes for the revised answer",
        ),
    ],
    ids=[
        "explicit-withhold",
        "empty-then-withhold",
        "budget-exhausted",
        "notes-without-answer",
    ],
)
async def test_unconfirmed_date_produces_no_verified_revision(
    generated: tuple[dict[str, JSONValue], ...], reason: str, retry_reason: str
) -> None:
    case = ActionFeedbackRepairCase(
        original_request="Give the confirmed publication date.",
        feedback="If the notice has no confirmed date, withhold the revision.",
        criteria=(
            ReviewCriterion(
                criterion_id="confirmed-date",
                description="State only the confirmed publication date.",
                requires=(
                    EvidenceRequirement("source", "text", ("notice",)),
                    EvidenceRequirement("candidate", "text"),
                ),
            ),
        ),
        evidence=(
            ReviewEvidence(
                "notice", "source", "Publication notice", text="Date pending."
            ),
        ),
    )
    attempts = iter(generated)
    repair_prompts: list[dict[str, object]] = []

    async def generate(
        *,
        prompt: str,
        system_instruction: str,
        tools: tuple[LlmToolDefinition, ...],
        file_inputs: list[LlmFileInput],
        stage: str,
    ) -> LlmToolCallTurn:
        repair_prompts.append(_request_at(prompt, "repair constraints\n"))
        arguments = next(attempts)
        assert validate_tool_arguments(arguments=arguments, tool=tools[0]) is None
        return _tool_call("submit_revised_answer", arguments)

    async def make(attempt: RepairAttempt) -> RepairCandidate | None:
        return await make_text_repair_candidate(attempt, send_tool_call=generate)

    async def review(
        *,
        prompt: str,
        system_instruction: str,
        tools: tuple[LlmToolDefinition, ...],
        file_inputs: list[LlmFileInput],
        stage: str,
    ) -> LlmToolCallTurn:
        pytest.fail("Withheld or blank text cannot provide a reviewable candidate")

    result = await repair_action_feedback(
        case, make_candidate=make, send_tool_call=review
    )

    assert result == ExhaustedRepair(
        failed_findings=(
            UnmetCriterion("candidate:deliverables", "missing_evidence", reason),
        ),
        attempts=len(generated),
    )
    for prompt in repair_prompts[1:]:
        assert prompt["previous_answer"] is None
        assert prompt["failed_findings"] == [
            {
                "criterion_id": "candidate:deliverables",
                "status": "missing_evidence",
                "reason": retry_reason,
            }
        ]


async def test_exhausted_repair_keeps_no_candidate_when_evidence_is_missing() -> None:
    case = _case()
    attempts: list[RepairAttempt] = []
    artifact = RepairArtifact(
        key="notice.pdf",
        sha256=hashlib.sha256(b"unreadable PDF").hexdigest(),
        evidence=(),
    )

    async def make(attempt: RepairAttempt) -> RepairCandidate:
        attempts.append(attempt)
        return RepairCandidate(artifacts=(artifact,))

    async def review(
        *,
        prompt: str,
        system_instruction: str,
        tools: tuple[LlmToolDefinition, ...],
        file_inputs: list[LlmFileInput],
        stage: str,
    ) -> LlmToolCallTurn:
        return _verdict(
            status="missing_evidence",
            reason="No readable text from the revised file.",
            citations=[],
        )

    result = await repair_action_feedback(
        case, make_candidate=make, send_tool_call=review
    )
    missing = UnmetCriterion(
        "time", "missing_evidence", "No readable text from the revised file."
    )
    assert result == ExhaustedRepair(failed_findings=(missing,), attempts=3)
    assert [attempt.number for attempt in attempts] == [1, 2, 3]
    assert [attempt.failed_findings for attempt in attempts] == [
        (),
        (missing,),
        (missing,),
    ]


async def test_verified_file_keeps_the_key_digest_and_evidence_that_were_reviewed() -> (
    None
):
    artifact = RepairArtifact(
        key="revised/notice.pdf",
        sha256=hashlib.sha256(b"document bytes").hexdigest(),
        evidence=(
            ReviewEvidence(
                "page-1",
                "candidate",
                "page 1",
                text="Outage start: 09:00 UTC",
            ),
        ),
    )

    async def make(attempt: RepairAttempt) -> RepairCandidate:
        return RepairCandidate(artifacts=(artifact,))

    async def review(
        *,
        prompt: str,
        system_instruction: str,
        tools: tuple[LlmToolDefinition, ...],
        file_inputs: list[LlmFileInput],
        stage: str,
    ) -> LlmToolCallTurn:
        assert artifact.key in prompt and artifact.sha256 in prompt
        return _pass("page-1")

    result = await repair_action_feedback(
        _case(), make_candidate=make, send_tool_call=review
    )
    assert isinstance(result, VerifiedRepair)
    assert result.candidate.artifacts == (artifact,)
    assert result.review.findings[0].citations[1].evidence_id == "page-1"


@pytest.mark.parametrize(
    ("key", "sha256", "role", "message"),
    [
        ("../notice.pdf", "a" * 64, "candidate", "Invalid repair artifact key"),
        (
            "notice.pdf",
            "not-a-hash",
            "candidate",
            "Invalid repair artifact content digest",
        ),
        ("notice.pdf", "a" * 64, "source", "only candidate evidence"),
        ("notice.pdf", "a" * 64, "baseline", "only candidate evidence"),
    ],
)
async def test_rejects_unbound_or_role_tampered_artifact_before_judging(
    key: str, sha256: str, role: EvidenceRole, message: str
) -> None:
    async def make(attempt: RepairAttempt) -> RepairCandidate:
        unit = ReviewEvidence("forged", role, "page 1", text="09:00 UTC")
        return RepairCandidate(artifacts=(RepairArtifact(key, sha256, (unit,)),))

    async def review(
        *,
        prompt: str,
        system_instruction: str,
        tools: tuple[LlmToolDefinition, ...],
        file_inputs: list[LlmFileInput],
        stage: str,
    ) -> LlmToolCallTurn:
        pytest.fail("Unbound evidence reached the judge")

    with pytest.raises(FeedbackRepairError, match=message):
        await repair_action_feedback(
            _case(), make_candidate=make, send_tool_call=review
        )


async def test_producer_cannot_change_a_fixed_image_seen_by_the_judge() -> None:
    original_digest = hashlib.sha256(b"original").hexdigest()
    image: LlmFileInput = {
        "source_kind": "local_image_blob",
        "ref": "attachment:original",
        "blob_ref": "original",
        "mime_type": "image/webp",
        "byte_size": 8,
        "sha256": original_digest,
        "storage_path": "original.webp",
    }
    case = _case()
    case = replace(
        case,
        evidence=(
            *case.evidence,
            ReviewEvidence("page-0", "baseline", "prior page", image=image),
        ),
    )

    async def make(attempt: RepairAttempt) -> RepairCandidate:
        producer_image = attempt.case.evidence[-1].image
        assert producer_image is not None
        producer_image["sha256"] = hashlib.sha256(b"substitute").hexdigest()
        return RepairCandidate(text="Outage start: 09:00 UTC")

    async def review(
        *,
        prompt: str,
        system_instruction: str,
        tools: tuple[LlmToolDefinition, ...],
        file_inputs: list[LlmFileInput],
        stage: str,
    ) -> LlmToolCallTurn:
        assert file_inputs[0]["sha256"] == original_digest
        return _pass()

    result = await repair_action_feedback(
        case, make_candidate=make, send_tool_call=review
    )
    assert isinstance(result, VerifiedRepair)
    assert image["sha256"] == original_digest


async def test_a_fabricated_pass_propagates_the_actual_verifier_error() -> None:
    attempts: list[int] = []

    async def make(attempt: RepairAttempt) -> RepairCandidate:
        attempts.append(attempt.number)
        return RepairCandidate(text="Outage start: 10:00 UTC")

    async def review(
        *,
        prompt: str,
        system_instruction: str,
        tools: tuple[LlmToolDefinition, ...],
        file_inputs: list[LlmFileInput],
        stage: str,
    ) -> LlmToolCallTurn:
        return _verdict(
            status="pass",
            reason="The candidate includes the approved time.",
            citations=[
                {"evidence_id": "schedule", "modality": "text", "line": 1},
                {"evidence_id": CANDIDATE_ANSWER_ID, "modality": "text", "line": 2},
            ],
            copy_ready_line=1,
        )

    with pytest.raises(
        QualityReviewError, match="Text citation must select a nonblank line"
    ):
        await repair_action_feedback(
            _case(), make_candidate=make, send_tool_call=review
        )
    assert attempts == [1]


async def test_a_missing_fixed_document_stops_before_any_generation() -> None:
    case = _case()
    case = replace(
        case,
        evidence=(
            ReviewEvidence(
                "other-schedule", "source", "Other schedule", text="09:00 UTC"
            ),
        ),
    )

    async def make(attempt: RepairAttempt) -> RepairCandidate:
        pytest.fail("A missing source document cannot be repaired by generation")

    async def review(
        *,
        prompt: str,
        system_instruction: str,
        tools: tuple[LlmToolDefinition, ...],
        file_inputs: list[LlmFileInput],
        stage: str,
    ) -> LlmToolCallTurn:
        pytest.fail("There is no candidate to judge")

    with pytest.raises(MissingFixedRepairEvidenceError) as caught:
        await repair_action_feedback(case, make_candidate=make, send_tool_call=review)
    assert caught.value.failed_findings == (
        UnmetCriterion(
            "time",
            "missing_evidence",
            "Missing fixed evidence: source text (schedule).",
        ),
    )


async def test_a_passing_answer_cannot_publish_an_unreviewed_attachment() -> None:
    artifact = RepairArtifact(
        key="extra.pdf",
        sha256=hashlib.sha256(b"unreviewed material").hexdigest(),
        evidence=(
            ReviewEvidence(
                "unreviewed-page", "candidate", "page 1", text="Unreviewed."
            ),
        ),
    )

    async def make(attempt: RepairAttempt) -> RepairCandidate:
        return RepairCandidate(text="Outage start: 09:00 UTC", artifacts=(artifact,))

    async def review(
        *,
        prompt: str,
        system_instruction: str,
        tools: tuple[LlmToolDefinition, ...],
        file_inputs: list[LlmFileInput],
        stage: str,
    ) -> LlmToolCallTurn:
        return _pass()

    with pytest.raises(FeedbackRepairError, match="did not cite every revised file"):
        await repair_action_feedback(
            _case(), make_candidate=make, send_tool_call=review
        )
