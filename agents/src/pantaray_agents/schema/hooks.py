"""The hooks' HTTP shapes: the tasks Actions scheduled, and the owner's switch."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from pantaray_agents.hooks.definitions import MatchOp
from pantaray_agents.local_runtime.hooks.controls import StoppedReason, TurnResult


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class _View(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, from_attributes=True)


class HookFieldMatchResponse(_View):
    """One field of the event, matched as the user said yes to."""

    field: str
    op: MatchOp
    values: tuple[str, ...]


class TaskHookResponse(_View):
    """A task an Action scheduled with the user's yes in that conversation. It
    fires while ``enabled`` and not stopped: once ``at``, or ``every`` calendar
    unit or duration (``offset`` after each unit's start), or on each event
    ``on`` whose fields hold every field of ``match``; never after ``until``."""

    hook_id: str
    at: datetime | None
    every: str | None
    offset: str | None
    # None for a task that fires on time.
    on: str | None
    # Empty for a task that fires on time, and for an on task that hears
    # every event of its kind.
    match: tuple[HookFieldMatchResponse, ...]
    until: datetime | None
    message: str
    enabled: bool
    next_fire_at: datetime | None
    # None for a TODO's task.
    created_from_action_id: str | None
    # That conversation's TODO text; None when no TODO holds it.
    created_from_title: str | None
    # The conversation each fire continues; None starts a new one each time,
    # as the conversation of a new TODO with the title, in the place named.
    target_action_id: str | None
    title: str | None
    organization_id: str | None
    project_id: str | None
    # None while the latest turn has not ended.
    last_result: TurnResult | None
    failure_count: int
    # Set when failures in a row stopped the task; enabling it clears them.
    stopped_reason: StoppedReason | None


class HookListResponse(_View):
    hooks: tuple[TaskHookResponse, ...]
    # Whether recording runs, so the tasks that fire on an event see it now.
    recording_ready: bool
    # The mail and chat services whose new messages the last checks read, by
    # the name a task's service match uses; None before any check.
    watched_message_services: tuple[str, ...] | None


class HookEnabledRequest(_Request):
    enabled: bool
