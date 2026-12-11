"""Review a candidate against criteria supplied before the judge sees it."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from typing import Final, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from pantaray_agents.agents.core.llm_file_inputs import LlmFileInput
from pantaray_agents.agents.core.mixins.llm_tool_use_mixin import LlmToolCallTurn
from pantaray_agents.utils.prompt_loader import load_config
from pantaray_llm.contracts.tool_use import LlmToolDefinition

type EvidenceRole = Literal["source", "baseline", "candidate"]
type EvidenceModality = Literal["text", "visual"]
type FindingStatus = Literal["pass", "fail", "missing_evidence"]

_PROMPT_NAME = "action/feedback_verification"
_TOOL_NAME = "submit_quality_review"
_MAX_REASON_LENGTH = 1200
_MAX_QUOTE_LENGTH = 4000
# Design limit: eight distinct images per judge call, across all documents.
# Revisit if a supported criterion needs more than eight inseparable images.
_MAX_REVIEW_IMAGES: Final = 8


@dataclass(frozen=True, slots=True)
class EvidenceRequirement:
    role: EvidenceRole
    modality: EvidenceModality
    # Empty means any unit with this role and modality.
    required_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ReviewCriterion:
    criterion_id: str
    description: str
    requires: tuple[EvidenceRequirement, ...]


@dataclass(frozen=True, slots=True)
class ReviewEvidence:
    """One exact unit of evidence, such as page 4 of a frozen candidate PDF.

    The caller owns the bytes and attaches only rendered images kept available
    through the judge call. Text is the content of this unit, not an agent's
    account of it. A locator gives readers a way to check the resulting review.
    """

    evidence_id: str
    role: EvidenceRole
    locator: str
    text: str | None = None
    image: LlmFileInput | None = None


@dataclass(frozen=True, slots=True)
class QualityReviewRequest:
    criteria: tuple[ReviewCriterion, ...]
    evidence: tuple[ReviewEvidence, ...]


class ReviewCitation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    evidence_id: str
    modality: EvidenceModality
    quote: str | None = Field(max_length=_MAX_QUOTE_LENGTH)


class CriterionFinding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    criterion_id: str
    status: FindingStatus
    reason: str = Field(min_length=1, max_length=_MAX_REASON_LENGTH)
    citations: tuple[ReviewCitation, ...]


class _SubmittedReview(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    findings: tuple[CriterionFinding, ...]


@dataclass(frozen=True, slots=True)
class QualityReview:
    findings: tuple[CriterionFinding, ...]

    @property
    def passed(self) -> bool:
        return bool(self.findings) and all(
            finding.status == "pass" for finding in self.findings
        )


class QualityReviewError(ValueError):
    """The request or model's findings cannot support a quality verdict."""


class QualityReviewSender(Protocol):
    async def __call__(
        self,
        *,
        prompt: str,
        system_instruction: str,
        tools: tuple[LlmToolDefinition, ...],
        file_inputs: list[LlmFileInput],
        stage: str,
    ) -> LlmToolCallTurn:
        """Send one stateless tool call with all of its supplied images."""
        ...


@dataclass(frozen=True, slots=True)
class _ReviewBatch:
    criteria: Mapping[str, ReviewCriterion]
    evidence: Mapping[str, ReviewEvidence]
    images: Mapping[str, LlmFileInput]


async def review_artifact_quality(
    request: QualityReviewRequest,
    *,
    send_tool_call: QualityReviewSender,
) -> QualityReview:
    """Review every criterion with its evidence in an independent judge context.

    A passed review satisfies the supplied criteria on the supplied evidence.
    It does not express the user's acceptance. Provider or validation errors
    propagate so a caller cannot mistake an unavailable review for a pass.
    """

    batches = _review_batches(_index_request(request))
    config = load_config(_PROMPT_NAME)
    system_instruction = config.system_instruction
    if not system_instruction:
        raise QualityReviewError("Quality review system instruction is missing")

    findings: list[CriterionFinding] = []
    for batch in batches:
        try:
            reviewed = await _review_batch(
                batch,
                prompt_template=config.prompt,
                system_instruction=system_instruction,
                send_tool_call=send_tool_call,
            )
        except QualityReviewError as error:
            reviewed = await _review_batch(
                batch,
                prompt_template=config.prompt,
                system_instruction=system_instruction
                + (
                    f"\nThe previous review could not be validated: {error}. "
                    "Resubmit the entire batch. Use every required evidence ID and "
                    "quote only exact text. Use missing_evidence when evidence is insufficient."
                ),
                send_tool_call=send_tool_call,
            )
        findings.extend(reviewed)
    return QualityReview(findings=tuple(findings))


async def _review_batch(
    batch: _ReviewBatch,
    *,
    prompt_template: str,
    system_instruction: str,
    send_tool_call: QualityReviewSender,
) -> tuple[CriterionFinding, ...]:
    # Place the known image refs before the JSON containing untrusted document
    # text, so the sender's media interleaving finds the intended position.
    image_input_lines = "\n".join(f"Image {ref}" for ref in batch.images)
    evidence_json = json.dumps(
        {
            "criteria": [asdict(criterion) for criterion in batch.criteria.values()],
            "evidence": [
                {
                    "evidence_id": unit.evidence_id,
                    "role": unit.role,
                    "locator": unit.locator,
                    "text": unit.text,
                    "image_ref": None if unit.image is None else unit.image["ref"],
                }
                for unit in batch.evidence.values()
            ],
        },
        ensure_ascii=False,
    )
    turn = await send_tool_call(
        prompt=prompt_template.format(images=image_input_lines, evidence=evidence_json),
        system_instruction=system_instruction,
        tools=(_review_tool(),),
        file_inputs=list(batch.images.values()),
        stage=_PROMPT_NAME,
    )
    if len(turn.calls) != 1 or turn.dropped_call_names or turn.call.name != _TOOL_NAME:
        raise QualityReviewError("Expected one complete quality review submission")
    try:
        submitted = _SubmittedReview.model_validate_json(
            json.dumps(turn.call.arguments)
        )
    except ValidationError:
        raise QualityReviewError(
            "Quality review submission has an invalid shape"
        ) from None
    return _verify_findings(
        submitted.findings, criteria=batch.criteria, evidence=batch.evidence
    )


def _review_batches(full: _ReviewBatch) -> tuple[_ReviewBatch, ...]:
    if len(full.images) <= _MAX_REVIEW_IMAGES:
        return (full,)

    batches: list[_ReviewBatch] = []
    criteria: dict[str, ReviewCriterion] = {}
    visual_unit_ids: set[str] = set()
    image_refs: set[str] = set()
    for criterion in full.criteria.values():
        selected = _select_criterion_images(criterion, full.evidence)
        criterion_refs = set(selected.values())
        if len(criterion_refs) > _MAX_REVIEW_IMAGES:
            raise QualityReviewError(
                f"Criterion {criterion.criterion_id!r} needs {len(criterion_refs)} "
                f"distinct images, beyond one review's limit of {_MAX_REVIEW_IMAGES}"
            )
        if len(image_refs | criterion_refs) > _MAX_REVIEW_IMAGES:
            batches.append(_review_subset(full, criteria, visual_unit_ids))
            criteria, visual_unit_ids, image_refs = {}, set(), set()
        criteria[criterion.criterion_id] = criterion
        visual_unit_ids.update(selected)
        image_refs.update(criterion_refs)

    batches.append(_review_subset(full, criteria, visual_unit_ids))
    return tuple(batches)


def _select_criterion_images(
    criterion: ReviewCriterion, evidence: Mapping[str, ReviewEvidence]
) -> dict[str, str]:
    targets: dict[EvidenceRole, set[str]] = {}
    for requirement in criterion.requires:
        if requirement.modality == "visual":
            targets.setdefault(requirement.role, set()).update(requirement.required_ids)

    # A named image already satisfies an any-image requirement for the same role.
    return {
        unit.evidence_id: unit.image["ref"]
        for unit in evidence.values()
        if unit.image is not None
        and unit.role in targets
        and (not targets[unit.role] or unit.evidence_id in targets[unit.role])
    }


def _review_subset(
    full: _ReviewBatch,
    criteria: Mapping[str, ReviewCriterion],
    visual_unit_ids: set[str],
) -> _ReviewBatch:
    evidence: dict[str, ReviewEvidence] = {}
    images: dict[str, LlmFileInput] = {}
    for evidence_id, unit in full.evidence.items():
        if unit.image is not None and evidence_id in visual_unit_ids:
            ref = unit.image["ref"]
            images[ref] = full.images[ref]
            evidence[evidence_id] = unit
        elif unit.text:
            evidence[evidence_id] = replace(unit, image=None)
    return _ReviewBatch(criteria=criteria, evidence=evidence, images=images)


def _index_request(request: QualityReviewRequest) -> _ReviewBatch:
    criteria = {criterion.criterion_id: criterion for criterion in request.criteria}
    if not criteria or len(criteria) != len(request.criteria):
        raise QualityReviewError("Quality review requires distinct acceptance criteria")
    for criterion in criteria.values():
        if not criterion.criterion_id.strip() or not criterion.description.strip():
            raise QualityReviewError(
                "An acceptance criterion is missing its identity or text"
            )
        if not any(
            requirement.role == "candidate" for requirement in criterion.requires
        ):
            raise QualityReviewError("Every criterion must require candidate evidence")

    evidence: dict[str, ReviewEvidence] = {}
    images: dict[str, LlmFileInput] = {}
    for unit in request.evidence:
        if not unit.evidence_id.strip() or unit.evidence_id in evidence:
            raise QualityReviewError("Review evidence must have distinct identities")
        if not unit.locator.strip() or not (unit.text or unit.image):
            raise QualityReviewError(
                "Review evidence is missing its locator or content"
            )
        evidence[unit.evidence_id] = unit
        if unit.image is None:
            continue
        image = unit.image.copy()
        if not image["mime_type"].startswith("image/"):
            raise QualityReviewError("Visual review evidence requires a rendered image")
        # Identical page bytes can appear in both versions. The attachment is
        # content-addressed, so send it once and let both units name it.
        existing = images.setdefault(image["ref"], image)
        if (existing["blob_ref"], existing["sha256"]) != (
            image["blob_ref"],
            image["sha256"],
        ):
            raise QualityReviewError("A review image reference names different bytes")
    return _ReviewBatch(criteria=criteria, evidence=evidence, images=images)


def _verify_findings(
    findings: tuple[CriterionFinding, ...],
    *,
    criteria: Mapping[str, ReviewCriterion],
    evidence: Mapping[str, ReviewEvidence],
) -> tuple[CriterionFinding, ...]:
    by_id = {finding.criterion_id: finding for finding in findings}
    if len(by_id) != len(findings) or by_id.keys() != criteria.keys():
        raise QualityReviewError(
            "Quality review must address every supplied criterion once"
        )

    for finding in findings:
        if not finding.reason.strip():
            raise QualityReviewError("A quality review finding is missing its reason")
        cited: dict[tuple[EvidenceRole, EvidenceModality], set[str]] = {}
        for citation in finding.citations:
            role = _verify_citation(citation, evidence=evidence)
            cited.setdefault((role, citation.modality), set()).add(citation.evidence_id)
        if finding.status != "pass":
            continue
        for requirement in criteria[finding.criterion_id].requires:
            units = cited.get((requirement.role, requirement.modality))
            if not units or not units.issuperset(requirement.required_ids):
                raise QualityReviewError(
                    "A passing finding is missing its required evidence"
                )
    return tuple(by_id[key] for key in criteria)


def _verify_citation(
    citation: ReviewCitation,
    *,
    evidence: Mapping[str, ReviewEvidence],
) -> EvidenceRole:
    unit = evidence.get(citation.evidence_id)
    if unit is None:
        raise QualityReviewError("Quality review cited unknown evidence")
    if citation.modality == "visual":
        if unit.image is None or citation.quote is not None:
            raise QualityReviewError(
                "Visual citation must name an attached rendered image"
            )
    else:
        quote = "".join((citation.quote or "").split())
        if not quote or quote not in "".join((unit.text or "").split()):
            raise QualityReviewError(
                "Text citation does not appear in the cited evidence"
            )
    return unit.role


def _review_tool() -> LlmToolDefinition:
    return LlmToolDefinition(
        name=_TOOL_NAME,
        description="Submit an independent finding for each supplied criterion.",
        parameters={
            "type": "object",
            "properties": {
                "findings": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "criterion_id": {"type": "string"},
                            "status": {
                                "type": "string",
                                "enum": ["pass", "fail", "missing_evidence"],
                            },
                            "reason": {
                                "type": "string",
                                "minLength": 1,
                                "maxLength": _MAX_REASON_LENGTH,
                            },
                            "citations": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "evidence_id": {"type": "string"},
                                        "modality": {
                                            "type": "string",
                                            "enum": ["text", "visual"],
                                        },
                                        "quote": {
                                            "type": ["string", "null"],
                                            "maxLength": _MAX_QUOTE_LENGTH,
                                        },
                                    },
                                    "required": ["evidence_id", "modality", "quote"],
                                    "additionalProperties": False,
                                },
                            },
                        },
                        "required": ["criterion_id", "status", "reason", "citations"],
                        "additionalProperties": False,
                    },
                }
            },
            "required": ["findings"],
            "additionalProperties": False,
        },
    )


__all__ = [
    "CriterionFinding",
    "EvidenceModality",
    "EvidenceRequirement",
    "EvidenceRole",
    "FindingStatus",
    "QualityReview",
    "QualityReviewError",
    "QualityReviewRequest",
    "QualityReviewSender",
    "ReviewCitation",
    "ReviewCriterion",
    "ReviewEvidence",
    "review_artifact_quality",
]
