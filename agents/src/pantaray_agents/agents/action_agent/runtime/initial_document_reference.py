"""Identify a visually grounded PDF and adjudicate scoped reference exemptions."""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from pantaray_agents.agents.action_feedback.verification import (
    EvidenceRequirement,
    QualityReviewRequest,
    QualityReviewSender,
    ReviewCriterion,
    ReviewEvidence,
    review_artifact_quality,
)

_REFERENCE = re.compile(
    r"template|reference|existing deck|look like|brand|参照|見本|雛形|ひな形|既存|汎用資料|標準資料",
    re.I,
)
_STYLE = re.compile(
    r"match|same style|design|style|look|layout|合わせ|見た目|デザイン|配色|書式|踏襲|トンマナ",
    re.I,
)
_VERSION = re.compile(r"(?<![a-z0-9])v\d+(?:\.\d+)+(?!\d|\.\d)", re.I)


def requires_visual_reference(text: str) -> bool:
    return bool(
        (_REFERENCE.search(text) or ".pdf" in text.casefold()) and _STYLE.search(text)
    )


def select_rendered_reference(request: str, paths: tuple[str, ...]) -> str | None:
    """Match an authorized render to the reference named in the instruction."""
    text = unicodedata.normalize("NFC", request).casefold()
    if not requires_visual_reference(text):
        return None
    versions = set(_VERSION.findall(text))
    matching = tuple(
        path
        for path in paths
        if not versions
        or versions.intersection(_VERSION.findall(Path(path).name.casefold()))
    )
    named = tuple(
        path
        for path in matching
        if unicodedata.normalize("NFC", Path(path).name).casefold() in text
    )
    candidates = named if ".pdf" in text else (named or matching)
    if len(candidates) == 1:
        return candidates[0]
    if not candidates or versions or not re.search(r"\blatest\b|最新", text):
        return None

    ranked: list[tuple[tuple[int, ...], str]] = []
    family: set[tuple[Path, str]] = set()
    for path in candidates:
        name = Path(path)
        version = _VERSION.search(name.stem.casefold())
        if version is None:
            return None
        family.add((name.parent, _VERSION.sub("", name.stem.casefold())))
        ranked.append((tuple(map(int, version.group()[1:].split("."))), path))
    if len(family) != 1 or len({version for version, _ in ranked}) != len(ranked):
        return None
    return max(ranked)[1]


async def project_reference_required(
    request: ReviewEvidence,
    standing: ReviewEvidence,
    answer: str,
    *,
    send_tool_call: QualityReviewSender,
) -> bool:
    reply = ReviewEvidence("reply", "candidate", "Exact reply", text=answer)
    criterion = ReviewCriterion(
        "reference-exemption",
        "Pass only if the latest user request explicitly overrides the reference style, "
        "or the project instruction explicitly applies to a different type of deliverable "
        "than the one requested. Cite the exact override or scope wording. Silence about "
        "the reference and the author's claims do not exempt this deliverable.",
        (
            EvidenceRequirement(
                "source", "text", (request.evidence_id, standing.evidence_id)
            ),
            EvidenceRequirement("candidate", "text", (reply.evidence_id,)),
        ),
    )
    return not (
        await review_artifact_quality(
            QualityReviewRequest((criterion,), (request, standing, reply)),
            send_tool_call=send_tool_call,
        )
    ).passed
