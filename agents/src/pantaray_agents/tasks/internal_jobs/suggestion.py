from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pantaray_agents.dependencies as deps
from pantaray_agents.agents.suggestion_agent.lenses import goal_suggestion_ids
from pantaray_agents.agents.suggestion_agent.ready_review import review_suggestion_file
from pantaray_agents.local_runtime.context.source_control import context_source_control
from pantaray_agents.local_runtime.context.source_gate import SourceInvalidated
from pantaray_agents.local_runtime.context.source_transport import source_scope
from pantaray_agents.local_runtime.runtime.bootstrap import read_local_runtime_db_config
from pantaray_agents.local_runtime.runtime.deliverable_sessions import (
    owner_has_deliverable_session,
)
from pantaray_agents.local_runtime.runtime.job_control import DeferredLocalJob
from pantaray_agents.local_runtime.runtime.job_route_identity import (
    job_owner_changed,
    require_current_route_identity,
)
from pantaray_agents.local_runtime.runtime.runtime_env import (
    read_local_runtime_artifact_root,
)
from pantaray_agents.local_runtime.runtime.suggestion_from_insight import (
    capture_paused_for_user,
    process_id_for_goal,
    read_reconsidered_insight,
    reserve_suggestion_start,
)
from pantaray_agents.local_runtime.runtime.utc_timestamps import format_utc_iso
from pantaray_agents.local_runtime.tooling.action_session_temp_paths import (
    resolve_suggestion_artifacts_root,
)
from pantaray_agents.local_runtime.tooling.repository.workspace_context import (
    build_workspace_context_prompt,
)
from pantaray_agents.local_runtime.tooling.repository.workspace_settings import (
    list_workspace_settings,
)
from pantaray_agents.local_runtime.tooling.suggestion_research import (
    InsightActivityStart,
    build_suggestion_research_snapshot,
    discard_suggestion_tool_results,
)
from pantaray_agents.local_runtime.tooling.tool_result_storage import (
    discard_run_tool_results,
)
from pantaray_agents.repositories.runtime_ports import OtherGoalSuggestion
from pantaray_agents.schema.agent.base import StatusType
from pantaray_agents.schema.agent.suggestion import (
    SuggestionAgentRequest,
    SuggestionAgentResponse,
)
from pantaray_agents.schema.agent.suggestion_ready import VerifiedSuggestionFile
from pantaray_agents.schema.repository_errors import repository_data_or_raise
from pantaray_agents.tasks.job_retry import (
    defer_local_job_if_retryable,
    defer_local_job_transition_with_retry,
)
from pantaray_agents.tasks.types import SuggestionJobRuntimePayload

logger = logging.getLogger(__name__)

_SUGGESTION_TERMINAL_STATUSES = frozenset({"success", "error", "timeout", "canceled"})


async def _finalize_suggestion_start_error(
    *,
    repository,
    user_id: str,
    suggestion_id: str,
    error_code: str,
    error_message: str,
    exception_type: str,
) -> None:
    result = await repository.finalize_suggestion_start_error_if_processing(
        user_id=user_id,
        suggestion_id=suggestion_id,
        error_code=error_code,
        error_message=error_message,
        error_details={"exception_type": exception_type},
        metadata={"stage": "local_suggestion_worker"},
    )
    if result.error:
        raise RuntimeError(result.error)


def _run_suggestion_ids(payload: SuggestionJobRuntimePayload) -> tuple[str, ...]:
    """The job's own Suggestion and every other goal its run may make."""
    return (payload["suggestion_id"], *goal_suggestion_ids(payload["suggestion_id"]))


def _discard_suggestion_artifacts(
    payload: SuggestionJobRuntimePayload,
) -> None:
    db_path, _ = read_local_runtime_db_config()
    for suggestion_id in _run_suggestion_ids(payload):
        discard_run_tool_results(
            resolve_suggestion_artifacts_root(
                db_path=db_path,
                user_id=payload["user_id"],
                suggestion_id=suggestion_id,
            )
        )


async def _discard_suggestion(*, repository, payload, reason: str) -> None:
    """End the row and delete whatever the run recorded; nothing is published.

    The log names the reason, never the content.
    """
    logger.info("Dropping Suggestion job %s because %s", payload["job_id"], reason)
    result = await repository.discard_suggestion_if_processing(
        user_id=payload["user_id"],
        suggestion_id=payload["suggestion_id"],
    )
    if result.error:
        raise RuntimeError(result.error)
    _discard_suggestion_artifacts(payload)


async def _drop_if_capture_paused(
    *,
    repository,
    db_path: Path,
    busy_timeout_ms: int,
    payload: SuggestionJobRuntimePayload,
) -> bool:
    """Whether recording is off, ending this job's row when it is.

    Turning recording off stops new Suggestions. This job is the one path that
    could still make one out of the tail recorded before the toggle, so it
    produces nothing, and any answer it already generated is discarded.

    Callers keep both the read and the discard inside a block that defers, so a
    locked database retries the job instead of failing it for good.
    """
    if not capture_paused_for_user(
        db_path=db_path,
        busy_timeout_ms=busy_timeout_ms,
        user_id=payload["user_id"],
    ):
        return False
    await _discard_suggestion(
        repository=repository,
        payload=payload,
        reason="activity recording is paused",
    )
    return True


def _quiet_suggestion(response: SuggestionAgentResponse) -> SuggestionAgentResponse:
    return response.model_copy(
        update={
            "has_suggestion": False,
            "answer": "",
            "artifacts": [],
            "interaction_contract": None,
            "suggestion_summary": None,
            "target_context": None,
            "todo": None,
        }
    )


async def _persist_run(
    *,
    repository,
    agent,
    response: SuggestionAgentResponse,
    approved: dict[str, VerifiedSuggestionFile],
) -> None:
    """Commit the run and its independently approved Ready files together."""
    payload = agent.build_persistence_payload(response)
    others = (
        [
            OtherGoalSuggestion(
                suggestion=_quiet_suggestion(goal.response),
                response_text=agent.build_persistence_payload(goal.response)[
                    "response_text"
                ],
                process_id=process_id_for_goal(goal.response.suggestion_id),
                lens=goal.lens,
                ready_file=approved[goal.response.suggestion_id],
            )
            for goal in agent.other_goals()
            if goal.response.suggestion_id in approved
        ]
        if response.status == StatusType.SUCCESS
        else []
    )

    result = await repository.save_suggestion(
        _quiet_suggestion(response),
        prompt_name=payload["prompt_name"],
        prompt_version=payload["prompt_version"],
        prompt_text=payload["prompt_text"],
        response_text=payload["response_text"],
        request_images_count=payload["request_images_count"],
        used_images_count=payload["used_images_count"],
        others=others,
        ready_file=approved.get(response.suggestion_id),
    )
    if result.error:
        raise RuntimeError(result.error)


async def _insight_activity_start(
    *, user_id: str, cursor: str | None
) -> InsightActivityStart | None:
    """The permit to read activity after this Insight, or None when there is none.

    An Insight stored before its cursor was recorded has no start, so this run
    reads no activity rather than reading from a later Insight's position.
    """
    if cursor is None:
        return None
    gate = context_source_control.gate
    async with gate.turn():
        source = gate.current(user_id)
    return (
        None if source is None else InsightActivityStart(source=source, cursor=cursor)
    )


async def _process_while_readable(
    *,
    agent,
    request: SuggestionAgentRequest,
    activity_start: InsightActivityStart | None,
) -> tuple[SuggestionAgentResponse, dict[str, VerifiedSuggestionFile]] | None:
    """Run the agent and its reviews while the activity permit remains valid.

    As in the short Insight, a run that can read raw activity runs under
    `SourceGate.track` and `source_scope`: revoking the permit cancels it, model
    calls and run-step writes included, and nothing it produced is published.
    """

    async def generate_and_review() -> tuple[
        SuggestionAgentResponse, dict[str, VerifiedSuggestionFile]
    ]:
        response = await agent.process(request)
        approved: dict[str, VerifiedSuggestionFile] = {}
        if response.status == StatusType.SUCCESS:
            for candidate in (
                response,
                *(goal.response for goal in agent.other_goals()),
            ):
                if (
                    candidate.shown
                    and candidate.artifacts
                    and candidate.interaction_contract == "message_only"
                ):
                    file = await review_suggestion_file(
                        candidate,
                        request=request,
                        send_tool_call=agent.ready_review_sender(),
                    )
                    if file is not None:
                        approved[candidate.suggestion_id] = file
        return response, approved

    if activity_start is None:
        return await generate_and_review()
    gate = context_source_control.gate
    source = activity_start.source
    try:
        async with gate.track(source):
            # Guards each model request's send, so a revocation that lands
            # before the cancel reaches this task still stops the next send.
            with source_scope(gate, source):
                return await generate_and_review()
    except asyncio.CancelledError:
        # `SourceGate.revoke` drops the permit before it cancels this task; a
        # permit that still matches means the job itself was cancelled.
        if gate.current(source.binding.user_id) == source:
            raise
        task = asyncio.current_task()
        assert task is not None  # A coroutine driven by asyncio.run runs in a Task.
        task.uncancel()
        return None
    except SourceInvalidated:
        return None


async def _publish_while_readable(
    *, activity_start: InsightActivityStart | None, **save
) -> bool:
    """Persist the run; False when the permit the run read under is gone."""
    if activity_start is None:
        await _persist_run(**save)
        return True
    try:
        async with context_source_control.gate.guard(activity_start.source):
            await _persist_run(**save)
    except SourceInvalidated:
        return False
    return True


def _run_access_revoked(
    *, user_id: str, activity_start: InsightActivityStart | None
) -> bool:
    """Whether this run lost the access it generated under.

    An account switch forgets the previous owner's permit and hands the local
    data to someone else, and neither is undone by requeueing the job.
    """
    if job_owner_changed():
        return True
    return (
        activity_start is not None
        and context_source_control.gate.current(user_id) != activity_start.source
    )


async def _resolve_ui_language(user_id: str) -> str | None:
    repository = await deps.get_user_settings_repository()
    return repository_data_or_raise(
        await repository.get_ui_language(user_id),
        safe_message="failed to resolve the UI language",
    )


@dataclass(slots=True)
class _ArtifactFolder:
    """Track when the job starts owning the temporary files for this attempt."""

    owned: bool = False


async def _run_suggestion_job(payload: SuggestionJobRuntimePayload) -> None:
    folder = _ArtifactFolder()
    try:
        await _run_and_publish(payload, folder)
    finally:
        if folder.owned:
            _discard_suggestion_artifacts(payload)


async def _run_and_publish(
    payload: SuggestionJobRuntimePayload, folder: _ArtifactFolder
) -> None:
    repository = await deps.get_suggestion_repository()
    db_path, timeout_ms = read_local_runtime_db_config()
    try:
        existing = repository_data_or_raise(
            await repository.get_suggestion(
                user_id=payload["user_id"],
                suggestion_id=payload["suggestion_id"],
            ),
            safe_message="failed to check existing Suggestion",
        )
        if existing:
            status = str(existing.get("status") or "").strip().lower()
            if status in _SUGGESTION_TERMINAL_STATUSES:
                return
        # Recording turned off after this job was queued.
        if await _drop_if_capture_paused(
            repository=repository,
            db_path=db_path,
            busy_timeout_ms=timeout_ms,
            payload=payload,
        ):
            return
        insight = read_reconsidered_insight(
            db_path=db_path,
            busy_timeout_ms=timeout_ms,
            user_id=payload["user_id"],
            insight_id=payload["insight_id"],
        )
        activity_start = await _insight_activity_start(
            user_id=payload["user_id"], cursor=insight.source_cursor
        )
        workspace_settings = list_workspace_settings(
            db_path=db_path,
            busy_timeout_ms=timeout_ms,
            user_id=payload["user_id"],
        )
        workspace_context_prompt = build_workspace_context_prompt(workspace_settings)
        research_snapshot = build_suggestion_research_snapshot(
            db_path=db_path,
            busy_timeout_ms=timeout_ms,
            artifact_root=read_local_runtime_artifact_root(),
            user_id=payload["user_id"],
            workspace_settings=workspace_settings,
        )
        request = SuggestionAgentRequest(
            user_id=payload["user_id"],
            suggestion_id=payload["suggestion_id"],
            short_term_insight=insight.short_term_insight,
            reconsideration_reason=insight.reconsideration_reason,
            language=await _resolve_ui_language(payload["user_id"]),
            workspace_context_prompt=workspace_context_prompt or None,
            ready_only=True,
        )
    except Exception as exc:
        await defer_local_job_if_retryable(
            exc=exc,
            job_id=payload["job_id"],
            process_id=payload["process_id"],
            process_pending_status="enqueued",
            db_path=db_path,
            busy_timeout_ms=timeout_ms,
        )
        await _finalize_suggestion_start_error(
            repository=repository,
            user_id=payload["user_id"],
            suggestion_id=payload["suggestion_id"],
            error_code="SUGGESTION_PREFLIGHT_FAILED",
            error_message="Suggestion worker failed before execution.",
            exception_type=exc.__class__.__name__,
        )
        raise

    try:
        agent = await deps.get_suggestion_agent(
            research_snapshot=research_snapshot,
            activity_start=activity_start,
        )
        decision = reserve_suggestion_start(
            db_path=db_path,
            busy_timeout_ms=timeout_ms,
            user_id=payload["user_id"],
            process_id=payload["process_id"],
            now=datetime.now(UTC),
        )
        if decision == "superseded":
            await _discard_suggestion(
                repository=repository,
                payload=payload,
                reason="a newer review superseded it",
            )
            return
        if isinstance(decision, datetime):
            await defer_local_job_transition_with_retry(
                job_id=payload["job_id"],
                process_id=payload["process_id"],
                process_pending_status="enqueued",
                db_path=db_path,
                busy_timeout_ms=timeout_ms,
                scheduled_at=format_utc_iso(decision),
            )
        # A requeued job runs the agent again from the start, so files an
        # earlier attempt made are not this run's.
        _discard_suggestion_artifacts(payload)
        folder.owned = True
        try:
            outcome = await _process_while_readable(
                agent=agent, request=request, activity_start=activity_start
            )
        finally:
            discard_suggestion_tool_results(
                db_path=db_path, run_id=payload["suggestion_id"]
            )
    except DeferredLocalJob:
        # A model call saw the route change and put the job back in the queue.
        # A requeue restores neither a switched owner nor a revoked permit, so
        # what this run recorded is discarded here, as after the answer below.
        if _run_access_revoked(
            user_id=payload["user_id"], activity_start=activity_start
        ):
            await _discard_suggestion(
                repository=repository,
                payload=payload,
                reason="access was lost during the run",
            )
        raise
    except Exception as exc:
        await defer_local_job_if_retryable(
            exc=exc,
            job_id=payload["job_id"],
            process_id=payload["process_id"],
            process_pending_status="enqueued",
            db_path=db_path,
            busy_timeout_ms=timeout_ms,
        )
        await _finalize_suggestion_start_error(
            repository=repository,
            user_id=payload["user_id"],
            suggestion_id=payload["suggestion_id"],
            error_code="SUGGESTION_WORKER_FAILED",
            error_message="Suggestion worker failed before terminal persistence.",
            exception_type=exc.__class__.__name__,
        )
        raise

    try:
        # Recording can be turned off while the agent runs, which the preflight
        # gate above cannot see. The same gate decides once more here, immediately
        # before the only persistence this job performs, so a Suggestion generated
        # after the toggle is dropped instead of stored.
        if await _drop_if_capture_paused(
            repository=repository,
            db_path=db_path,
            busy_timeout_ms=timeout_ms,
            payload=payload,
        ):
            return
        # A run that lost its access is discarded before the route check below:
        # that check requeues the job, and an account switch means the previous
        # owner's job is never claimed again, which would keep its run steps.
        if outcome is None or _run_access_revoked(
            user_id=payload["user_id"], activity_start=activity_start
        ):
            await _discard_suggestion(
                repository=repository,
                payload=payload,
                reason="activity access was revoked",
            )
            return
        # The same reasoning for the route: the Suggestion row is the only
        # thing this job publishes, and it belongs to whoever the run started
        # for, on the account the answer was inferred on.
        await require_current_route_identity()
        response, approved = outcome
        if not approved and not owner_has_deliverable_session(payload["user_id"]):
            await _discard_suggestion(
                repository=repository,
                payload=payload,
                reason="no session can deliver it",
            )
            return
        if await _publish_while_readable(
            repository=repository,
            agent=agent,
            response=response,
            activity_start=activity_start,
            approved=approved,
        ):
            return
        await _discard_suggestion(
            repository=repository,
            payload=payload,
            reason="activity access was revoked",
        )
    except Exception as exc:
        await defer_local_job_if_retryable(
            exc=exc,
            job_id=payload["job_id"],
            process_id=payload["process_id"],
            process_pending_status="enqueued",
            db_path=db_path,
            busy_timeout_ms=timeout_ms,
        )
        await _finalize_suggestion_start_error(
            repository=repository,
            user_id=payload["user_id"],
            suggestion_id=payload["suggestion_id"],
            error_code="SUGGESTION_WORKER_FAILED",
            error_message="Suggestion worker failed before terminal persistence.",
            exception_type=exc.__class__.__name__,
        )
        raise


def run_suggestion_job(payload: SuggestionJobRuntimePayload) -> None:
    asyncio.run(_run_suggestion_job(payload))
