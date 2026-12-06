"""Judge a suggestion's TODO when the user writes on the suggestion or rates it
good: the TODO it was added to, for one that continued an open TODO's work.

The check runs as a task of its own on the server's loop, after the message or
the rating is stored, so neither waits for it or fails with it. Its task is
dropped when the server stops: the next short Insight judges the TODO again.
"""

from __future__ import annotations

import asyncio
import uuid

import pantaray_agents.dependencies_memory as deps
from pantaray_agents.local_runtime.runtime.action_message_models import (
    StartedActionMessageResult,
    SubmitActionMessageResult,
)
from pantaray_agents.local_runtime.runtime.todo_completion_check import (
    complete_todo_on_request,
)
from pantaray_agents.utils.trace_context import TraceContextManager

# Held until each check ends: the loop keeps only weak references to tasks.
_CHECKS: set[asyncio.Task[None]] = set()


def request_todo_check_on_reply(
    *,
    user_id: str,
    suggestion_id: str,
    message: str,
    result: SubmitActionMessageResult,
) -> None:
    """The user's `message` on the suggestion opened the Action in `result`.

    A replayed send stores nothing new and asks nothing: its first send did.
    """

    if not (isinstance(result, StartedActionMessageResult) and result.inserted):
        return
    _start(
        user_id=user_id,
        suggestion_id=suggestion_id,
        run_id=result.message_id,
        message=message,
        action_id=result.action_id,
    )


def request_todo_check_on_good(*, user_id: str, suggestion_id: str) -> None:
    """The user just rated the suggestion good. The rating is not evidence that
    the work is done: the judgement reads only what Pantaray observed."""

    _start(
        user_id=user_id,
        suggestion_id=suggestion_id,
        run_id=str(uuid.uuid4()),
        message=None,
        action_id=None,
    )


def _start(
    *,
    user_id: str,
    suggestion_id: str,
    run_id: str,
    message: str | None,
    action_id: str | None,
) -> None:
    task = asyncio.get_running_loop().create_task(
        _check(
            user_id=user_id,
            suggestion_id=suggestion_id,
            run_id=run_id,
            message=message,
            action_id=action_id,
        ),
        name=f"todo-check:{run_id}",
    )
    _CHECKS.add(task)
    task.add_done_callback(_CHECKS.discard)


async def _check(
    *,
    user_id: str,
    suggestion_id: str,
    run_id: str,
    message: str | None,
    action_id: str | None,
) -> None:
    with TraceContextManager(user_id=user_id, local_job_id=f"todo-check-{run_id}"):
        await complete_todo_on_request(
            runner=await deps.get_insight_agent(),
            user_id=user_id,
            suggestion_id=suggestion_id,
            run_id=run_id,
            user_message=message,
            started_action_id=action_id,
        )
