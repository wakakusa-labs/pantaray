"""The make stage's ``schedule_followup``: a later turn a Suggestion sets up
with the TODO it becomes, so the work carries on then without waiting for the
user's reply.

Each call is reviewed as the Action's scheduled tasks are (#775's approval
review), with the Suggestion in place of the user's messages: a follow-up whose
turns would send, publish or act through the user's accounts is not set up.
The ones set up are saved with the TODO and told to the user in the message.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Final, cast

from pantaray_agents.hooks.definitions import HookDefinitionError
from pantaray_agents.local_runtime.hooks.states import first_fire_after
from pantaray_agents.local_runtime.hooks.tasks import Task, trigger_json
from pantaray_agents.local_runtime.hooks.todo_tasks import todo_task_id
from pantaray_agents.local_runtime.hooks.trigger_args import (
    TASK_INSTANT_SCHEMA,
    TASK_TEXT_SCHEMA,
    TASK_TRIGGER_SCHEMA,
    TriggerArg,
    check_task_times,
    stored_trigger,
    task_from_args,
)
from pantaray_agents.local_runtime.todos.writes import suggestion_todo_id
from pantaray_agents.local_runtime.tooling.approval_review import (
    ApprovalReviewRequest,
    ApprovalReviewVerdict,
    PendingScheduledTask,
    RequestTextNotByUser,
)
from pantaray_agents.schema.agent.base import JSONValue
from pantaray_agents.schema.agent.suggestion import SuggestionFollowup
from pantaray_agents.tools.contract import (
    ReactToolCall,
    ReactToolDefinition,
    ReactToolResult,
    ToolConcurrency,
    react_tool_response_schema,
    tool_error_response,
)
from pantaray_agents.utils.local_time import describe_local_time, local_zone_name
from pantaray_agents.utils.timestamps import iso_z

SCHEDULE_FOLLOWUP_TOOL_NAME: Final = "schedule_followup"

# The approval review of one pending follow-up; None when it gave no verdict.
type FollowupReview = Callable[
    [ApprovalReviewRequest], Awaitable[ApprovalReviewVerdict | None]
]

_DESCRIPTION: Final = (
    "Set up a later turn for the new goal's TODO: Pantaray sends message as "
    "the next turn of the TODO's conversation when the trigger fires, opening "
    "the conversation if the user has not replied yet, until the TODO is "
    "checked off or deleted. Triggers, by kind: at for one time; every, with "
    "offset, to repeat, where every is a calendar unit (hour, day, week, "
    "month, quarter) that fires at the unit's start on local time plus offset, "
    'or a duration (30m, 2h, 3d); so every day at 08:30 is every "day" with '
    'offset "510m". on "activity" fires when a window the user\'s computer '
    'records starts to match; on "microphone" when an app keeps using the '
    'microphone; on "message" when a matching message from someone else '
    "arrives in a connected mail or chat service. Times are ISO 8601 with "
    "their offset. Nothing fires at or after until. Each call is checked "
    "first: one whose turns would send, publish or act through the user's "
    "accounts is not set up, and the result says why. Write message so it "
    "stands on its own when it arrives, as the work that turn does and the "
    "result it gives the user."
)


class SuggestionFollowups:
    """The follow-ups one Suggestion's make stage set up, in order."""

    def __init__(
        self,
        *,
        suggestion_id: str,
        offer: str,
        review: FollowupReview,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._todo_id = suggestion_todo_id(suggestion_id)
        self._offer = offer
        self._review = review
        self._now = now
        self.scheduled: list[SuggestionFollowup] = []

    def definition(self) -> ReactToolDefinition:
        properties: dict[str, JSONValue] = {
            "trigger": TASK_TRIGGER_SCHEMA,
            "until": {**TASK_INSTANT_SCHEMA, "type": ["string", "null"]},
            "message": TASK_TEXT_SCHEMA,
        }
        return ReactToolDefinition(
            name=SCHEDULE_FOLLOWUP_TOOL_NAME,
            description=_DESCRIPTION,
            request_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": properties,
                "required": list(properties),
            },
            response_schema=react_tool_response_schema(
                success_schema={
                    "type": "object",
                    "properties": {
                        "status": {
                            "enum": ["scheduled", "already_scheduled", "not_scheduled"]
                        },
                        "first_run": {"type": ["string", "null"]},
                        "reason": {"type": ["string", "null"]},
                    },
                    "required": ["status", "first_run", "reason"],
                    "additionalProperties": False,
                }
            ),
            execute=self._execute,
            # Each call is reviewed before the next is set beside it.
            concurrency=ToolConcurrency("sequential"),
        )

    async def _execute(self, call: ReactToolCall, step_number: int) -> ReactToolResult:
        del step_number
        args = cast("dict[str, JSONValue]", call.tool_args)
        now = self._now()
        try:
            task = task_from_args(
                todo_task_id(self._todo_id, len(self.scheduled)),
                cast("TriggerArg", args["trigger"]),
                cast("str | None", args["until"]),
                str(args["message"]),
            )
            check_task_times(task, now=now)
        except HookDefinitionError as exc:
            return tool_error_response(
                tool_name=call.tool_name,
                error_code="INVALID_FOLLOWUP",
                message=str(exc),
            )
        until = task.schedule.until
        definition = (
            trigger_json(task.schedule),
            None if until is None else iso_z(until),
            task.message,
        )
        # As a conversation keeps one task of a definition: no second one.
        if any(
            (followup.trigger_json, followup.until, followup.message) == definition
            for followup in self.scheduled
        ):
            return _result(
                call,
                status="already_scheduled",
                first_run=None,
                reason="The same follow-up is already set up.",
            )
        verdict = await self._review(self._review_request(task))
        if verdict is None or verdict.decision != "allow":
            return _result(
                call,
                status="not_scheduled",
                first_run=None,
                reason=(
                    "The check gave no answer; it is not set up."
                    if verdict is None
                    else verdict.reason
                ),
            )
        first = first_fire_after(task.trigger, now)
        first_run = (
            None if first is None else describe_local_time(first, local_zone_name())
        )
        self.scheduled.append(
            SuggestionFollowup(
                trigger_json=definition[0],
                until=definition[1],
                message=definition[2],
                first_run=first_run,
            )
        )
        return _result(call, status="scheduled", first_run=first_run, reason=None)

    def _review_request(self, task: Task) -> ApprovalReviewRequest:
        until = task.schedule.until
        return ApprovalReviewRequest(
            conversation=(),
            request_text_not_by_user=RequestTextNotByUser(
                source="suggestion", text=self._offer, declined=False
            ),
            operation=PendingScheduledTask(
                trigger=stored_trigger(task),
                until=None if until is None else iso_z(until),
                send_to="this_session",
                title=None,
                organization=None,
                project=None,
                message=task.message,
                replaces=None,
                resumes=False,
            ),
            workspace_folders=(),
        )


def _result(
    call: ReactToolCall, *, status: str, first_run: str | None, reason: str | None
) -> ReactToolResult:
    return ReactToolResult(
        tool_name=call.tool_name,
        status="success",
        output={"status": status, "first_run": first_run, "reason": reason},
    )


def describe_followups(followups: tuple[SuggestionFollowup, ...]) -> str:
    """The follow-ups as the writer tells the user of them."""

    if not followups:
        return "none"
    return "\n".join(
        f"- First run: {followup.first_run or 'when its event happens'}; "
        f"trigger: {followup.trigger_json}; until: {followup.until or 'no end'}; "
        f"does: {followup.message}"
        for followup in followups
    )


__all__ = [
    "SCHEDULE_FOLLOWUP_TOOL_NAME",
    "FollowupReview",
    "SuggestionFollowups",
    "describe_followups",
]
