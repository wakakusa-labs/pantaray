"""Progress toward goals, counted from progress records and checked TODOs.

No number here comes from a model: each is a count, sum, ratio or date of the
records and TODOs whose ids travel with it. Where there is nothing to count,
the view says so instead of showing a number.
"""

from __future__ import annotations

import calendar
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final, Literal
from zoneinfo import ZoneInfo

from pantaray_agents.local_runtime.todos.model import LocalDate, TodoId
from pantaray_agents.local_runtime.todos.week import local_date_at, shift_days
from pantaray_agents.utils.timestamps import parse_iso8601_utc

type PeriodKind = Literal["day", "month"]

# The pace comes from the last four weeks, so a weekly rhythm evens out and an
# old burst no longer drives the projection.
PACE_WINDOW_DAYS: Final = 28
# Fewer records than this in the window is one or two events, not a pace.
PACE_MIN_RECORDS: Final = 3
# A projected date a century out tells the user only that the pace is far too
# slow, and far later dates are not representable at all.
PROJECTION_HORIZON_DAYS: Final = 100 * 365


@dataclass(frozen=True, slots=True)
class GoalTarget:
    """How much, in which unit: the records in this unit count toward it."""

    quantity: float
    unit: str


@dataclass(frozen=True, slots=True)
class Goal:
    """The user's goal for a project, in words, as a target, or both; the AI
    never writes one."""

    project_id: str
    text: str | None
    target: GoalTarget | None
    deadline: LocalDate | None
    set_at: str  # when it was first set; records count from here


@dataclass(frozen=True, slots=True)
class UserEvidence:
    """The user wrote the record; they are its evidence."""

    kind: Literal["user"] = "user"


@dataclass(frozen=True, slots=True)
class ActionStepsEvidence:
    """Successful tool steps of the Action run that wrote the record."""

    action_id: str
    step_ids: tuple[str, ...]
    kind: Literal["action_steps"] = "action_steps"


type RecordEvidence = UserEvidence | ActionStepsEvidence


@dataclass(frozen=True, slots=True)
class ProgressRecord:
    record_id: str
    todo_id: TodoId
    project_id: str | None  # the TODO's project now
    quantity: float
    unit: str
    note: str
    evidence: RecordEvidence
    recorded_at: str


@dataclass(frozen=True, slots=True)
class CheckedTodo:
    todo_id: TodoId
    project_id: str | None
    text: str
    checked_at: str


@dataclass(frozen=True, slots=True)
class PeriodRow:
    """One day or month: what was recorded and checked in it."""

    start: LocalDate
    end: LocalDate
    record_ids: tuple[str, ...]
    checked: tuple[CheckedTodo, ...]  # always shown, with or without a goal


@dataclass(frozen=True, slots=True)
class TooFewRecords:
    window_start: LocalDate
    record_ids: tuple[str, ...]  # fewer than PACE_MIN_RECORDS
    kind: Literal["too_few_records"] = "too_few_records"


@dataclass(frozen=True, slots=True)
class Reached:
    kind: Literal["reached"] = "reached"


@dataclass(frozen=True, slots=True)
class Projected:
    """The window's sum per day, carried forward linearly to the target."""

    window_start: LocalDate  # through today
    record_ids: tuple[str, ...]
    per_day: float
    projected_on: LocalDate
    kind: Literal["projected"] = "projected"


@dataclass(frozen=True, slots=True)
class BeyondHorizon:
    """The window's pace reaches the target only after PROJECTION_HORIZON_DAYS."""

    window_start: LocalDate  # through today
    record_ids: tuple[str, ...]
    per_day: float
    kind: Literal["beyond_horizon"] = "beyond_horizon"


type Pace = TooFewRecords | Reached | Projected | BeyondHorizon


@dataclass(frozen=True, slots=True)
class NoGoal:
    project_id: str
    kind: Literal["no_goal"] = "no_goal"


@dataclass(frozen=True, slots=True)
class NoTarget:
    """A goal in words alone: there is nothing to count toward it."""

    goal: Goal
    kind: Literal["no_target"] = "no_target"


@dataclass(frozen=True, slots=True)
class NoRecords:
    goal: Goal
    # Records since the goal was set whose unit is not the goal's.
    other_unit_record_ids: tuple[str, ...]
    kind: Literal["no_records"] = "no_records"


@dataclass(frozen=True, slots=True)
class Measured:
    goal: Goal
    total: float  # the sum of `record_ids`' quantities
    share: float  # total / target; above 1 once exceeded
    record_ids: tuple[str, ...]
    other_unit_record_ids: tuple[str, ...]  # left out of the sum
    # Where a straight line from the set date to the deadline is today; None
    # without a deadline.
    expected_share: float | None
    deadline_passed: bool  # false without a deadline
    pace: Pace
    kind: Literal["measured"] = "measured"


type GoalProgress = NoGoal | NoTarget | NoRecords | Measured


@dataclass(frozen=True, slots=True)
class ProgressView:
    today: LocalDate
    period: PeriodKind
    # The first day of the month (day rows) or year (month rows).
    page_start: LocalDate
    rows: tuple[PeriodRow, ...]  # oldest first; see `period_bounds`
    goals: tuple[GoalProgress, ...]
    # Every record an id above names, newest first.
    records: tuple[ProgressRecord, ...]


def progress_view(
    *,
    period: PeriodKind,
    page_start: LocalDate,
    today: LocalDate,
    zone: ZoneInfo,
    goals: Mapping[str, Goal | None],
    records: Sequence[ProgressRecord],
    checked: Sequence[CheckedTodo],
) -> ProgressView:
    """`goals` holds, by project id, each project whose goal the view reports.

    `records` and `checked` are those of the TODOs the view covers; ones
    outside the rows or before a goal was set are left out here. The goals
    count up to `today` whichever page the rows show.
    """

    rows = tuple(
        _row(start, end, records=records, checked=checked, zone=zone)
        for start, end in period_bounds(period, page_start)
    )
    progress = tuple(
        NoGoal(project_id=project_id)
        if goal is None
        else _goal_progress(goal, records=records, today=today, zone=zone)
        for project_id, goal in goals.items()
    )
    named = {record_id for row in rows for record_id in row.record_ids}
    for item in progress:
        if isinstance(item, NoRecords | Measured):
            named.update(item.other_unit_record_ids)
        if isinstance(item, Measured):
            named.update(item.record_ids)
    return ProgressView(
        today=today,
        period=period,
        page_start=page_start,
        rows=rows,
        goals=progress,
        records=tuple(
            sorted(
                (record for record in records if record.record_id in named),
                key=lambda record: (record.recorded_at, record.record_id),
                reverse=True,
            )
        ),
    )


def page_start_of(period: PeriodKind, day: LocalDate) -> LocalDate:
    """The first day of the month (day rows) or year (month rows)
    holding `day`: any day of a page names that page."""

    parsed = date.fromisoformat(day)
    first = parsed.replace(month=1) if period == "month" else parsed
    return first.replace(day=1).isoformat()


def period_bounds(
    period: PeriodKind, page_start: LocalDate
) -> tuple[tuple[LocalDate, LocalDate], ...]:
    """The first and last day of each row of the page, oldest first.

    Month rows are the year's twelve months. Day rows cover the
    Monday-to-Sunday weeks that hold any day of the month, so they spill into
    the months either side: four to six weeks, as on a wall calendar.
    """

    first = date.fromisoformat(page_start)
    if period == "month":
        months = [first.replace(month=month) for month in range(1, 13)]
        return tuple(
            (month.isoformat(), _month_end(month).isoformat()) for month in months
        )
    last = _month_end(first)
    grid_start = first - timedelta(days=first.weekday())
    grid_end = last + timedelta(days=6 - last.weekday())
    return tuple(
        ((grid_start + timedelta(days=offset)).isoformat(),) * 2
        for offset in range((grid_end - grid_start).days + 1)
    )


def _month_end(first: date) -> date:
    return first.replace(day=calendar.monthrange(first.year, first.month)[1])


def _row(
    start: LocalDate,
    end: LocalDate,
    *,
    records: Sequence[ProgressRecord],
    checked: Sequence[CheckedTodo],
    zone: ZoneInfo,
) -> PeriodRow:
    return PeriodRow(
        start=start,
        end=end,
        record_ids=tuple(
            record.record_id
            for record in _newest_first(records)
            if start <= local_date_at(record.recorded_at, zone) <= end
        ),
        checked=tuple(
            todo
            for todo in sorted(
                checked, key=lambda todo: (todo.checked_at, todo.todo_id)
            )
            if start <= local_date_at(todo.checked_at, zone) <= end
        ),
    )


def _goal_progress(
    goal: Goal,
    *,
    records: Sequence[ProgressRecord],
    today: LocalDate,
    zone: ZoneInfo,
) -> NoTarget | NoRecords | Measured:
    target = goal.target
    if target is None:
        return NoTarget(goal=goal)
    set_at = parse_iso8601_utc(goal.set_at)
    since_set = [
        record
        for record in _newest_first(records)
        if record.project_id == goal.project_id
        and parse_iso8601_utc(record.recorded_at) >= set_at
    ]
    counted = [record for record in since_set if record.unit == target.unit]
    other_unit = tuple(
        record.record_id for record in since_set if record.unit != target.unit
    )
    if not counted:
        return NoRecords(goal=goal, other_unit_record_ids=other_unit)
    total = math.fsum(record.quantity for record in counted)
    set_on = local_date_at(goal.set_at, zone)
    return Measured(
        goal=goal,
        total=total,
        share=total / target.quantity,
        record_ids=tuple(record.record_id for record in counted),
        other_unit_record_ids=other_unit,
        expected_share=None
        if goal.deadline is None
        else _elapsed_share(set_on, goal.deadline, today),
        deadline_passed=goal.deadline is not None and today > goal.deadline,
        pace=_pace(
            target.quantity,
            counted,
            total=total,
            set_on=set_on,
            today=today,
            zone=zone,
        ),
    )


def _elapsed_share(set_on: LocalDate, deadline: LocalDate, today: LocalDate) -> float:
    total_days = (date.fromisoformat(deadline) - date.fromisoformat(set_on)).days
    if total_days <= 0:
        return 1.0
    elapsed = (date.fromisoformat(today) - date.fromisoformat(set_on)).days
    return min(1.0, max(0.0, elapsed / total_days))


def _pace(
    target: float,
    counted: Sequence[ProgressRecord],
    *,
    total: float,
    set_on: LocalDate,
    today: LocalDate,
    zone: ZoneInfo,
) -> Pace:
    if total >= target:
        return Reached()
    window_start = max(set_on, shift_days(today, -(PACE_WINDOW_DAYS - 1)))
    in_window = [
        record
        for record in counted
        if local_date_at(record.recorded_at, zone) >= window_start
    ]
    record_ids = tuple(record.record_id for record in in_window)
    if len(in_window) < PACE_MIN_RECORDS:
        return TooFewRecords(window_start=window_start, record_ids=record_ids)
    window_days = (date.fromisoformat(today) - date.fromisoformat(window_start)).days
    per_day = math.fsum(record.quantity for record in in_window) / (window_days + 1)
    days_left = (target - total) / per_day
    if days_left > PROJECTION_HORIZON_DAYS:
        return BeyondHorizon(
            window_start=window_start, record_ids=record_ids, per_day=per_day
        )
    return Projected(
        window_start=window_start,
        record_ids=record_ids,
        per_day=per_day,
        projected_on=(
            date.fromisoformat(today) + timedelta(days=math.ceil(days_left))
        ).isoformat(),
    )


def _newest_first(records: Sequence[ProgressRecord]) -> list[ProgressRecord]:
    return sorted(
        records, key=lambda record: (record.recorded_at, record.record_id), reverse=True
    )
