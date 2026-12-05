"""What a TODO row shows and whether the pickup should start work on it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, assert_never

from pantaray_agents.local_runtime.todos.model import (
    ActionConversation,
    ActiveRun,
    AiReport,
    ApprovalPendingRun,
    EndedRun,
    LocalDate,
    NoConversation,
    SuggestionConversation,
    Todo,
    TodoAuthor,
    TodoConversation,
    TodoId,
)


@dataclass(frozen=True, slots=True)
class Done:
    by: TodoAuthor
    at: str
    kind: Literal["done"] = "done"


@dataclass(frozen=True, slots=True)
class Working:
    note: str | None
    kind: Literal["working"] = "working"


@dataclass(frozen=True, slots=True)
class Waiting:
    reason: Literal["approval", "reply"]
    note: str | None
    kind: Literal["waiting"] = "waiting"


@dataclass(frozen=True, slots=True)
class Partial:
    note: str | None
    kind: Literal["partial"] = "partial"


@dataclass(frozen=True, slots=True)
class Stopped:
    outcome: Literal["failed", "canceled"]
    kind: Literal["stopped"] = "stopped"


@dataclass(frozen=True, slots=True)
class HandedOver:
    """A Suggestion's TODO Pantaray has nothing left on: the user's from here."""

    kind: Literal["handed_over"] = "handed_over"


@dataclass(frozen=True, slots=True)
class NotStarted:
    # `scheduled`: its start date, which the view carries, has not come yet.
    # `unscheduled`: it has no start date, so the AI waits for the user to set one.
    reason: Literal["scheduled", "unscheduled", "starting"]
    kind: Literal["not_started"] = "not_started"


type TodoDisplayState = (
    Done | Working | Waiting | Partial | Stopped | HandedOver | NotStarted
)


@dataclass(frozen=True, slots=True)
class StartWritten:
    todo_id: TodoId
    kind: Literal["start_written"] = "start_written"


@dataclass(frozen=True, slots=True)
class ContinueAiTodo:
    todo_id: TodoId
    kind: Literal["continue_ai_todo"] = "continue_ai_todo"


@dataclass(frozen=True, slots=True)
class ContinueDeferred:
    """The next turn of the conversation whose work the user put back to today."""

    todo_id: TodoId
    action_id: str
    deferred_run_id: str
    kind: Literal["continue_deferred"] = "continue_deferred"


type PickupTarget = StartWritten | ContinueAiTodo | ContinueDeferred


def display_state(
    todo: Todo, conversation: TodoConversation, today: LocalDate
) -> TodoDisplayState:
    if todo.check is not None:
        return Done(by=todo.check.by, at=todo.check.at)
    match conversation:
        case ActionConversation() if _deferred(todo, conversation):
            return _not_started(todo, today)
        case ActionConversation():
            return _action_state(todo, conversation)
        case SuggestionConversation(answered=answered):
            return _suggestion_state(todo, answered)
        case NoConversation():
            return _not_started(todo, today)
        case _:
            assert_never(conversation)


def _deferred(todo: Todo, conversation: ActionConversation) -> bool:
    """Whether the work waits for the start the user moved it to: nothing ran
    since the run it was put back from, and that run has ended. Until the stop
    lands, the run shows as it is."""

    run = conversation.latest_run
    return todo.deferred_run_id == run.run_id and isinstance(run, EndedRun)


def _action_state(todo: Todo, conversation: ActionConversation) -> TodoDisplayState:
    run = conversation.latest_run
    # Only the latest run's report counts: after the user replies, a stale
    # "needs your reply" from the run before must not outlive the next run.
    report = todo.ai_report
    if report is not None and report.run_id != run.run_id:
        report = None
    note = None if report is None else report.note
    match run:
        case ActiveRun():
            return Working(note=note)
        case ApprovalPendingRun():
            return Waiting(reason="approval", note=note)
        case EndedRun(outcome="error"):
            return Stopped(outcome="failed")
        case EndedRun(outcome="canceled"):
            return Stopped(outcome="canceled")
        case EndedRun():
            if report is None:
                return Partial(note=run.answer_line)
            return _reported_state(report)
        case _:
            assert_never(run)


def _suggestion_state(todo: Todo, answered: bool) -> TodoDisplayState:
    report = todo.ai_report
    if report is None:
        # The Suggestion left nothing for Pantaray to carry on, so nothing
        # waits on the user either: the TODO is theirs to check after looking.
        return HandedOver()
    # Nothing starts this work but the user's answer; once they dismissed the
    # Suggestion, its work stays where it stopped.
    if report.kind == "continue" and not answered:
        return Waiting(reason="approval", note=report.note)
    return _reported_state(report)


def _reported_state(report: AiReport) -> TodoDisplayState:
    if report.kind == "needs_user":
        return Waiting(reason="reply", note=report.note)
    return Partial(note=report.note)


def _not_started(todo: Todo, today: LocalDate) -> NotStarted:
    if todo.starts_on is None:
        return NotStarted(reason="unscheduled")
    if todo.starts_on > today:
        return NotStarted(reason="scheduled")
    return NotStarted(reason="starting")


def _due_to_start(todo: Todo, today: LocalDate) -> bool:
    """Open, and its start has come: the user did not set it aside."""

    return (
        todo.check is None
        and todo.deletion is None
        and todo.starts_on is not None
        and todo.starts_on <= today
    )


def takes_unasked_turn(
    todo: Todo, conversation: ActionConversation, today: LocalDate
) -> bool:
    """Whether Pantaray may send the TODO's started conversation a turn the
    user did not ask for now: the pickup's own rule for when the work goes
    on, except that work put back to its start goes on through the pickup."""

    return _due_to_start(todo, today) and not _deferred(todo, conversation)


def pickup_target(
    todo: Todo, conversation: TodoConversation, today: LocalDate
) -> PickupTarget | None:
    if not _due_to_start(todo, today):
        return None
    if isinstance(conversation, ActionConversation):
        if not _deferred(todo, conversation):
            return None
        return ContinueDeferred(
            todo_id=todo.todo_id,
            action_id=conversation.action_id,
            deferred_run_id=conversation.latest_run.run_id,
        )
    # A Suggestion's TODO is worked on in the Suggestion's own conversation,
    # which only the user's approval or reply opens.
    if todo.origin.kind == "suggestion":
        return None
    if todo.author == "user":
        return StartWritten(todo_id=todo.todo_id)
    return ContinueAiTodo(todo_id=todo.todo_id)
