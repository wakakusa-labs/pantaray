"""The look-back at delivered suggestions and Actions due after a Memory update.

It runs once the update has published and completed, still inside the update's
job: the job's user lock and the one active update per user keep it from racing
another update, and what it publishes is bound to the job's Memory run like the
update's own. It is a conversation of its own on the memory as now published,
with none of the update's, so the run that wrote this update's interpretations
is not the one judging whether past help worked. Its revisions and the items'
statuses are its own: a look-back that fails publishes nothing it had not
published already and records no status, the update stays as published, and
each item comes back when it is next due.

Besides the memory it edits, it reads what the records point to with a
Suggestion's research tools, which write nothing: the registered folders, the
web, activity since the latest short Insight, read-only commands and the
user's connected apps.

Its end, with the statuses or with nothing due, is recorded on the run's
process; a run stopped before then leaves its items to the next run's range.
Before the statuses are recorded it may hand one next step to the conversation
of a due item's work (``help_outcome_hand_off``), which makes it as its next
turn.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Final, Protocol

from pantaray_agents.agents.memory_agent import (
    OUTCOMES_PROMPT_NAME,
    OUTCOMES_PROMPT_VERSION,
    OutcomesLookBackRequest,
)
from pantaray_agents.local_runtime.memory_catalog.connection import (
    open_memory_catalog_connection,
)
from pantaray_agents.local_runtime.memory_catalog.document_rendering import (
    render_artifact_manifest,
)
from pantaray_agents.local_runtime.memory_catalog.memory_run_binding import (
    look_back_experience_ids,
)
from pantaray_agents.local_runtime.memory_catalog.run_workspace import (
    MemoryRunWorkspaceScope,
)
from pantaray_agents.local_runtime.runtime.help_outcome_hand_off import (
    continuable_work,
    hand_off_next_step,
    statuses_after_hand_off,
)
from pantaray_agents.local_runtime.runtime.help_outcomes import (
    MAX_OUTCOMES_PER_RUN,
    DueOutcome,
    LookBackResult,
    NextStepHandOff,
    OutcomeStatus,
    load_due_outcomes,
    record_outcome_statuses_in_connection,
)
from pantaray_agents.local_runtime.runtime.job_route_identity import (
    require_current_route_identity,
)
from pantaray_agents.local_runtime.runtime.memory_update_progress import (
    append_memory_outcomes_looked_back_in_connection,
)
from pantaray_agents.local_runtime.runtime.utc_timestamps import now_utc_iso, utc_now
from pantaray_agents.local_runtime.storage.transactions import immediate_transaction
from pantaray_agents.local_runtime.todos.clock import read_todo_clock
from pantaray_agents.local_runtime.tooling.memory_file_editor import (
    LocalMemoryFileEditorRuntime,
)
from pantaray_agents.local_runtime.tooling.outside_workspace_grant import (
    app_owned_roots,
)
from pantaray_agents.local_runtime.tooling.repository.workspace_settings import (
    list_workspace_settings,
)
from pantaray_agents.local_runtime.tooling.suggestion_research import (
    latest_activity_tools,
    research_tools_beyond_memory,
)
from pantaray_agents.local_runtime.tooling.suggestion_research.integrations import (
    IntegrationRunBudget,
)
from pantaray_agents.tasks.memory_update_completion import publish_memory_drafts
from pantaray_agents.tasks.memory_update_context import (
    missing_file_link_correction,
    open_memory_drafts,
    resolve_memory_run_fact_id,
)
from pantaray_agents.tasks.types import MemoryUpdateJobPayload
from pantaray_agents.tools.contract import ReactToolDefinition
from pantaray_agents.tools.files.read_only_tools import read_only_file_tools
from pantaray_agents.utils.structured_logging import log_structured_event

logger = logging.getLogger(__name__)

_COMPONENT: Final[str] = "tasks.memory_outcomes_look_back"


class OutcomesLookBackAgent(Protocol):
    async def look_back_on_outcomes(
        self,
        request: OutcomesLookBackRequest,
        *,
        tool_definitions: tuple[ReactToolDefinition, ...],
        required_fixes: Callable[[], str],
        tool_results_path: Path,
        db_path: Path,
    ) -> LookBackResult: ...


async def look_back_on_due_outcomes(
    *,
    runtime: LocalMemoryFileEditorRuntime,
    payload: MemoryUpdateJobPayload,
    agent: OutcomesLookBackAgent,
) -> None:
    """Look back on the items due at this run, if any, after its completion."""

    with open_memory_catalog_connection(
        db_path=runtime.db_path, busy_timeout_ms=runtime.busy_timeout_ms
    ) as connection:
        due = load_due_outcomes(
            connection, user_id=payload["user_id"], enqueued_at=payload["enqueued_at"]
        )
    if not due:
        _record_look_back(runtime=runtime, payload=payload, statuses=())
        return
    try:
        result = await _look_back(
            runtime=runtime, payload=payload, due=due, agent=agent
        )
    # The update this follows is already complete, so its job would end as a
    # success over any error raised here: this is the boundary that reports it.
    # A deferred job is a BaseException and still ends the run.
    except Exception as exc:
        log_structured_event(
            logger,
            level="error",
            evt="MEMORY_OUTCOMES_LOOK_BACK_FAILED",
            exception=exc,
            component=_COMPONENT,
            user_id=payload["user_id"],
            job_id=payload["job_id"],
            error_class=exc.__class__.__name__,
        )
        # Its items are not carried over (see MAX_OUTCOMES_PER_RUN).
        _record_look_back(runtime=runtime, payload=payload, statuses=())
        return
    # Sent before the statuses are recorded: a run stopped in between takes its
    # items again, and the step's message id keeps it from being sent twice.
    statuses = (
        result.statuses
        if result.hand_off is None
        else _hand_off(
            runtime=runtime,
            payload=payload,
            due=due,
            hand_off=result.hand_off,
            statuses=result.statuses,
        )
    )
    _record_look_back(runtime=runtime, payload=payload, statuses=statuses)


async def _look_back(
    *,
    runtime: LocalMemoryFileEditorRuntime,
    payload: MemoryUpdateJobPayload,
    due: tuple[DueOutcome, ...],
    agent: OutcomesLookBackAgent,
) -> LookBackResult:
    user_id = payload["user_id"]
    run_id = payload["job_id"]
    fact_id = resolve_memory_run_fact_id(runtime=runtime, payload=payload)
    with MemoryRunWorkspaceScope() as workspace_scope:
        workspace_scope.create(
            artifact_root=runtime.artifact_root, user_id=user_id, run_id=run_id
        )
        with open_memory_catalog_connection(
            db_path=runtime.db_path, busy_timeout_ms=runtime.busy_timeout_ms
        ) as connection:
            # The research tools below read the registered folders.
            drafts = open_memory_drafts(
                connection=connection,
                runtime=runtime,
                user_id=user_id,
                run_id=run_id,
                fact_id=fact_id,
                skipped=frozenset(),
                read_workspaces=False,
            )
            continuable = continuable_work(
                connection, user_id=user_id, due=due, today=read_todo_clock().today
            )
        tool_results_path = workspace_scope.require_tool_results_path()
        research = await _research_tools(
            runtime=runtime, user_id=user_id, spill_root=tool_results_path
        )
        now = utc_now()
        result = await agent.look_back_on_outcomes(
            OutcomesLookBackRequest(
                run_id=run_id,
                due=due,
                continuable=continuable,
                now=now,
                memory_file_manifest=render_artifact_manifest(
                    drafts.router.draft.documents
                ),
                new_experience_ids=look_back_experience_ids(run_id),
                draft_revision=drafts.router.draft.draft_revision,
            ),
            tool_definitions=(*drafts.tool_definitions, *research),
            required_fixes=lambda: missing_file_link_correction(drafts.router),
            tool_results_path=tool_results_path,
            db_path=runtime.db_path,
        )
    await require_current_route_identity()
    publish_memory_drafts(
        runtime=runtime,
        payload=payload,
        router=drafts.router,
        base_drafts=drafts.base_drafts,
        fact_id=fact_id,
        prompt_name=OUTCOMES_PROMPT_NAME,
        prompt_version=OUTCOMES_PROMPT_VERSION,
    )
    return result


def _hand_off(
    *,
    runtime: LocalMemoryFileEditorRuntime,
    payload: MemoryUpdateJobPayload,
    due: tuple[DueOutcome, ...],
    hand_off: NextStepHandOff,
    statuses: tuple[OutcomeStatus, ...],
) -> tuple[OutcomeStatus, ...]:
    (item,) = (item for item in due if item.item_id == hand_off.item_id)
    result = hand_off_next_step(
        db_path=runtime.db_path,
        busy_timeout_ms=runtime.busy_timeout_ms,
        user_id=payload["user_id"],
        item=item,
        hand_off=hand_off,
    )
    log_structured_event(
        logger,
        level="info",
        evt="MEMORY_OUTCOMES_HAND_OFF",
        component=_COMPONENT,
        user_id=payload["user_id"],
        job_id=payload["job_id"],
        item_kind=item.kind,
        result=result,
    )
    return statuses_after_hand_off(statuses, item=item, result=result, now=utc_now())


async def _research_tools(
    *, runtime: LocalMemoryFileEditorRuntime, user_id: str, spill_root: Path
) -> tuple[ReactToolDefinition, ...]:
    """A Suggestion's research beyond memory, to read what the records point
    to: the registered folders, the web, activity since the latest short
    Insight, read-only commands and the user's connected apps, read only.

    Their `read` also reads back the results saved under ``spill_root``.
    """

    settings = list_workspace_settings(
        db_path=runtime.db_path,
        busy_timeout_ms=runtime.busy_timeout_ms,
        user_id=user_id,
    )
    folders = tuple(Path(folder.canonical_real_path) for folder in settings.folders)
    return await research_tools_beyond_memory(
        db_path=runtime.db_path,
        busy_timeout_ms=runtime.busy_timeout_ms,
        user_id=user_id,
        files=read_only_file_tools(
            db_path=runtime.db_path,
            folders=folders,
            read_access_scope=settings.read_access_scope,
            app_storage_roots=app_owned_roots(runtime.db_path),
            spill_root=spill_root,
        ),
        workspace_roots=folders,
        read_access_scope=settings.read_access_scope,
        spill_root=spill_root,
        activity=await latest_activity_tools(
            db_path=runtime.db_path,
            busy_timeout_ms=runtime.busy_timeout_ms,
            user_id=user_id,
        ),
        # Calls that reach a connected service: four for each item one run
        # may look back on.
        integration_runs=IntegrationRunBudget(4 * MAX_OUTCOMES_PER_RUN),
    )


def _record_look_back(
    *,
    runtime: LocalMemoryFileEditorRuntime,
    payload: MemoryUpdateJobPayload,
    statuses: tuple[OutcomeStatus, ...],
) -> None:
    """Record the items' statuses and the look-back's end in one transaction."""

    recorded_at = now_utc_iso()
    with open_memory_catalog_connection(
        db_path=runtime.db_path, busy_timeout_ms=runtime.busy_timeout_ms
    ) as connection:
        with immediate_transaction(connection):
            record_outcome_statuses_in_connection(
                connection,
                user_id=payload["user_id"],
                statuses=statuses,
                recorded_at=recorded_at,
            )
            append_memory_outcomes_looked_back_in_connection(
                connection=connection,
                process_id=payload["process_id"],
                created_at=recorded_at,
            )


__all__ = ["OutcomesLookBackAgent", "look_back_on_due_outcomes"]
