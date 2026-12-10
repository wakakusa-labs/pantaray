"""Supervisor final-answer submit tool runtime."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from pantaray_agents.agents.action_agent.runtime.handlers.tool_args import ToolArgs
from pantaray_agents.agents.action_agent.runtime.handlers.tool_runtime.draft_final_answer import (
    store_final_answer_draft,
)
from pantaray_agents.agents.action_agent.runtime.handlers.tool_runtime.shared import (
    ToolExecutionActor,
    ToolValidationError,
    UnprojectedToolExecutionResult,
)
from pantaray_agents.agents.action_agent.runtime.initial_document_review import (
    review_initial_documents,
)
from pantaray_agents.agents.action_agent.runtime.state import set_status_with_updated_at
from pantaray_agents.agents.action_agent.runtime.state.types import ActionAgentState
from pantaray_agents.agents.action_agent.services.token_accounting_service import (
    StateTokenSink,
)
from pantaray_agents.agents.action_agent.tools import (
    DRAFT_FINAL_ANSWER_TOOL_ID,
    SUBMIT_FINAL_ANSWER_TOOL_ID,
    ToolDefinition,
)
from pantaray_agents.agents.action_feedback.verification import QualityReviewSender
from pantaray_agents.agents.core.llm_file_inputs import LlmFileInput
from pantaray_agents.agents.core.mixins.llm_tool_use_mixin import LlmToolCallTurn
from pantaray_agents.local_runtime.memory_catalog.checkpoint import (
    deserialize_memory_draft,
)
from pantaray_agents.local_runtime.memory_catalog.errors import (
    MemoryLinkValidationError,
)
from pantaray_agents.local_runtime.runtime.action_document_review_receipt import (
    record_action_document_review,
)
from pantaray_agents.local_runtime.runtime.action_final_gate import (
    ActionFinalizationBlockers,
    ActionFinalizationRequest,
    read_action_finalization_blockers,
)
from pantaray_agents.local_runtime.runtime.bootstrap import read_local_runtime_db_config
from pantaray_agents.local_runtime.runtime.job_route_identity import (
    require_current_route_identity,
)
from pantaray_agents.local_runtime.runtime.utc_timestamps import now_utc_iso
from pantaray_agents.schema.agent.action_history import SUPERVISOR_SCOPE_HANDLE
from pantaray_agents.schema.agent.base import JSONValue
from pantaray_agents.utils.trace_context import get_trace_context
from pantaray_llm.contracts.action_turn import LlmActionTurnResponse
from pantaray_llm.contracts.tool_use import LlmToolDefinition

if TYPE_CHECKING:
    from pantaray_agents.agents.action_agent import ActionAgent


FINAL_ANSWER_TOOL_IDS = frozenset(
    {DRAFT_FINAL_ANSWER_TOOL_ID, SUBMIT_FINAL_ANSWER_TOOL_ID}
)


def _validate_finalization_boundary(state: ActionAgentState) -> None:
    active_goal_ids: list[JSONValue] = []
    pending_goal_ids: list[JSONValue] = []
    unread_goal_ids: list[JSONValue] = []
    for goal_id, conversation in state["goal_conversations"].items():
        if conversation.active_turn is not None:
            active_goal_ids.append(goal_id)
        if conversation.pending_completion is not None:
            pending_goal_ids.append(goal_id)
        if any(
            message.direction == "worker_to_supervisor"
            and message.sequence > conversation.supervisor_read_through_sequence
            for message in conversation.messages
        ):
            unread_goal_ids.append(goal_id)
    if active_goal_ids or pending_goal_ids or unread_goal_ids:
        raise ToolValidationError(
            "submit_final_answer requires all Goal Worker conversations to be settled.",
            details={
                "path": ["state", "goal_conversations"],
                "active_goals": active_goal_ids,
                "pending_completion_goals": pending_goal_ids,
                "unread_worker_message_goals": unread_goal_ids,
            },
        )
    if state.get("pending_approval_request") is not None or state.get(
        "current_approval_blockers"
    ):
        raise ToolValidationError(
            "submit_final_answer cannot run while approval is pending.",
            details={"path": ["state", "pending_approval_request"]},
        )


def _pending_supervisor_draft(state: ActionAgentState) -> str:
    draft = state.get("supervisor_pending_final_answer")
    if not isinstance(draft, str) or not draft.strip():
        raise ToolValidationError(
            "submit_final_answer requires a pending Supervisor final-answer draft.",
            details={
                "path": ["state", "supervisor_pending_final_answer"],
                "message": (
                    "Call draft_final_answer with the final answer text before "
                    "calling submit_final_answer."
                ),
            },
        )
    return draft.strip()


def _finalization_request(state: ActionAgentState) -> ActionFinalizationRequest:
    trace = get_trace_context()
    process_id = trace.extra.get("process_id") if trace is not None else None
    if (
        trace is None
        or trace.user_id != state.get("user_id")
        or trace.action_id != state.get("action_id")
        or not isinstance(trace.local_job_id, str)
        or not trace.local_job_id.strip()
        or not isinstance(process_id, str)
        or not process_id.strip()
    ):
        raise RuntimeError(
            "active Action job trace is required to submit a final answer"
        )
    return ActionFinalizationRequest(
        user_id=state["user_id"],
        action_id=state["action_id"],
        parent_process_id=process_id,
        parent_job_id=trace.local_job_id,
    )


def _finalization_remedies(blockers: ActionFinalizationBlockers) -> list[str]:
    remedies: list[str] = []
    if blockers.live_child_process_ids:
        remedies.append(
            "call wait_subagents for live_child_process_ids, or cancel_subagent, "
            "until every one of them is terminal"
        )
    if blockers.uncollected_child_process_ids:
        remedies.append(
            "call wait_subagents for uncollected_child_process_ids to collect "
            "their results"
        )
    if blockers.pending_approval_session_ids:
        remedies.append(
            "wait until a human approves or denies pending_approval_session_ids"
        )
    if blockers.active_claim_ids:
        remedies.append(
            "settle the child holding each of active_claim_ids, because a claim "
            "is released by the settlement of the child that acquired it"
        )
    return remedies


def _require_settled_action_ownership(state: ActionAgentState) -> None:
    """Refuse a normal final answer while the Action still owns open work.

    The parent terminal transaction keeps the durable barrier for the same
    invariants; reading them here turns an opaque terminal failure into a typed
    error naming the child, approval, or claim the Supervisor must settle first.
    """

    db_path, busy_timeout_ms = read_local_runtime_db_config()
    blockers = read_action_finalization_blockers(
        db_path=db_path,
        busy_timeout_ms=busy_timeout_ms,
        request=_finalization_request(state),
    )
    if not blockers.blocked:
        return
    raise ToolValidationError(
        "submit_final_answer cannot finalize while the Action still owns "
        "unsettled work. Resolve every blocker, then submit again: "
        + "; ".join(_finalization_remedies(blockers))
        + ".",
        details={
            "rule": "FINALIZATION_BLOCKED",
            "live_child_process_ids": list(blockers.live_child_process_ids),
            "uncollected_child_process_ids": list(
                blockers.uncollected_child_process_ids
            ),
            "pending_approval_session_ids": list(blockers.pending_approval_session_ids),
            "active_claim_ids": list(blockers.active_claim_ids),
        },
    )


class _DocumentReviewRejected(ToolValidationError):
    """The Action must repair its draft before publication."""


async def submit_pending_final_answer(
    state: ActionAgentState, *, send_tool_call: QualityReviewSender
) -> tuple[str, bool]:
    """Make the pending draft the Action's final answer; return when it completed.

    Raises ``ToolValidationError`` naming what must be settled first.
    """

    if state.get("status") != "processing":
        raise ToolValidationError(
            "submit_final_answer requires the action to be processing.",
            details={
                "path": ["state", "status"],
                "message": "Only a processing action can submit a final answer.",
                "metadata": {"status": str(state.get("status") or "")},
            },
        )
    if state.get("run_authority") == "superseded" or state.get("skip_persist"):
        raise ToolValidationError(
            "submit_final_answer cannot finalize a non-authoritative run.",
            details={
                "path": ["state", "run_authority"],
                "message": "Only the authoritative persisted Supervisor run may submit.",
                "metadata": {
                    "run_authority": str(state.get("run_authority") or ""),
                    "skip_persist": bool(state.get("skip_persist")),
                },
            },
        )

    _validate_finalization_boundary(state)
    answer = _pending_supervisor_draft(state)
    draft_model = state.get("supervisor_memory_draft")
    if draft_model is None:
        raise ToolValidationError(
            "submit_final_answer requires the validated Supervisor memory draft."
        )
    draft = deserialize_memory_draft(draft_model)
    if len(draft.documents) != 1 or draft.documents[0].content.strip() != answer:
        raise ToolValidationError(
            "Supervisor memory draft differs from the pending final answer."
        )
    _require_settled_action_ownership(state)
    authority = _finalization_request(state)
    request = "\n\n".join(
        entry["user_request_text"]
        for entry in state.get("history_by_scope", {}).get(SUPERVISOR_SCOPE_HANDLE, ())
        if "user_request_text" in entry
    )
    try:
        async with asyncio.timeout(150):
            review = await review_initial_documents(
                user_id=authority.user_id,
                action_id=authority.action_id,
                process_id=authority.parent_process_id,
                request=request,
                answer=answer,
                send_tool_call=send_tool_call,
            )
    except TimeoutError as exc:
        raise _DocumentReviewRejected(
            "The document review timed out. Reduce the deck or retry rendering.",
            details={"rule": "ACTION_DOCUMENT_REVIEW_FAILED"},
        ) from exc
    if review.issues:
        raise _DocumentReviewRejected(
            "The independent pre-delivery review withheld this document. "
            + " ".join(review.issues)
            + " Resolve the internal review findings before replying.",
            details={"rule": "ACTION_DOCUMENT_REVIEW_FAILED"},
        )
    if review.reviewed_documents:
        await require_current_route_identity()
        db_path, busy_timeout_ms = read_local_runtime_db_config()
        record_action_document_review(
            db_path=db_path,
            busy_timeout_ms=busy_timeout_ms,
            request=authority,
            answer=answer,
            documents={doc.path: doc.sha256 for doc in review.reviewed_documents},
        )
    completed_at = now_utc_iso()
    state["final_output"] = answer
    state["next_action"] = None
    state.pop("supervisor_pending_final_answer", None)
    set_status_with_updated_at(state, status="success", updated_at=completed_at)
    return completed_at, bool(review.reviewed_documents)


async def end_turn_with_reply(
    state: ActionAgentState,
    turn: LlmActionTurnResponse,
    *,
    send_tool_call: QualityReviewSender,
) -> tuple[str | None, LlmActionTurnResponse]:
    """Check a reply that attempts to end the Action without tools."""

    try:
        answer = "\n\n".join(message.text for message in turn.messages)
        store_final_answer_draft(state, answer.strip())
        _, reviewed = await submit_pending_final_answer(
            state, send_tool_call=send_tool_call
        )
    except _DocumentReviewRejected as exc:
        return f"This reply did not end the turn: {exc}", turn.model_copy(
            update={"messages": []}
        )
    except (MemoryLinkValidationError, ToolValidationError) as exc:
        return f"This reply did not end the turn: {exc}", turn
    return None, turn.model_copy(update={"messages": []}) if reviewed else turn


def document_review_sender(
    agent: ActionAgent, state: ActionAgentState
) -> QualityReviewSender:
    async def send(
        *,
        prompt: str,
        system_instruction: str,
        tools: tuple[LlmToolDefinition, ...],
        file_inputs: list[LlmFileInput],
        stage: str,
    ) -> LlmToolCallTurn:
        return await agent._generate_llm_tool_call(
            sink=StateTokenSink(agent.token_accounting_service, state),
            prompt=prompt,
            system_instruction=system_instruction
            + (
                "\nFor each text citation, copy a short contiguous phrase directly "
                "from the named unit, ideally two to six words. Preserve punctuation and "
                "numerals exactly. Put explanations only in the reason."
            ),
            tools=tools,
            file_inputs=file_inputs,
            stage=stage,
        )

    return send


async def run_submit_final_answer_tool(
    agent: ActionAgent,
    step_id: str,
    tool_def: ToolDefinition,
    _args: ToolArgs,
    state: ActionAgentState,
    *,
    actor: ToolExecutionActor = "supervisor",
) -> UnprojectedToolExecutionResult:
    if actor != "supervisor":
        raise ToolValidationError(
            "submit_final_answer is only available to the Supervisor.",
            details={
                "path": ["tool_id"],
                "message": "Goal Workers submit completion proposals to the Supervisor.",
                "metadata": {"actor": actor},
            },
        )
    payload: dict[str, JSONValue]
    try:
        completed_at, _ = await submit_pending_final_answer(
            state, send_tool_call=document_review_sender(agent, state)
        )
        payload = {"status": "final_answer_submitted"}
    except _DocumentReviewRejected as exc:
        completed_at = now_utc_iso()
        payload = {"status": "document_revision_required", "next_step": str(exc)}
    return UnprojectedToolExecutionResult(
        step_id=step_id,
        tool_id=tool_def.tool_id,
        status="success",
        started_at=completed_at,
        completed_at=completed_at,
        output=payload,
    )


__all__ = [
    "end_turn_with_reply",
    "run_submit_final_answer_tool",
    "submit_pending_final_answer",
]
