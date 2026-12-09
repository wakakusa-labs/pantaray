"""Prepare a private revision brief from an Action user's correction."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from pantaray_agents.agents.core.mixins.llm_tool_use_mixin import LlmToolUseMixin
from pantaray_agents.agents.core.mixins.llm_usage import CountingSink
from pantaray_agents.local_runtime.runtime.action_feedback_evidence import (
    ActionFeedbackEvidence,
    load_action_feedback_evidence_in_connection,
)
from pantaray_agents.local_runtime.runtime.action_feedback_queue import (
    ActionFeedbackJobPayload,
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
from pantaray_agents.utils.prompt_loader import load_config
from pantaray_llm.contracts.tool_use import LlmToolDefinition
from pantaray_llm.profiles import SUGGESTION_PROFILE_ID

ACTION_FEEDBACK_PREPARED_EVENT = "action_feedback_prepared"
_PROMPT_NAME = "action/feedback_intake"
_TOOL_NAME = "submit_action_feedback"
_MAX_EXCERPT = 300
_MAX_DEFICIENCY = 600
_MAX_CRITERIA = 8
_MAX_CRITERION = 400


class ActionFeedbackDecisionError(ValueError):
    """The classifier response does not support a revision brief."""


@dataclass(frozen=True, slots=True)
class ActionFeedbackBrief:
    feedback_excerpt: str
    deficiency: str
    criteria: tuple[str, ...]


class _Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    kind: Literal["unrelated", "correction"]
    feedback_excerpt: Annotated[str, StringConstraints(max_length=_MAX_EXCERPT)] | None
    deficiency: Annotated[str, StringConstraints(max_length=_MAX_DEFICIENCY)] | None
    criteria: (
        Annotated[
            list[Annotated[str, StringConstraints(max_length=_MAX_CRITERION)]],
            Field(max_length=_MAX_CRITERIA),
        ]
        | None
    )


_TOOL = LlmToolDefinition(
    name=_TOOL_NAME,
    description="Classify whether the follow-up corrects the preceding Action result.",
    parameters={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "kind": {"type": "string", "enum": ["unrelated", "correction"]},
            "feedback_excerpt": {"type": ["string", "null"], "maxLength": _MAX_EXCERPT},
            "deficiency": {"type": ["string", "null"], "maxLength": _MAX_DEFICIENCY},
            "criteria": {
                "type": ["array", "null"],
                "maxItems": _MAX_CRITERIA,
                "items": {"type": "string", "maxLength": _MAX_CRITERION},
            },
        },
        "required": ["kind", "feedback_excerpt", "deficiency", "criteria"],
    },
)


class _FeedbackClassifier(LlmToolUseMixin):
    LLM_INFERENCE_PROFILE_ID = SUGGESTION_PROFILE_ID
    DEFAULT_SYSTEM_INSTRUCTION = ""

    def __init__(self, client: object) -> None:
        self.client = client
        self.llm_config = {}

    async def classify(
        self, evidence: ActionFeedbackEvidence
    ) -> ActionFeedbackBrief | None:
        config = load_config(_PROMPT_NAME)
        if not config.system_instruction:
            raise ActionFeedbackDecisionError("Action feedback instruction is missing")
        feedback = evidence.feedback_message.content.strip()
        turn = await self._generate_llm_tool_call(
            sink=CountingSink(),
            prompt=config.prompt.format(
                input=json.dumps(
                    {
                        "original_request": evidence.prior_request.content,
                        "original_result": evidence.prior_final_output,
                        "user_followup": feedback,
                    },
                    ensure_ascii=False,
                )
            ),
            tools=(_TOOL,),
            system_instruction=config.system_instruction,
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
        return _check_decision(decision, feedback)


def _check_decision(decision: _Decision, feedback: str) -> ActionFeedbackBrief | None:
    if decision.kind == "unrelated":
        if any(
            field is not None
            for field in (
                decision.feedback_excerpt,
                decision.deficiency,
                decision.criteria,
            )
        ):
            raise ActionFeedbackDecisionError("Unrelated feedback has a revision brief")
        return None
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
    return ActionFeedbackBrief(excerpt, deficiency, tuple(criteria))


def _already_prepared(
    connection: sqlite3.Connection, payload: ActionFeedbackJobPayload
) -> bool:
    return (
        connection.execute(
            "SELECT 1 FROM process_events WHERE process_id = ? AND event_name = ? LIMIT 1",
            (payload["process_id"], ACTION_FEEDBACK_PREPARED_EVENT),
        ).fetchone()
        is not None
    )


async def _run(payload: ActionFeedbackJobPayload) -> None:
    from pantaray_agents.dependencies import get_llm_client

    db_path, busy_timeout_ms = resolve_local_runtime_db_config(
        fallback=read_local_runtime_db_config
    )
    with closing(sqlite3.connect(db_path)) as connection:
        connection.row_factory = sqlite3.Row
        configure_connection(connection, busy_timeout_ms)
        connection.execute("BEGIN")
        if _already_prepared(connection, payload):
            return
        evidence = load_action_feedback_evidence_in_connection(
            connection=connection,
            user_id=payload["user_id"],
            action_id=payload["action_id"],
            feedback_step_id=payload["feedback_step_id"],
        )
    if evidence is None:
        return
    decision = await _FeedbackClassifier(get_llm_client()).classify(evidence)
    if decision is None:
        return

    await require_current_route_identity()
    verify_current_owner(payload["user_id"])
    with closing(sqlite3.connect(db_path)) as connection:
        configure_connection(connection, busy_timeout_ms)
        with immediate_transaction(connection):
            process = connection.execute(
                """
                SELECT 1 FROM processes
                WHERE process_id = ? AND current_job_id = ? AND user_id = ?
                  AND action_id = ? AND kind = ? AND status = 'running'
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
            if _already_prepared(connection, payload):
                return
            append_process_event_in_connection(
                connection=connection,
                process_id=payload["process_id"],
                event_name=ACTION_FEEDBACK_PREPARED_EVENT,
                payload={
                    "feedback_step_id": evidence.feedback_step_id,
                    "prior_terminal_event_id": evidence.prior_terminal_event_id,
                    "feedback_excerpt": decision.feedback_excerpt,
                    "deficiency": decision.deficiency,
                    "criteria": list(decision.criteria),
                },
                created_at=now_utc_iso(),
            )


def run_action_feedback_job(payload: ActionFeedbackJobPayload) -> None:
    asyncio.run(_run(payload))
