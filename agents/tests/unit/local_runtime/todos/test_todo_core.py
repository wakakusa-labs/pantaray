from __future__ import annotations

from dataclasses import replace
from zoneinfo import ZoneInfo

import pytest

from pantaray_agents.local_runtime.todos.core import (
    CheckSet,
    Rejected,
    answer_deletion,
    create_todo,
    delete_by_user,
    open_suggestion,
    purge_due,
    report_progress,
    request_deletion,
    restore,
    set_check,
    set_start,
)
from pantaray_agents.local_runtime.todos.model import (
    ActionConversation,
    ActiveRun,
    AiReport,
    DeletionRequest,
    NoConversation,
    RecurrenceOrigin,
    SuggestionConversation,
    SuggestionOrigin,
    Todo,
    TodoAuthor,
    TodoCheck,
    TodoConversation,
    TodoDeletion,
    TodoDue,
    WrittenOrigin,
)

from .support import NEXT_WEEK, PREVIOUS_WEEK, WEEK, WEEKLY_DUE, make_todo

TOKYO = ZoneInfo("Asia/Tokyo")
NOW = "2026-11-04T09:00:00.000Z"
LATER = "2026-11-05T09:00:00.000Z"
DELETED = TodoDeletion(by="user", at="2026-11-04T00:00:00.000Z")
PENDING = DeletionRequest(
    request_id="req-1", reason="Duplicate", requested_at=NOW, state="pending"
)
DECLINED = replace(PENDING, state="declined")


def _create(text: str) -> object:
    return create_todo(
        todo_id="todo-1",
        text=text,
        author="user",
        origin=WrittenOrigin(),
        project_id=None,
        organization_id=None,
        starts_on="2026-11-05",
        due=None,
        now=NOW,
    )


@pytest.mark.parametrize("text", ["", "   ", "first\nsecond", "a\rb", "a\u2028b"])
def test_create_rejects_text_that_is_not_one_line(text: str) -> None:
    assert _create(text) == Rejected("invalid_text")


def test_create_trims_the_text_and_keeps_the_start_date() -> None:
    created = _create("  Send the quote \n")

    assert isinstance(created, Todo)
    assert (created.text, created.starts_on) == ("Send the quote", "2026-11-05")


def _set(todo: Todo, *, by: TodoAuthor, checked: bool, now: str = NOW) -> CheckSet:
    result = set_check(todo, by=by, checked=checked, now=now, zone=TOKYO)
    assert isinstance(result, CheckSet)
    return result


@pytest.mark.parametrize("checked_by", ["ai", "user"])
def test_only_the_user_can_remove_a_check(checked_by: TodoAuthor) -> None:
    todo = make_todo(check=TodoCheck(by=checked_by, at=NOW))

    rejected = set_check(todo, by="ai", checked=False, now=LATER, zone=TOKYO)

    assert rejected == Rejected("ai_cannot_uncheck")
    assert _set(todo, by="user", checked=False).todo.check is None


def test_checking_again_keeps_who_checked_first() -> None:
    todo = _set(make_todo(), by="user", checked=True).todo

    again = _set(todo, by="ai", checked=True, now=LATER)

    assert again.todo.check == TodoCheck(by="user", at=NOW)


@pytest.mark.parametrize(
    ("by", "checked"), [("user", True), ("user", False), ("ai", True)]
)
def test_deleted_todo_cannot_be_checked_or_unchecked(
    by: TodoAuthor, checked: bool
) -> None:
    todo = make_todo(deletion=DELETED, check=TodoCheck(by="ai", at=NOW))

    result = set_check(todo, by=by, checked=checked, now=LATER, zone=TOKYO)

    assert result == Rejected("deleted")


@pytest.mark.parametrize(
    ("starts_on", "checked_at", "expected"),
    [
        (WEEK, NOW, (NEXT_WEEK, "2026-11-15")),
        (WEEK, "2026-11-08T05:00:00.000Z", (NEXT_WEEK, "2026-11-15")),
        # Sunday 11-29 in Tokyo, still 11-28 in UTC: 11-29 itself is not later.
        (WEEK, "2026-11-28T15:30:00.000Z", ("2026-11-30", "2026-12-06")),
        (PREVIOUS_WEEK, "2026-11-20T03:00:00.000Z", (NEXT_WEEK, "2026-11-22")),
        ("2026-11-04", NOW, ("2026-11-11", "2026-11-15")),
        (None, NOW, (None, "2026-11-15")),
    ],
    ids=[
        "before-due",
        "on-due-date",
        "three-weeks-late",
        "keeps-start-offset",
        "mid-week-start",
        "no-start-stays-unset",
    ],
)
def test_next_instance_is_the_first_occurrence_due_after_the_check(
    starts_on: str | None, checked_at: str, expected: tuple[str | None, str]
) -> None:
    todo = make_todo(author="ai", starts_on=starts_on, due=WEEKLY_DUE)

    next_todo = _set(todo, by="user", checked=True, now=checked_at).next_todo

    assert next_todo is not None and next_todo.todo_id != "todo-1"
    assert next_todo == make_todo(
        todo_id=next_todo.todo_id,
        author="ai",
        origin=RecurrenceOrigin(previous_todo_id="todo-1"),
        starts_on=expected[0],
        due=TodoDue(date=expected[1], repeat="weekly"),
        created_at=checked_at,
    )


def test_only_weekly_todos_recur_and_rechecking_yields_the_same_next_id() -> None:
    todo = make_todo(due=WEEKLY_DUE)
    first = _set(todo, by="user", checked=True)
    unchecked = _set(first.todo, by="user", checked=False)
    second = _set(unchecked.todo, by="user", checked=True, now=LATER)
    other = _set(replace(todo, todo_id="todo-2"), by="user", checked=True)

    assert unchecked.next_todo is None
    assert first.next_todo and second.next_todo and other.next_todo
    assert second.next_todo.todo_id == first.next_todo.todo_id
    assert other.next_todo.todo_id != first.next_todo.todo_id
    one_off = make_todo(due=TodoDue(date="2026-11-08", repeat="none"))
    assert _set(one_off, by="user", checked=True).next_todo is None


def test_deleted_todo_refuses_a_report_and_a_second_user_deletion() -> None:
    todo = make_todo(deletion=DELETED)
    report = AiReport(kind="partial", note="Drafted", run_id="run-1", at=NOW)

    assert report_progress(todo, report) == Rejected("deleted")
    assert delete_by_user(todo, now=NOW) == Rejected("already_deleted")


def test_only_an_approved_request_deletes_and_keep_declines_it() -> None:
    requested = request_deletion(make_todo(), request_id="req-1", reason="x", now=NOW)
    assert isinstance(requested, Todo) and requested.deletion is None

    deleted = answer_deletion(
        requested, request_id="req-1", answer="approve", now=LATER
    )

    kept = answer_deletion(requested, request_id="req-1", answer="keep", now=LATER)

    assert isinstance(deleted, Todo) and isinstance(kept, Todo)
    assert deleted.deletion == TodoDeletion(by="ai_approved_by_user", at=LATER)
    assert (kept.deletion, kept.deletion_request) == (
        None,
        replace(DECLINED, reason="x"),
    )


def test_a_request_pending_when_the_user_deleted_cannot_delete_after_restore() -> None:
    deleted = delete_by_user(make_todo(deletion_request=PENDING), now=NOW)
    assert isinstance(deleted, Todo)
    restored = restore(deleted, now=LATER)
    assert isinstance(restored, Todo)

    assert answer_deletion(
        restored, request_id="req-1", answer="approve", now=LATER
    ) == Rejected("stale_request")
    declined = delete_by_user(make_todo(deletion_request=DECLINED), now=NOW)
    assert isinstance(declined, Todo) and declined.deletion_request == DECLINED


@pytest.mark.parametrize("by", ["ai", "user"])
def test_a_check_answers_a_pending_request_so_it_cannot_delete_the_done_todo(
    by: TodoAuthor,
) -> None:
    done = _set(make_todo(deletion_request=PENDING), by=by, checked=True).todo

    assert done.deletion_request is None
    assert answer_deletion(
        done, request_id="req-1", answer="approve", now=LATER
    ) == Rejected("stale_request")
    kept = _set(make_todo(deletion_request=DECLINED), by=by, checked=True).todo
    assert kept.deletion_request == DECLINED


@pytest.mark.parametrize(
    ("todo", "expected"),
    [
        pytest.param(make_todo(deletion_request=PENDING), "already_pending"),
        pytest.param(make_todo(deletion_request=DECLINED), "declined_before"),
        pytest.param(make_todo(deletion=DELETED), "deleted"),
    ],
)
def test_request_deletion_refusals(todo: Todo, expected: str) -> None:
    rejected = request_deletion(todo, request_id="req-2", reason="Again", now=LATER)

    assert rejected == Rejected(expected)


@pytest.mark.parametrize(
    ("todo", "request_id"),
    [
        pytest.param(make_todo(deletion_request=PENDING), "req-0", id="other-request"),
        pytest.param(make_todo(), "req-1", id="no-request"),
        pytest.param(make_todo(deletion_request=DECLINED), "req-1", id="already-kept"),
        pytest.param(
            make_todo(deletion_request=PENDING, deletion=DELETED),
            "req-1",
            id="user-deleted-meanwhile",
        ),
    ],
)
def test_answer_to_a_request_that_is_not_pending_is_stale(
    todo: Todo, request_id: str
) -> None:
    rejected = answer_deletion(todo, request_id=request_id, answer="approve", now=LATER)

    assert rejected == Rejected("stale_request")


def test_restore_and_purge_switch_exactly_thirty_days_after_deletion() -> None:
    todo = make_todo(deletion=DELETED)
    before, at = "2026-12-03T23:59:59.999Z", "2026-12-04T00:00:00.000Z"

    restored = restore(todo, now=before)

    assert isinstance(restored, Todo) and restored.deletion is None
    assert restore(todo, now=at) == Rejected("expired")
    assert (purge_due(todo, now=before), purge_due(todo, now=at)) == (False, True)
    assert restore(make_todo(), now=NOW) == Rejected("not_deleted")
    assert not purge_due(make_todo(), now="2027-12-04T00:00:00.000Z")


_TODAY = "2026-11-04"
_RUNNING = ActionConversation("action-1", ActiveRun("run-2"))


@pytest.mark.parametrize(
    ("todo", "conversation", "starts_on", "deferred_run_id"),
    [
        # Past today, or unset, started work is put back from its latest run.
        (make_todo(), _RUNNING, "2026-11-05", "run-2"),
        (make_todo(), _RUNNING, None, "run-2"),
        # Today or earlier leaves the work as it is.
        (make_todo(), _RUNNING, _TODAY, None),
        (make_todo(), _RUNNING, "2026-11-01", None),
        # A done TODO's work is over, and one not started has none.
        (make_todo(check=TodoCheck(by="ai", at="T")), _RUNNING, "2026-11-05", None),
        (make_todo(), NoConversation(), "2026-11-05", None),
        # Brought forward again, it keeps the run its work waits after.
        (make_todo(deferred_run_id="run-2"), _RUNNING, _TODAY, "run-2"),
    ],
)
def test_a_start_past_today_puts_started_work_back(
    todo: Todo,
    conversation: TodoConversation,
    starts_on: str | None,
    deferred_run_id: str | None,
) -> None:
    moved = set_start(todo, starts_on, conversation=conversation, today=_TODAY)

    assert isinstance(moved, Todo)
    assert (moved.starts_on, moved.deferred_run_id) == (starts_on, deferred_run_id)


OPENING = make_todo(author="ai", origin=SuggestionOrigin("sug-1", "opening"))
UNANSWERED = SuggestionConversation("sug-1", answered=False)


@pytest.mark.parametrize(
    ("todo", "conversation"),
    [
        # Done once its work is done, not by being looked at.
        (replace(OPENING, origin=SuggestionOrigin("sug-1", "work")), UNANSWERED),
        # A reply started an Action, whose work may still wait on Pantaray.
        (OPENING, ActionConversation("a-1", ActiveRun("run-1"))),
        (replace(OPENING, deletion=DELETED), UNANSWERED),
    ],
)
def test_opening_leaves_any_other_todo_as_it_is(
    todo: Todo, conversation: TodoConversation
) -> None:
    assert open_suggestion(
        todo, conversation=conversation, now=NOW, zone=TOKYO
    ) == CheckSet(todo=todo, next_todo=None)


def test_opening_a_weekly_todo_checks_it_and_adds_its_next_instance() -> None:
    opened = open_suggestion(
        replace(OPENING, due=WEEKLY_DUE), conversation=UNANSWERED, now=NOW, zone=TOKYO
    )

    assert opened.next_todo is not None
    assert opened.next_todo.origin == RecurrenceOrigin(previous_todo_id=OPENING.todo_id)
