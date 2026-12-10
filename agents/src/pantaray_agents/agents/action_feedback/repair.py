"""Regenerate a private Action result and independently verify each attempt."""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, replace
from typing import Final, Literal

from pydantic import ValidationError

from pantaray_agents.agents.core.llm_file_inputs import LlmFileInput
from pantaray_agents.schema.agent.action_message import (
    ACTION_MESSAGE_CONTENT_MAX_CODEPOINTS,
)
from pantaray_agents.schema.agent.suggestion import SUGGESTION_ARTIFACTS_ADAPTER
from pantaray_agents.utils.prompt_loader import load_config
from pantaray_llm.contracts.tool_use import LlmToolDefinition

from .verification import (
    EvidenceModality,
    EvidenceRequirement,
    EvidenceRole,
    QualityReview,
    QualityReviewRequest,
    QualityReviewSender,
    ReviewCriterion,
    ReviewEvidence,
    review_artifact_quality,
)

CANDIDATE_ANSWER_ID: Final = "candidate:answer"
CANDIDATE_NOTES_ID: Final = "candidate:notes"
# Design limit: at most three candidate generations and three independent
# verdicts per correction. Revisit when useful repairs regularly hit the cap
# within the job's existing inference budget.
_MAX_ATTEMPTS: Final = 3
_SHA256 = re.compile(r"[0-9a-f]{64}")
_TEXT_PROMPT = "action/feedback_repair_text"
_TEXT_TOOL = LlmToolDefinition(
    name="submit_revised_answer",
    description=(
        "Provide the complete answer and any separate requester-only notes. "
        "Use null text when the user's requirements leave no supported answer."
    ),
    parameters={
        "type": "object",
        "properties": {
            "text": {
                "type": ["string", "null"],
                "maxLength": ACTION_MESSAGE_CONTENT_MAX_CODEPOINTS,
            },
            "notes": {
                "type": ["string", "null"],
                "description": "Separate guidance or questions for the requester.",
                "maxLength": ACTION_MESSAGE_CONTENT_MAX_CODEPOINTS,
            },
        },
        "required": ["text"],
        "additionalProperties": False,
    },
)


class FeedbackRepairError(ValueError):
    """The supplied repair attempt cannot be judged as a candidate."""


@dataclass(frozen=True, slots=True)
class ActionFeedbackRepairCase:
    original_request: str
    feedback: str
    criteria: tuple[ReviewCriterion, ...]
    evidence: tuple[ReviewEvidence, ...]
    style_reference_evidence_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RepairArtifact:
    """A materialized file and its evidence, bound to its content digest.

    The producer owns confinement and keeps these exact bytes available until
    the result has been consumed. The key is relative to that attempt's root.
    """

    key: str
    sha256: str
    evidence: tuple[ReviewEvidence, ...]
    review_all_pages: bool = False


@dataclass(frozen=True, slots=True)
class RepairCandidate:
    text: str | None = None
    artifacts: tuple[RepairArtifact, ...] = ()
    notes: str | None = None


@dataclass(frozen=True, slots=True)
class UnmetCriterion:
    criterion_id: str
    status: Literal["fail", "missing_evidence"]
    reason: str


class InvalidRepairCandidateError(FeedbackRepairError):
    """The maker can fix a problem with this candidate on a later attempt."""


class MissingFixedRepairEvidenceError(FeedbackRepairError):
    def __init__(self, failed_findings: tuple[UnmetCriterion, ...]) -> None:
        super().__init__("Required source or baseline evidence is unavailable")
        self.failed_findings = failed_findings


@dataclass(frozen=True, slots=True)
class RepairAttempt:
    case: ActionFeedbackRepairCase
    number: int
    previous_candidate: RepairCandidate | None
    failed_findings: tuple[UnmetCriterion, ...]


type RepairCandidateProducer = Callable[
    [RepairAttempt], Awaitable[RepairCandidate | None]
]


@dataclass(frozen=True, slots=True)
class VerifiedRepair:
    candidate: RepairCandidate
    review: QualityReview
    attempts: int
    status: Literal["verified"] = "verified"
    criteria: tuple[ReviewCriterion, ...] = ()


@dataclass(frozen=True, slots=True)
class ExhaustedRepair:
    failed_findings: tuple[UnmetCriterion, ...]
    attempts: int
    status: Literal["exhausted"] = "exhausted"


async def repair_action_feedback(
    case: ActionFeedbackRepairCase,
    *,
    make_candidate: RepairCandidateProducer,
    send_tool_call: QualityReviewSender,
) -> VerifiedRepair | ExhaustedRepair:
    """Keep one rubric and evidence snapshot across every private attempt.

    An explicit absence of a candidate ends the repair before judging.
    The judge is called through a stateless sender for every candidate. Only a
    passing verdict can return a candidate to the caller. An invalid verdict
    or unavailable provider propagates to the job rather than becoming a pass.
    """
    if any(unit.role == "candidate" for unit in case.evidence):
        raise FeedbackRepairError("Fixed evidence cannot contain a candidate")
    frozen_case = replace(case, evidence=_copy_evidence(case.evidence))
    _require_fixed_evidence(frozen_case)
    previous: RepairCandidate | None = None
    failed: tuple[UnmetCriterion, ...] = ()
    for number in range(1, _MAX_ATTEMPTS + 1):
        attempt = RepairAttempt(
            case=replace(frozen_case, evidence=_copy_evidence(frozen_case.evidence)),
            number=number,
            previous_candidate=None if previous is None else _copy_candidate(previous),
            failed_findings=failed,
        )
        try:
            produced = await make_candidate(attempt)
            if produced is None:
                return ExhaustedRepair(
                    failed_findings=(
                        UnmetCriterion(
                            "candidate:deliverables",
                            "missing_evidence",
                            "No supportable revised answer was submitted.",
                        ),
                    ),
                    attempts=number,
                )
            candidate = _copy_candidate(produced)
            candidate_evidence = _candidate_evidence(candidate)
            criteria = (
                frozen_case.criteria
                + _page_review_criteria(
                    candidate, frozen_case.style_reference_evidence_ids
                )
                + _delivery_review_criteria(candidate)
            )
        except InvalidRepairCandidateError as exc:
            failed = (
                UnmetCriterion("candidate:deliverables", "missing_evidence", str(exc)),
            )
            continue
        review = await review_artifact_quality(
            QualityReviewRequest(
                criteria=criteria,
                evidence=frozen_case.evidence + candidate_evidence,
            ),
            send_tool_call=send_tool_call,
        )
        if review.passed:
            _require_reviewed_candidate(candidate, review)
            return VerifiedRepair(
                candidate=candidate, review=review, attempts=number, criteria=criteria
            )
        failed = tuple(
            UnmetCriterion(finding.criterion_id, finding.status, finding.reason)
            for finding in review.findings
            if finding.status != "pass"
        )
        previous = candidate
    return ExhaustedRepair(failed_findings=failed, attempts=_MAX_ATTEMPTS)


def _page_review_criteria(
    candidate: RepairCandidate, style_reference_ids: tuple[str, ...]
) -> tuple[ReviewCriterion, ...]:
    style = (
        " Compare the relevant layout against the reference pages for palette, "
        "type, spacing, hierarchy, and page structure. Match the corresponding "
        "page type without copying unrelated content."
        if style_reference_ids
        else ""
    )
    reference = (
        (EvidenceRequirement("source", "visual", style_reference_ids),)
        if style_reference_ids
        else ()
    )
    criteria = []
    for artifact in candidate.artifacts:
        if not artifact.review_all_pages:
            continue
        pages = tuple(unit for unit in artifact.evidence if unit.image is not None)
        if not pages:
            raise FeedbackRepairError(
                "A document marked for page review has no renders"
            )
        for page in pages:
            criteria.append(
                ReviewCriterion(
                    criterion_id=f"layout:{page.evidence_id}",
                    description=(
                        f"Inspect {page.locator} on its own. Confirm the page is usable "
                        "and readable without missing or clipped content, overlapping "
                        "elements, or visual problems. Check the user's correction on "
                        "this page wherever it applies." + style
                    ),
                    requires=(
                        EvidenceRequirement("candidate", "visual", (page.evidence_id,)),
                        *reference,
                    ),
                )
            )
    return tuple(criteria)


def _delivery_review_criteria(
    candidate: RepairCandidate,
) -> tuple[ReviewCriterion, ...]:
    if candidate.text is None:
        return ()
    ids: tuple[str, ...] = (CANDIDATE_ANSWER_ID,)
    description = (
        "The answer alone must be ready to copy for its intended audience. "
        "For a draft addressed to someone else, the answer must start with the "
        "message itself and include each needed summary once within it. Fail if "
        "sending would require deleting a preface, draft label, requester-only "
        "recap, question, or approval request."
    )
    if candidate.notes is not None:
        ids += (CANDIDATE_NOTES_ID,)
        description += (
            " Check the notes separately: they must be useful only to the requester, "
            "grounded in the request and evidence, and contain no required part of the "
            "recipient-facing answer."
        )
    return (
        ReviewCriterion(
            "delivery:copy_ready",
            description,
            (EvidenceRequirement("candidate", "text", ids),),
        ),
    )


def _require_fixed_evidence(case: ActionFeedbackRepairCase) -> None:
    available: dict[tuple[EvidenceRole, EvidenceModality], set[str]] = {}
    for unit in case.evidence:
        if unit.text and unit.text.strip():
            available.setdefault((unit.role, "text"), set()).add(unit.evidence_id)
        if unit.image is not None:
            available.setdefault((unit.role, "visual"), set()).add(unit.evidence_id)
    failed = []
    for criterion in case.criteria:
        missing = []
        for requirement in criterion.requires:
            if requirement.role == "candidate":
                continue
            ids = available.get((requirement.role, requirement.modality), set())
            absent = [
                unit_id for unit_id in requirement.required_ids if unit_id not in ids
            ]
            if not ids or absent:
                detail = f"{requirement.role} {requirement.modality}"
                missing.append(f"{detail} ({', '.join(absent)})" if absent else detail)
        if missing:
            failed.append(
                UnmetCriterion(
                    criterion.criterion_id,
                    "missing_evidence",
                    f"Missing fixed evidence: {', '.join(missing)}.",
                )
            )
    if failed:
        raise MissingFixedRepairEvidenceError(tuple(failed))


def _require_reviewed_candidate(
    candidate: RepairCandidate, review: QualityReview
) -> None:
    reviewed_ids = {
        citation.evidence_id
        for finding in review.findings
        for citation in finding.citations
    }
    if candidate.text is not None and CANDIDATE_ANSWER_ID not in reviewed_ids:
        raise FeedbackRepairError("A passing review did not cite the revised answer")
    if candidate.notes is not None and CANDIDATE_NOTES_ID not in reviewed_ids:
        raise FeedbackRepairError("A passing review did not cite the requester notes")
    if any(
        not any(unit.evidence_id in reviewed_ids for unit in artifact.evidence)
        for artifact in candidate.artifacts
    ):
        raise FeedbackRepairError("A passing review did not cite every revised file")


def _copy_evidence(evidence: tuple[ReviewEvidence, ...]) -> tuple[ReviewEvidence, ...]:
    # File inputs are typed dictionaries of scalar values. Copy just that
    # mutable leaf before giving the producer its own view of the case.
    return tuple(
        unit if unit.image is None else replace(unit, image=unit.image.copy())
        for unit in evidence
    )


def _copy_candidate(candidate: RepairCandidate) -> RepairCandidate:
    return replace(
        candidate,
        artifacts=tuple(
            replace(artifact, evidence=_copy_evidence(artifact.evidence))
            for artifact in candidate.artifacts
        ),
    )


def _candidate_evidence(candidate: RepairCandidate) -> tuple[ReviewEvidence, ...]:
    if candidate.notes is not None and (
        candidate.text is None
        or not candidate.notes.strip()
        or len(candidate.notes) > ACTION_MESSAGE_CONTENT_MAX_CODEPOINTS
    ):
        raise InvalidRepairCandidateError(
            "Invalid requester notes for the revised answer"
        )
    if candidate.text is None and not candidate.artifacts:
        raise FeedbackRepairError("A repair attempt must produce an answer or a file")
    try:
        SUGGESTION_ARTIFACTS_ADAPTER.validate_python(
            [artifact.key for artifact in candidate.artifacts], strict=True
        )
    except ValidationError:
        raise FeedbackRepairError("Invalid repair artifact key") from None

    units: list[ReviewEvidence] = []
    if candidate.text is not None:
        if (
            not candidate.text.strip()
            or len(candidate.text) > ACTION_MESSAGE_CONTENT_MAX_CODEPOINTS
        ):
            raise InvalidRepairCandidateError("Invalid revised answer text")
        units.append(
            ReviewEvidence(
                evidence_id=CANDIDATE_ANSWER_ID,
                role="candidate",
                locator="Copy-ready Action answer",
                text=candidate.text,
            )
        )
    if candidate.notes is not None:
        units.append(
            ReviewEvidence(
                evidence_id=CANDIDATE_NOTES_ID,
                role="candidate",
                locator="Notes for the requester only",
                text=candidate.notes,
            )
        )
    for artifact in candidate.artifacts:
        if not _SHA256.fullmatch(artifact.sha256):
            raise FeedbackRepairError("Invalid repair artifact content digest")
        for unit in artifact.evidence:
            if unit.role != "candidate":
                raise FeedbackRepairError(
                    "A repair artifact can supply only candidate evidence"
                )
            units.append(
                replace(
                    unit, locator=f"{artifact.key} @ {artifact.sha256} · {unit.locator}"
                )
            )
    return tuple(units)


def text_repair_case(
    *, original_request: str, feedback: str, baseline: str, criteria: tuple[str, ...]
) -> ActionFeedbackRepairCase:
    return ActionFeedbackRepairCase(
        original_request=original_request,
        feedback=feedback,
        criteria=tuple(
            ReviewCriterion(
                f"feedback:{index}",
                criterion,
                (
                    EvidenceRequirement("source", "text", ("source:correction",)),
                    EvidenceRequirement("baseline", "text", ("baseline:answer",)),
                    EvidenceRequirement("candidate", "text"),
                ),
            )
            for index, criterion in enumerate(criteria, start=1)
        ),
        evidence=(
            ReviewEvidence("source:request", "source", "Request", original_request),
            ReviewEvidence("source:correction", "source", "User correction", feedback),
            ReviewEvidence(
                "baseline:answer",
                "baseline",
                "Original answer",
                baseline,
            ),
        ),
    )


async def make_text_repair_candidate(
    attempt: RepairAttempt, *, send_tool_call: QualityReviewSender
) -> RepairCandidate | None:
    """Withhold or generate a complete revised answer with one native tool call."""
    config = load_config(_TEXT_PROMPT)
    if not config.system_instruction:
        raise FeedbackRepairError("Repair text system instruction is missing")
    images: dict[str, LlmFileInput] = {}
    units = []
    for unit in attempt.case.evidence:
        image_ref = None
        if unit.image is not None:
            image_ref = unit.image["ref"]
            existing = images.setdefault(image_ref, unit.image)
            if (existing["blob_ref"], existing["sha256"]) != (
                unit.image["blob_ref"],
                unit.image["sha256"],
            ):
                raise FeedbackRepairError(
                    "A repair image reference names different bytes"
                )
        units.append(
            {
                "evidence_id": unit.evidence_id,
                "role": unit.role,
                "locator": unit.locator,
                "text": unit.text,
                "image_ref": image_ref,
            }
        )
    job = {
        "original_request": attempt.case.original_request,
        "feedback": attempt.case.feedback,
        "criteria": [asdict(criterion) for criterion in attempt.case.criteria],
        "evidence": units,
        "previous_answer": (
            None
            if attempt.previous_candidate is None
            else attempt.previous_candidate.text
        ),
        "previous_notes": (
            None
            if attempt.previous_candidate is None
            else attempt.previous_candidate.notes
        ),
        "failed_findings": [asdict(finding) for finding in attempt.failed_findings],
    }
    turn = await send_tool_call(
        prompt=config.prompt.format(
            images="\n".join(f"Image {ref}" for ref in images),
            job=json.dumps(job, ensure_ascii=False),
        ),
        system_instruction=config.system_instruction,
        tools=(_TEXT_TOOL,),
        file_inputs=list(images.values()),
        stage=_TEXT_PROMPT,
    )
    if (
        len(turn.calls) != 1
        or turn.dropped_call_names
        or turn.call.name != _TEXT_TOOL.name
        or "text" not in turn.call.arguments
        or turn.call.arguments.keys() - {"text", "notes"}
    ):
        raise FeedbackRepairError("Expected one complete revised answer")
    answer = turn.call.arguments["text"]
    notes = turn.call.arguments.get("notes")
    if notes is not None and (answer is None or not isinstance(notes, str)):
        raise InvalidRepairCandidateError(
            "Invalid requester notes for the revised answer"
        )
    if answer is None:
        return None
    if not isinstance(answer, str):
        raise FeedbackRepairError("Revised answer must be text or null")
    return RepairCandidate(text=answer, notes=notes)
