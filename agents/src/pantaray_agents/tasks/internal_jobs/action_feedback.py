"""Repair and verify an Action result privately after a user correction."""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import Annotated, Literal

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
)

from pantaray_agents.agents.action_feedback.repair import (
    VerifiedRepair,
    make_text_repair_candidate,
    repair_action_feedback,
    text_repair_case,
)
from pantaray_agents.agents.action_feedback.verification import (
    QualityReviewSender,
)
from pantaray_agents.agents.core.llm_file_inputs import (
    LlmFileInput,
    tool_image_file_input,
)
from pantaray_agents.agents.core.mixins.llm_tool_use_mixin import (
    ActionTurnReply,
    LlmToolUseMixin,
)
from pantaray_agents.agents.core.mixins.llm_usage import CountingSink
from pantaray_agents.conversation.loop import ConversationRequest
from pantaray_agents.local_runtime.action_conversation.history_row_summary import (
    linked_document_paths,
)
from pantaray_agents.local_runtime.runtime.action_feedback_evidence import (
    ActionFeedbackEvidence,
    load_action_feedback_evidence_in_connection,
)
from pantaray_agents.local_runtime.runtime.action_feedback_outcome import (
    load_verified_action_feedback,
    record_verified_action_feedback_in_connection,
)
from pantaray_agents.local_runtime.runtime.action_feedback_queue import (
    ActionFeedbackJobPayload,
)
from pantaray_agents.local_runtime.runtime.action_feedback_result_storage import (
    ActionFeedbackResultFile,
    store_verified_action_feedback_result,
)
from pantaray_agents.local_runtime.runtime.db_execution_context import (
    resolve_local_runtime_db_config,
)
from pantaray_agents.local_runtime.runtime.identity import verify_current_owner
from pantaray_agents.local_runtime.runtime.job_route_identity import (
    require_current_route_identity,
)
from pantaray_agents.local_runtime.runtime.job_types import ACTION_FEEDBACK_PROCESS_KIND
from pantaray_agents.local_runtime.runtime.process_events import (
    append_process_event_in_connection,
)
from pantaray_agents.local_runtime.runtime.runtime_env import (
    read_local_runtime_db_config,
)
from pantaray_agents.local_runtime.runtime.utc_timestamps import now_utc_iso
from pantaray_agents.local_runtime.storage.migrations import MigrationError
from pantaray_agents.local_runtime.storage.migrations.connection import (
    configure_connection,
)
from pantaray_agents.local_runtime.storage.transactions import immediate_transaction
from pantaray_agents.local_runtime.tooling.action_session_temp_paths import (
    resolve_action_storage_paths,
)
from pantaray_agents.schema.agent.action_message_codec import (
    render_action_user_visible_text,
)
from pantaray_agents.tasks.internal_jobs.action_feedback_document_baseline import (
    ActionFeedbackDocumentEvidenceError,
    load_action_feedback_document_baseline,
)
from pantaray_agents.tasks.internal_jobs.action_feedback_document_revision import (
    ActionFeedbackDocumentRevision,
    revise_action_feedback_documents,
)
from pantaray_agents.tasks.internal_jobs.action_feedback_visual_reference import (
    ground_feedback_reference_hint,
    load_feedback_visual_reference,
    previously_drawn_reference_paths,
)
from pantaray_agents.utils.prompt_loader import load_config
from pantaray_llm.contracts.tool_use import LlmToolDefinition
from pantaray_llm.profiles import ACTION_EXECUTING_PROFILE_ID, SUGGESTION_PROFILE_ID

ACTION_FEEDBACK_PREPARED_EVENT = "action_feedback_prepared"
_PROMPT_NAME = "action/feedback_intake"
_TOOL_NAME = "submit_action_feedback"
_MAX_EXCERPT = 300
_MAX_DEFICIENCY = 600
_MAX_CRITERIA = 8
_MAX_CRITERION = 400
_NONCANONICAL_COMMENTARY_FILE_LINK = re.compile(
    r"pantaray-file:(?!///)/|(?<!pantaray-)(?i:file:/)|(?:\]\(|^\s*\[[^\]\n]+\]:)\s*<?/(?!/)",
    re.MULTILINE,
)


class ActionFeedbackDecisionError(ValueError):
    """The classifier response does not support a revision brief."""


@dataclass(frozen=True, slots=True)
class ActionFeedbackBrief:
    feedback_excerpt: str
    deficiency: str
    criteria: tuple[str, ...]
    reference_hint: str | None = None


class _BriefDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    reference_hint: Annotated[str, StringConstraints(max_length=1024)] | None = None
    feedback_excerpt: Annotated[str, StringConstraints(max_length=_MAX_EXCERPT)] | None
    deficiency: Annotated[str, StringConstraints(max_length=_MAX_DEFICIENCY)] | None
    criteria: (
        Annotated[
            list[Annotated[str, StringConstraints(max_length=_MAX_CRITERION)]],
            Field(max_length=_MAX_CRITERIA),
        ]
        | None
    )


class _Decision(_BriefDecision):
    kind: Literal["unrelated", "missing_visual_reference", "correction"]


class _PreparedDecision(_BriefDecision):
    feedback_step_id: str
    source_event_id: str = Field(
        validation_alias=AliasChoices("source_event_id", "prior_terminal_event_id")
    )


_TOOL = LlmToolDefinition(
    name=_TOOL_NAME,
    description=(
        "Classify a follow-up as unrelated, a correction, or a correction with "
        "a missing visual reference. Name an identifiable PDF when the revision "
        "must match a separate reference."
    ),
    parameters={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "kind": {
                "type": "string",
                "enum": ["unrelated", "missing_visual_reference", "correction"],
            },
            "reference_hint": {"type": ["string", "null"], "maxLength": 1024},
            "feedback_excerpt": {"type": ["string", "null"], "maxLength": _MAX_EXCERPT},
            "deficiency": {"type": ["string", "null"], "maxLength": _MAX_DEFICIENCY},
            "criteria": {
                "type": ["array", "null"],
                "maxItems": _MAX_CRITERIA,
                "items": {"type": "string", "maxLength": _MAX_CRITERION},
            },
        },
        "required": [
            "kind",
            "reference_hint",
            "feedback_excerpt",
            "deficiency",
            "criteria",
        ],
    },
)


class _FeedbackModel(LlmToolUseMixin):
    DEFAULT_SYSTEM_INSTRUCTION = ""

    def __init__(self, client: object, *, profile: str, user_id: str) -> None:
        self.client = client
        self.llm_config = {}
        self.LLM_INFERENCE_PROFILE_ID = profile
        self.sink = CountingSink()
        self._user_id = user_id
        self.send_tool_call: QualityReviewSender = partial(
            self._generate_llm_tool_call,
            sink=self.sink,
            before_attempt=self._verify_owner,
        )

    def _verify_owner(self) -> None:
        verify_current_owner(self._user_id)

    async def send_turn(
        self, request: ConversationRequest, reference_images: tuple[LlmFileInput, ...]
    ) -> ActionTurnReply:
        files: dict[str, LlmFileInput] = {
            image.ref: tool_image_file_input(image) for image in request.images
        }
        files.update((image["ref"], image) for image in reference_images)
        return await self._generate_llm_action_turn(
            sink=self.sink,
            prompt=request.prompt,
            tools=request.tools,
            max_parallel_tool_calls=request.max_parallel_tool_calls,
            system_instruction=request.system_instruction,
            file_inputs=[
                files[ref] for ref in dict.fromkeys(request.media_refs) if ref in files
            ],
            conversation=request.conversation or None,
            stage="action/feedback_document_revision",
            before_attempt=self._verify_owner,
        )

    async def classify(
        self, evidence: ActionFeedbackEvidence, previously_drawn: tuple[str, ...]
    ) -> ActionFeedbackBrief | None:
        config = load_config(_PROMPT_NAME)
        if not config.system_instruction:
            raise ActionFeedbackDecisionError("Action feedback instruction is missing")
        prior = evidence.prior_request
        request = render_action_user_visible_text(
            content=prior.content, supplement=prior.supplement
        )
        feedback = evidence.feedback_message.content.strip()
        turn = await self.send_tool_call(
            prompt=config.prompt.format(
                input=json.dumps(
                    {
                        "original_request": request,
                        "source_kind": evidence.source_kind,
                        "original_result": evidence.source_text,
                        "user_followup": feedback,
                        "previously_drawn_reference_paths": previously_drawn,
                    },
                    ensure_ascii=False,
                )
            ),
            tools=(_TOOL,),
            system_instruction=config.system_instruction,
            file_inputs=[],
            stage=_PROMPT_NAME,
        )
        if (
            len(turn.calls) != 1
            or turn.dropped_call_names
            or turn.call.name != _TOOL_NAME
        ):
            raise ActionFeedbackDecisionError("Expected one Action feedback decision")
        try:
            decision = _Decision.model_validate(turn.call.arguments)
        except ValidationError:
            raise ActionFeedbackDecisionError(
                "Invalid Action feedback decision"
            ) from None
        if decision.kind != "correction":
            if any(
                field is not None
                for field in (
                    decision.reference_hint,
                    decision.feedback_excerpt,
                    decision.deficiency,
                    decision.criteria,
                )
            ):
                raise ActionFeedbackDecisionError(
                    "A decision that withholds revision cannot contain a brief"
                )
            return None
        brief = _checked_brief(decision, feedback)
        if brief.reference_hint is None:
            return brief
        hint = ground_feedback_reference_hint(
            brief.reference_hint,
            user_texts=(request, feedback),
            drawn_paths=previously_drawn,
        )
        if hint is None:
            return None
        return replace(brief, reference_hint=hint)


def _checked_brief(decision: _BriefDecision, feedback: str) -> ActionFeedbackBrief:
    excerpt = (decision.feedback_excerpt or "").strip()
    deficiency = (decision.deficiency or "").strip()
    criteria = [criterion.strip() for criterion in decision.criteria or []]
    if (
        not excerpt
        or excerpt not in feedback
        or not deficiency
        or not criteria
        or any(not item for item in criteria)
        or len(set(criteria)) != len(criteria)
    ):
        raise ActionFeedbackDecisionError(
            "Correction lacks quoted evidence or clear criteria"
        )
    hint = None if decision.reference_hint is None else decision.reference_hint.strip()
    if hint == "":
        raise ActionFeedbackDecisionError(
            "The visual reference cannot have an empty name"
        )
    return ActionFeedbackBrief(excerpt, deficiency, tuple(criteria), hint)


def _load_prepared(
    connection: sqlite3.Connection,
    payload: ActionFeedbackJobPayload,
    evidence: ActionFeedbackEvidence,
) -> ActionFeedbackBrief | None:
    row = connection.execute(
        """
        SELECT payload_json FROM process_events
        WHERE process_id = ? AND event_name = ?
        ORDER BY event_seq LIMIT 1
        """,
        (payload["process_id"], ACTION_FEEDBACK_PREPARED_EVENT),
    ).fetchone()
    if row is None:
        return None
    try:
        prepared = _PreparedDecision.model_validate_json(row[0])
    except ValidationError:
        raise ActionFeedbackDecisionError("Invalid prepared Action feedback") from None
    if (
        prepared.feedback_step_id != evidence.feedback_step_id
        or prepared.source_event_id != evidence.source_event_id
    ):
        raise ActionFeedbackDecisionError("Prepared Action feedback source changed")
    return _checked_brief(prepared, evidence.feedback_message.content)


async def _prepare_brief(
    *,
    db_path: Path,
    busy_timeout_ms: int,
    payload: ActionFeedbackJobPayload,
    evidence: ActionFeedbackEvidence,
    judge: _FeedbackModel,
    previously_drawn: tuple[str, ...],
) -> ActionFeedbackBrief | None:
    brief = await judge.classify(evidence, previously_drawn)
    if brief is None:
        return None
    await require_current_route_identity()
    verify_current_owner(payload["user_id"])
    with closing(sqlite3.connect(db_path)) as connection:
        configure_connection(connection, busy_timeout_ms)
        with immediate_transaction(connection):
            process = connection.execute(
                """
                SELECT 1 FROM processes AS process
                JOIN jobs AS job ON job.job_id = process.current_job_id
                WHERE process.process_id = ? AND job.job_id = ?
                  AND process.user_id = ? AND process.action_id = ?
                  AND process.kind = ? AND process.status = 'running'
                  AND job.status = 'running' AND job.cancel_requested_at IS NULL
                """,
                (
                    payload["process_id"],
                    payload["job_id"],
                    payload["user_id"],
                    payload["action_id"],
                    ACTION_FEEDBACK_PROCESS_KIND,
                ),
            ).fetchone()
            if process is None:
                raise MigrationError("Action feedback process is no longer current")
            prepared = _load_prepared(connection, payload, evidence)
            if prepared is not None:
                return prepared
            append_process_event_in_connection(
                connection=connection,
                process_id=payload["process_id"],
                event_name=ACTION_FEEDBACK_PREPARED_EVENT,
                payload={
                    "feedback_step_id": evidence.feedback_step_id,
                    "source_event_id": evidence.source_event_id,
                    "feedback_excerpt": brief.feedback_excerpt,
                    **(
                        {"reference_hint": brief.reference_hint}
                        if brief.reference_hint is not None
                        else {}
                    ),
                    "deficiency": brief.deficiency,
                    "criteria": list(brief.criteria),
                },
                created_at=now_utc_iso(),
            )
    return brief


async def _run(payload: ActionFeedbackJobPayload) -> None:
    from pantaray_agents.dependencies import get_llm_client

    db_path, busy_timeout_ms = resolve_local_runtime_db_config(
        fallback=read_local_runtime_db_config
    )
    user_id = payload["user_id"]
    with closing(sqlite3.connect(db_path)) as connection:
        connection.row_factory = sqlite3.Row
        configure_connection(connection, busy_timeout_ms)
        connection.execute("BEGIN")
        existing = load_verified_action_feedback(
            connection, user_id=user_id, process_id=payload["process_id"]
        )
        evidence = load_action_feedback_evidence_in_connection(
            connection=connection,
            user_id=user_id,
            action_id=payload["action_id"],
            feedback_step_id=payload["feedback_step_id"],
        )
        if existing is not None:
            if evidence is None or (
                existing.feedback_step_id,
                existing.source_event_id,
            ) != (evidence.feedback_step_id, evidence.source_event_id):
                raise ActionFeedbackDecisionError(
                    "Verified Action feedback source changed"
                )
            return
        if evidence is None:
            return
        brief = _load_prepared(connection, payload, evidence)

    prior, correction = evidence.prior_request, evidence.feedback_message
    # An attachment whose bytes the judge cannot see cannot support a verdict.
    if correction.files or correction.images or correction.suggestion_files:
        return
    if (
        evidence.source_kind == "commentary"
        and _NONCANONICAL_COMMENTARY_FILE_LINK.search(evidence.source_text)
    ):
        return
    documents = linked_document_paths((evidence.source_text,))
    if not documents and (
        prior.files
        or prior.images
        or prior.suggestion_files
        or "pantaray-file:///" in evidence.source_text
    ):
        return

    await require_current_route_identity()
    verify_current_owner(user_id)
    load_baseline = partial(
        load_action_feedback_document_baseline,
        evidence=evidence,
        user_id=user_id,
        db_path=db_path,
        busy_timeout_ms=busy_timeout_ms,
    )
    baseline = None
    if documents and evidence.source_kind == "commentary":
        try:
            baseline = await asyncio.to_thread(load_baseline)
        except ActionFeedbackDocumentEvidenceError:
            return

    client = get_llm_client()
    judge = _FeedbackModel(client, profile=SUGGESTION_PROFILE_ID, user_id=user_id)
    if brief is None:
        previously_drawn = (
            await asyncio.to_thread(
                previously_drawn_reference_paths,
                db_path=db_path,
                busy_timeout_ms=busy_timeout_ms,
                user_id=user_id,
                action_id=evidence.action_id,
                feedback_step_id=evidence.feedback_step_id,
            )
            if documents
            else ()
        )
        brief = await _prepare_brief(
            db_path=db_path,
            busy_timeout_ms=busy_timeout_ms,
            payload=payload,
            evidence=evidence,
            judge=judge,
            previously_drawn=previously_drawn,
        )
    if brief is None or (brief.reference_hint is not None and not documents):
        return

    maker = _FeedbackModel(client, profile=ACTION_EXECUTING_PROFILE_ID, user_id=user_id)
    files: tuple[ActionFeedbackResultFile, ...] = ()
    if documents:
        try:
            if baseline is None:
                baseline = await asyncio.to_thread(load_baseline)
            reference = (
                None
                if brief.reference_hint is None
                else await asyncio.to_thread(
                    load_feedback_visual_reference,
                    db_path=db_path,
                    busy_timeout_ms=busy_timeout_ms,
                    user_id=user_id,
                    action_id=evidence.action_id,
                    hint=brief.reference_hint,
                )
            )
            result = await revise_action_feedback_documents(
                evidence=evidence,
                brief=brief,
                baseline=baseline,
                reference=reference,
                payload=payload,
                db_path=db_path,
                busy_timeout_ms=busy_timeout_ms,
                send=maker.send_turn,
                usage=lambda: maker.sink.delta,
                send_tool_call=judge.send_tool_call,
            )
        except ActionFeedbackDocumentEvidenceError:
            return
        if not isinstance(result, ActionFeedbackDocumentRevision):
            return
        repair = result.repair
        files = tuple(
            ActionFeedbackResultFile(file.key, file.content) for file in result.files
        )
    else:
        text_result = await repair_action_feedback(
            text_repair_case(
                original_request=render_action_user_visible_text(
                    content=prior.content, supplement=prior.supplement
                ),
                feedback=render_action_user_visible_text(
                    content=correction.content, supplement=correction.supplement
                ),
                baseline=evidence.source_text,
                criteria=brief.criteria,
            ),
            make_candidate=partial(
                make_text_repair_candidate,
                send_tool_call=maker.send_tool_call,
            ),
            send_tool_call=judge.send_tool_call,
        )
        if not isinstance(text_result, VerifiedRepair):
            return
        repair = text_result

    await require_current_route_identity()
    verify_current_owner(user_id)
    storage = resolve_action_storage_paths(
        db_path=db_path, user_id=user_id, action_id=payload["action_id"]
    )
    result_sha256 = await asyncio.to_thread(
        store_verified_action_feedback_result,
        storage=storage,
        process_id=payload["process_id"],
        repair=repair,
        files=files,
    )
    await require_current_route_identity()
    verify_current_owner(user_id)
    with closing(sqlite3.connect(db_path)) as connection:
        connection.row_factory = sqlite3.Row
        configure_connection(connection, busy_timeout_ms)
        with immediate_transaction(connection):
            record_verified_action_feedback_in_connection(
                connection=connection,
                payload=payload,
                repair=repair,
                criteria=repair.criteria,
                feedback_excerpt=brief.feedback_excerpt,
                source_event_id=evidence.source_event_id,
                result_sha256=result_sha256,
                created_at=now_utc_iso(),
            )


def run_action_feedback_job(payload: ActionFeedbackJobPayload) -> None:
    asyncio.run(_run(payload))
