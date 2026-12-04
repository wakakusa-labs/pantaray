"""Check off the TODOs that what Pantaray observed shows done.

Two moments ask. A short Insight just saved judges every TODO Pantaray may
complete against that run's evidence. The user's message on one TODO's
suggestion judges that TODO against the message and the latest saved short
Insight; a later "good" on a suggestion asks the same way, without a message.
Each is one judge call (`judge_todo_completions`) bounded by
`JUDGE_TIMEOUT_SECONDS`, and `complete_todo_by_ai` checks each TODO it names
off with its comment. A failure is logged and changes nothing else: the Insight
or the message stands, and a judge that failed checks no TODO off.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Sequence
from typing import Final

from pantaray_agents import todo_ux_feature
from pantaray_agents.agents.core.mixins.llm_usage import CountingSink
from pantaray_agents.agents.core.tool_llm_runner import ToolLlmRunner
from pantaray_agents.agents.insight_agent.record_verification import VerifiedRecord
from pantaray_agents.agents.insight_agent.todo_completion import (
    CompletionEvidence,
    JudgedTodo,
    judge_todo_completions,
    judged_todo,
    todos_to_judge,
)
from pantaray_agents.local_runtime.runtime.utc_timestamps import now_utc_iso
from pantaray_agents.local_runtime.todos.clock import read_todo_clock
from pantaray_agents.local_runtime.todos.db import (
    AllScope,
    AnyProject,
    todo_db_connection,
)
from pantaray_agents.local_runtime.todos.model import AutoCompletion
from pantaray_agents.local_runtime.todos.reads import read_todo, read_todo_list
from pantaray_agents.local_runtime.todos.writes import (
    complete_todo_by_ai,
    read_suggestion_owner_todo_id,
)

logger = logging.getLogger(__name__)

# One structured call over at most `OPEN_TODOS_MAX` TODOs: replays answer in
# well under a minute. Past this the check gives up and the TODOs stay open.
JUDGE_TIMEOUT_SECONDS: Final = 120


async def complete_todos_after_insight(
    *,
    runner: ToolLlmRunner,
    user_id: str,
    run_id: str,
    evidence: CompletionEvidence,
) -> None:
    """After the short Insight `run_id` is saved, with its own evidence."""

    if not todo_ux_feature.TODO_UX_ENABLED:
        return
    judging_started_at = now_utc_iso()
    try:
        todos = await asyncio.to_thread(_open_todos, user_id)
        await _judge(
            runner,
            user_id=user_id,
            run_id=run_id,
            todos=todos,
            evidence=evidence,
            judging_started_at=judging_started_at,
            started_action_id=None,
        )
    except Exception as error:  # noqa: BLE001 - the saved Insight must not fail
        _log_failure(run_id, error)


async def complete_todo_on_request(
    *,
    runner: ToolLlmRunner,
    user_id: str,
    suggestion_id: str,
    run_id: str,
    user_message: str | None,
    started_action_id: str | None,
) -> None:
    """One judgement of the TODO the suggestion's work belongs to, asked for by
    the user's `run_id`.

    The evidence is the latest saved short Insight and `user_message`, the
    user's own words on the TODO when the request is a message. A message on
    a suggestion starts the Action `started_action_id`, which does not keep
    this judgement from completing the TODO.
    """

    if not todo_ux_feature.TODO_UX_ENABLED:
        return
    judging_started_at = now_utc_iso()
    try:
        todos, evidence = await asyncio.to_thread(
            _one_todo, user_id, suggestion_id, user_message, started_action_id
        )
        await _judge(
            runner,
            user_id=user_id,
            run_id=run_id,
            todos=todos,
            evidence=evidence,
            judging_started_at=judging_started_at,
            started_action_id=started_action_id,
        )
    except Exception as error:  # noqa: BLE001 - the user's message must not fail
        _log_failure(run_id, error)


async def _judge(
    runner: ToolLlmRunner,
    *,
    user_id: str,
    run_id: str,
    todos: Sequence[JudgedTodo],
    evidence: CompletionEvidence,
    judging_started_at: str,
    started_action_id: str | None,
) -> None:
    if not todos:
        return
    async with asyncio.timeout(JUDGE_TIMEOUT_SECONDS):
        completions = await judge_todo_completions(
            runner, todos=todos, evidence=evidence, sink=CountingSink()
        )
    clock = read_todo_clock()
    checked = 0
    for completion in completions:
        stored = await asyncio.to_thread(
            complete_todo_by_ai,
            user_id=user_id,
            todo_id=completion.todo_id,
            run_id=run_id,
            reason=completion.reason,
            quotes=completion.quotes,
            judging_started_at=judging_started_at,
            started_action_id=started_action_id,
            clock=clock,
        )
        checked += isinstance(stored, AutoCompletion)
    # Counts only: the TODOs and the evidence are the user's own.
    logger.info(
        "TODO completion check",
        extra={
            "run_id": run_id,
            "todos_judged": len(todos),
            "todos_named": len(completions),
            "todos_checked": checked,
        },
    )


def _log_failure(run_id: str, error: Exception) -> None:
    logger.warning(
        "TODO completion check failed; no TODO was checked off by it",
        extra={"run_id": run_id, "error_type": type(error).__name__},
    )


def _open_todos(user_id: str) -> tuple[JudgedTodo, ...]:
    todo_list = read_todo_list(
        user_id=user_id,
        scope=AllScope(),
        project=AnyProject(),
        sort="added",
        clock=read_todo_clock(),
    )
    with todo_db_connection() as connection:
        project_names, proposals = read_judge_context(connection, user_id=user_id)
    return todos_to_judge(todo_list, project_names=project_names, proposals=proposals)


def _one_todo(
    user_id: str,
    suggestion_id: str,
    user_message: str | None,
    started_action_id: str | None,
) -> tuple[tuple[JudgedTodo, ...], CompletionEvidence]:
    entry = read_todo(
        user_id=user_id,
        todo_id=read_suggestion_owner_todo_id(
            user_id=user_id, suggestion_id=suggestion_id
        ),
    )
    with todo_db_connection() as connection:
        project_names, proposals = read_judge_context(connection, user_id=user_id)
        evidence = _latest_insight_evidence(
            connection, user_id=user_id, user_message=user_message
        )
    judged = (
        None
        if entry is None
        else judged_todo(
            entry,
            today=read_todo_clock().today,
            project_names=project_names,
            proposals=proposals,
            started_action_id=started_action_id,
        )
    )
    return (() if judged is None else (judged,)), evidence


def read_judge_context(
    connection: sqlite3.Connection, *, user_id: str
) -> tuple[dict[str, str], dict[str, str]]:
    """The user's project names by id, and their suggestions' summaries by id."""

    projects = connection.execute(
        "SELECT project_id, display_name FROM workspace_projects WHERE user_id = ?",
        (user_id,),
    ).fetchall()
    proposals = connection.execute(
        "SELECT suggestion_id, suggestion_summary FROM agent_suggestions "
        "WHERE user_id = ? AND suggestion_summary IS NOT NULL",
        (user_id,),
    ).fetchall()
    return (
        {str(row[0]): str(row[1]) for row in projects},
        {str(row[0]): str(row[1]) for row in proposals},
    )


def _latest_insight_evidence(
    connection: sqlite3.Connection, *, user_id: str, user_message: str | None
) -> CompletionEvidence:
    """The latest successful short Insight's activity log and verified records,
    with the user's message; no activity before the first Insight."""

    latest = connection.execute(
        "SELECT insights.insight_id, activity.description "
        "FROM agent_insights AS insights JOIN activity_logs AS activity "
        "ON activity.log_id = insights.insight_id "
        "WHERE insights.user_id = ? AND insights.status = 'success' "
        "ORDER BY insights.created_at DESC LIMIT 1",
        (user_id,),
    ).fetchone()
    records = (
        ()
        if latest is None
        else connection.execute(
            "SELECT event_id, observed_at, app_name, bundle_id, window_title, "
            "source, speaker, shown_time, quote FROM source_records "
            "WHERE user_id = ? AND run_id = ? ORDER BY observed_at, record_id",
            (user_id, latest[0]),
        ).fetchall()
    )
    return CompletionEvidence(
        activity=None if latest is None else str(latest[1]),
        records=tuple(VerifiedRecord(*record) for record in records),
        # The connected services' block is not stored.
        external_changes=None,
        user_message=user_message,
    )


__all__ = [
    "JUDGE_TIMEOUT_SECONDS",
    "complete_todo_on_request",
    "complete_todos_after_insight",
    "read_judge_context",
]
