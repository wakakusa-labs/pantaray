"""A task's trigger, end and message as a tool takes them: the trigger's JSON
schema, and the task they describe, checked to fire as meant.

The Action's create_hook takes them; so does any other tool that sets a task
up, so the trigger reads the same wherever it was written.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Final, Literal, TypedDict

from pantaray_agents.hooks.definitions import FieldMatch, HookDefinitionError, MatchOp
from pantaray_agents.schema.agent.base import JSONValue
from pantaray_agents.utils.local_time import describe_local_time, local_zone_name

from .events import (
    USER_HOOK_EVENT_FIELDS,
    USER_HOOK_EVENTS_HELD_BACK,
    USER_HOOK_EVENTS_MATCHING_ALL,
)
from .states import first_fire_after
from .tasks import AGAIN_AFTER_MAX, Task, TaskSchedule, build_task, trigger_json

TASK_INSTANT_SCHEMA: Final[dict[str, JSONValue]] = {
    "type": "string",
    "format": "date-time",
    "minLength": 1,
}
TASK_TEXT_SCHEMA: Final[dict[str, JSONValue]] = {
    "type": "string",
    "minLength": 1,
    "pattern": r"\S",
}


class _MatchArg(TypedDict):
    field: str
    op: MatchOp
    values: list[str]


class TriggerArg(TypedDict, total=False):
    kind: Literal["at", "every", "on"]
    at: str
    every: str
    offset: str | None
    on: str
    # Left out where the event hears every one.
    match: list[_MatchArg]
    # Only, and always, for an event of USER_HOOK_EVENTS_HELD_BACK.
    again_after_minutes: int


def _on_trigger(event: str) -> dict[str, JSONValue]:
    """The on shape for one event: its match names that event's fields, and
    may be left out or empty only where the event hears every one."""

    any_match = event in USER_HOOK_EVENTS_MATCHING_ALL
    match: dict[str, JSONValue] = {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "field": {"enum": [*sorted(USER_HOOK_EVENT_FIELDS[event])]},
                "op": {"enum": ["equals", "contains"]},
                "values": {"type": "array", "minItems": 1, "items": TASK_TEXT_SCHEMA},
            },
            "required": ["field", "op", "values"],
            "additionalProperties": False,
        },
    }
    if not any_match:
        match["minItems"] = 1
    properties: dict[str, JSONValue] = {
        "kind": {"const": "on"},
        "on": {"const": event},
        "match": match,
    }
    required: list[JSONValue] = ["kind", "on"] if any_match else ["kind", "on", "match"]
    if event in USER_HOOK_EVENTS_HELD_BACK:
        properties["again_after_minutes"] = {
            "type": "integer",
            "minimum": 0,
            "maximum": int(AGAIN_AFTER_MAX.total_seconds()) // 60,
        }
        required.append("again_after_minutes")
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


# The shapes, told apart by kind, and the on shapes by on, so that a provider
# can check the branches are disjoint.
TASK_TRIGGER_SCHEMA: Final[dict[str, JSONValue]] = {
    "oneOf": [
        {
            "type": "object",
            "properties": {"kind": {"const": "at"}, "at": TASK_INSTANT_SCHEMA},
            "required": ["kind", "at"],
            "additionalProperties": False,
        },
        {
            "type": "object",
            "properties": {
                "kind": {"const": "every"},
                "every": {
                    "type": "string",
                    "pattern": r"^(hour|day|week|month|quarter|[0-9]+[smhd])$",
                },
                "offset": {"type": ["string", "null"], "pattern": r"^[0-9]+[smhd]$"},
            },
            "required": ["kind", "every"],
            "additionalProperties": False,
        },
        *(_on_trigger(event) for event in sorted(USER_HOOK_EVENT_FIELDS)),
    ]
}


def task_from_args(
    hook_id: str, trigger: TriggerArg, until: str | None, message: str
) -> Task:
    """The task the arguments describe; the schema has fixed their shapes.

    Raises:
        HookDefinitionError: they do not make a task that can fire.
    """

    end = None if until is None else _parse_instant(until, "until")
    return build_task(hook_id, _schedule(trigger, end), message)


def stored_trigger(task: Task) -> dict[str, JSONValue]:
    """The trigger as stored, in the shape the tools take it."""

    trigger: dict[str, JSONValue] = json.loads(trigger_json(task.schedule))
    kind = next(key for key in ("at", "every", "on") if key in trigger)
    return {"kind": kind, **trigger}


def check_task_times(task: Task, *, now: datetime) -> None:
    """Refuse a task that would never run: its time or end has passed, or its
    first run would come at or after its end.

    Raises:
        HookDefinitionError: it would never run.
    """

    schedule = task.schedule
    if schedule.at is not None and schedule.at <= now:
        raise HookDefinitionError("at is not in the future.")
    if schedule.until is None:
        return
    if schedule.until <= now:
        raise HookDefinitionError("until is not in the future.")
    # The first fire the approval would set: one at or after until never comes.
    first = first_fire_after(task.trigger, now)
    if first is not None and first >= schedule.until:
        raise HookDefinitionError(
            f"The first run, {describe_local_time(first, local_zone_name())}, is "
            "not before until, so it would never run. Move until later or the "
            "first run earlier."
        )


def _schedule(trigger: TriggerArg, until: datetime | None) -> TaskSchedule:
    if trigger["kind"] == "on":
        return TaskSchedule(
            at=None,
            every=None,
            offset=None,
            until=until,
            on=trigger["on"],
            match=tuple(
                FieldMatch(field=m["field"], op=m["op"], values=tuple(m["values"]))
                for m in trigger.get("match", ())
            ),
            again_after=None
            if (minutes := trigger.get("again_after_minutes")) is None
            else timedelta(minutes=minutes),
        )
    if trigger["kind"] == "at":
        return TaskSchedule(
            at=_parse_instant(trigger["at"], "trigger.at"),
            every=None,
            offset=None,
            until=until,
            on=None,
        )
    every, offset = trigger["every"], trigger.get("offset")
    if offset is not None and every[0].isdigit():
        raise HookDefinitionError("offset goes only with a calendar unit in every.")
    return TaskSchedule(at=None, every=every, offset=offset, until=until, on=None)


def _parse_instant(value: str, key: str) -> datetime:
    try:
        instant = datetime.fromisoformat(value)
    except ValueError as exc:
        raise HookDefinitionError(f"{key} is not an ISO 8601 date and time.") from exc
    if instant.utcoffset() is None:
        raise HookDefinitionError(f"{key} needs its offset, such as +09:00.")
    return instant


__all__ = [
    "TASK_INSTANT_SCHEMA",
    "TASK_TEXT_SCHEMA",
    "TASK_TRIGGER_SCHEMA",
    "TriggerArg",
    "check_task_times",
    "stored_trigger",
    "task_from_args",
]
