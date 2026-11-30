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

Its end, with the statuses or with nothing due, is recorded on the run's
process; a run stopped before then leaves its items to the next run's range.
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
from pantaray_agents.local_runtime.runtime.help_outcomes import (
    DueOutcome,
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
from pantaray_agents.local_runtime.tooling.memory_file_editor import (
    LocalMemoryFileEditorRuntime,
)
from pantaray_agents.tasks.memory_update_completion import publish_memory_drafts
from pantaray_agents.tasks.memory_update_context import (
    missing_file_link_correction,
    open_memory_drafts,
    resolve_memory_run_fact_id,
)
from pantaray_agents.tasks.types import MemoryUpdateJobPayload
from pantaray_agents.tools.contract import ReactToolDefinition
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
    ) -> tuple[OutcomeStatus, ...]: ...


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
        await _look_back(runtime=runtime, payload=payload, due=due, agent=agent)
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


async def _look_back(
    *,
    runtime: LocalMemoryFileEditorRuntime,
    payload: MemoryUpdateJobPayload,
    due: tuple[DueOutcome, ...],
    agent: OutcomesLookBackAgent,
) -> None:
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
            drafts = open_memory_drafts(
                connection=connection,
                runtime=runtime,
                user_id=user_id,
                run_id=run_id,
                fact_id=fact_id,
                skipped=frozenset(),
            )
        now = utc_now()
        statuses = await agent.look_back_on_outcomes(
            OutcomesLookBackRequest(
                run_id=run_id,
                due=due,
                now=now,
                memory_file_manifest=render_artifact_manifest(
                    drafts.router.draft.documents
                ),
                new_experience_ids=look_back_experience_ids(run_id),
                draft_revision=drafts.router.draft.draft_revision,
            ),
            tool_definitions=drafts.tool_definitions,
            required_fixes=lambda: missing_file_link_correction(drafts.router),
            tool_results_path=workspace_scope.require_tool_results_path(),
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
    _record_look_back(runtime=runtime, payload=payload, statuses=statuses)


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
