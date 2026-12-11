"""Review a snapshot of the exact text files available for Ready."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from pantaray_agents.agents.action_feedback.verification import (
    EvidenceRequirement,
    QualityReviewError,
    QualityReviewRequest,
    QualityReviewSender,
    ReviewCriterion,
    ReviewEvidence,
    review_artifact_quality,
)
from pantaray_agents.local_runtime.runtime.job_route_identity import (
    require_current_route_identity,
)
from pantaray_agents.local_runtime.runtime.runtime_env import (
    read_local_runtime_db_config,
)
from pantaray_agents.local_runtime.tooling.action_session_temp_paths import (
    resolve_suggestion_artifacts_root,
)
from pantaray_agents.schema.agent.suggestion import (
    SuggestionAgentRequest,
    SuggestionAgentResponse,
)
from pantaray_agents.schema.agent.suggestion_ready import VerifiedSuggestionFile
from pantaray_agents.tools.contract import BrokerPolicyError
from pantaray_agents.tools.files.workspace_descriptor_access import (
    WorkspacePathMissingError,
    open_workspace_file_descriptor,
)

logger = logging.getLogger(__name__)
# Keep an entire text artifact in the review request. Raise the limit only
# after measuring reviewer recall on files larger than 16 KiB.
_MAX_REVIEW_BYTES = 16 * 1024


def _snapshot(folder: Path, relative_path: str) -> bytes:
    descriptor = open_workspace_file_descriptor(
        root_path=folder, relative_path=relative_path
    )
    with os.fdopen(descriptor, "rb") as opened:
        return opened.read(_MAX_REVIEW_BYTES + 1)


async def review_suggestion_file(
    response: SuggestionAgentResponse,
    *,
    request: SuggestionAgentRequest,
    send_tool_call: QualityReviewSender,
) -> VerifiedSuggestionFile | None:
    if len(response.artifacts) != 1:
        return None
    (relative_path,) = response.artifacts
    filename = Path(relative_path).name
    if Path(filename).suffix.casefold() not in {".txt", ".md"}:
        return None
    db_path, _ = read_local_runtime_db_config()
    folder = resolve_suggestion_artifacts_root(
        db_path=db_path,
        user_id=response.user_id,
        suggestion_id=response.suggestion_id,
    )
    try:
        payload = await asyncio.to_thread(_snapshot, folder, relative_path)
        if not 1 <= len(payload) <= _MAX_REVIEW_BYTES:
            return None
        draft = payload.decode("utf-8")
    except (BrokerPolicyError, WorkspacePathMissingError, OSError, UnicodeDecodeError):
        logger.info("Ready text artifact is unavailable for review")
        return None
    if not draft.strip():
        return None
    context = f"{request.short_term_insight}\n\n{request.reconsideration_reason}"
    source = EvidenceRequirement("source", "text", ("insight",))
    candidate = EvidenceRequirement("candidate", "text", ("file",))
    try:
        verdict = await review_artifact_quality(
            QualityReviewRequest(
                criteria=(
                    ReviewCriterion(
                        "completion",
                        "The artifact itself completes the useful draft indicated by the evidence. "
                        "It is usable as written and contains no placeholders, generic next steps or promises to do the work.",
                        (source, candidate),
                    ),
                    ReviewCriterion(
                        "fidelity",
                        "The artifact reflects the supplied facts, names, dates, constraints and language. "
                        "It makes no unsupported commitments or claims that anything was sent or approved.",
                        (source, candidate),
                    ),
                ),
                evidence=(
                    ReviewEvidence(
                        "insight", "source", "Current local context", text=context
                    ),
                    ReviewEvidence("file", "candidate", filename, text=draft),
                ),
            ),
            send_tool_call=send_tool_call,
        )
    except QualityReviewError:
        logger.info("Ready review could not be validated")
        return None
    await require_current_route_identity()
    logger.info(
        "Ready review completed: passed=%s criteria=%d",
        verdict.passed,
        len(verdict.findings),
    )
    if not verdict.passed:
        return None
    return VerifiedSuggestionFile(filename=filename, content=payload)
