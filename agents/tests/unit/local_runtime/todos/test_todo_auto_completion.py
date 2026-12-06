"""Pantaray checking a TODO off on what it observed, and the user taking it back."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from pantaray_agents.local_runtime.runtime.action_message_models import (
    NewActionTarget,
)
from pantaray_agents.local_runtime.runtime.action_suggestion_reply import (
    insert_opening_assistant_message,
)
from pantaray_agents.local_runtime.todos import core
from pantaray_agents.local_runtime.todos.clock import TodoClock
from pantaray_agents.local_runtime.todos.core import Rejected
from pantaray_agents.local_runtime.todos.model import AutoCompletion, Todo, TodoDue
from pantaray_agents.local_runtime.todos.reads import read_todo, read_todo_revision
from pantaray_agents.local_runtime.todos.writes import (
    complete_todo_by_ai,
    create_todo_item,
    open_suggestion_todo,
    set_todo_check,
    suggestion_todo_id,
    update_todo,
)
from pantaray_agents.schema.todos import TodoView, todo_view

from .store_support import (
    NOW,
    TOKYO,
    USER,
    T,
    execute,
    seed_action,
    seed_suggestion,
    send_message,
)

SENT = "見積書を送付しました。"
BEFORE = "2026-11-04T02:00:00.000Z"
LATER = TodoClock(now="2026-11-04T04:00:00.000Z", zone=TOKYO)
AFTER_UNDO = "2026-11-04T04:30:00.000Z"
LATEST = TodoClock(now="2026-11-04T05:00:00.000Z", zone=TOKYO)


def _todo(client_todo_id: str = "c-1", due: TodoDue | None = None) -> str:
    created = create_todo_item(
        user_id=USER,
        client_todo_id=client_todo_id,
        project_id=None,
        organization_id=None,
        text="見積書を送る",
        starts_on=None,
        due=due,
        clock=NOW,
    )
    assert isinstance(created, Todo)
    return created.todo_id


def _complete(
    todo_id: str,
    *,
    run_id: str = "insight-1",
    quotes: tuple[str, ...] = (SENT,),
    judging_started_at: str = BEFORE,
    started_action_id: str | None = None,
    clock: TodoClock = NOW,
) -> AutoCompletion | Rejected[core.AutoCompletionRejection] | None:
    return complete_todo_by_ai(
        user_id=USER,
        todo_id=todo_id,
        run_id=run_id,
        reason="先方に見積書を送っています。",
        quotes=quotes,
        judging_started_at=judging_started_at,
        started_action_id=started_action_id,
        clock=clock,
    )


def _view(todo_id: str) -> TodoView:
    entry = read_todo(user_id=USER, todo_id=todo_id)
    assert entry is not None
    return todo_view(entry, today="2026-11-04")


def _uncheck(todo_id: str, clock: TodoClock = LATER) -> None:
    unchecked = set_todo_check(
        user_id=USER, todo_id=todo_id, by="user", checked=False, clock=clock
    )
    assert unchecked is not None and not isinstance(unchecked, Rejected)


def test_a_completion_checks_the_todo_and_shows_its_comment(db: Path) -> None:
    todo_id = _todo()
    revision = read_todo_revision(user_id=USER)

    completion = _complete(todo_id)

    assert isinstance(completion, AutoCompletion)
    view = _view(todo_id)
    assert view.state.kind == "done" and view.state.by == "ai"
    assert view.auto_completion is not None
    assert view.auto_completion.reason == "先方に見積書を送っています。"
    assert view.auto_completion.quotes == (SENT,)
    assert read_todo_revision(user_id=USER) > revision


@pytest.mark.parametrize("change", ["checked", "deleted", "asked_to_delete"])
def test_the_write_refuses_a_todo_that_changed_after_it_was_judged(
    db: Path, change: str
) -> None:
    todo_id = _todo()
    if change == "checked":
        set_todo_check(
            user_id=USER, todo_id=todo_id, by="user", checked=True, clock=NOW
        )
    elif change == "deleted":
        update_todo(
            user_id=USER,
            todo_id=todo_id,
            step=lambda todo: core.delete_by_user(todo, now=NOW.now),
        )
    else:
        update_todo(
            user_id=USER,
            todo_id=todo_id,
            step=lambda todo: core.request_deletion(
                todo, request_id="r-1", reason="済み", now=NOW.now
            ),
        )

    assert _complete(todo_id) == Rejected("not_completable")
    assert _view(todo_id).auto_completion is None


def test_a_weekly_todo_is_never_completed(db: Path) -> None:
    todo_id = _todo(due=TodoDue(date="2026-11-06", repeat="weekly"))

    assert _complete(todo_id) == Rejected("not_completable")


def test_a_running_conversation_blocks_it_unless_the_judged_message_started_it(
    db: Path,
) -> None:
    seed_suggestion(db, "s-1", "message_only")
    todo_id = suggestion_todo_id("s-1")
    execute(
        db,
        f"""INSERT INTO todo_items(todo_id, user_id, text, author, origin_kind,
          suggestion_id, starts_on, created_at) VALUES ('{todo_id}', '{USER}',
          '見積書を送る', 'ai', 'suggestion', 's-1', '2026-11-04', '{T}')""",
    )
    seed_action(db, "replied", message_id="m-1", status="processing", run="running")
    _reply(db, "replied", "s-1")

    assert _complete(todo_id) == Rejected("not_completable")
    assert isinstance(_complete(todo_id, started_action_id="replied"), AutoCompletion)


def test_unchecking_undoes_the_completion_and_hides_its_comment(db: Path) -> None:
    todo_id = _todo()
    _complete(todo_id)
    revision = read_todo_revision(user_id=USER)

    _uncheck(todo_id)

    entry = read_todo(user_id=USER, todo_id=todo_id)
    assert entry is not None
    assert [c.undone_at for c in entry.auto_completions] == [LATER.now]
    assert _view(todo_id).auto_completion is None
    assert read_todo_revision(user_id=USER) > revision


def test_after_an_undo_the_same_evidence_or_an_older_judgement_completes_nothing(
    db: Path,
) -> None:
    todo_id = _todo()
    _complete(todo_id)
    _uncheck(todo_id)

    # A judgement that began before the user's undo, though written after it.
    assert _complete(
        todo_id, run_id="insight-2", judging_started_at=NOW.now, clock=LATEST
    ) == Rejected("undone_since_judging")
    # The same excerpt, wrapped differently, does not count again.
    assert _complete(
        todo_id,
        run_id="insight-2",
        quotes=("見積書を\n送付しました。",),
        judging_started_at=AFTER_UNDO,
        clock=LATEST,
    ) == Rejected("no_new_quote")
    assert _view(todo_id).state.kind != "done"

    fresh = _complete(
        todo_id,
        run_id="insight-3",
        quotes=(SENT, "受領しました、ありがとうございます。"),
        judging_started_at=AFTER_UNDO,
        clock=LATEST,
    )
    assert isinstance(fresh, AutoCompletion)
    assert fresh.quotes == ("受領しました、ありがとうございます。",)
    shown = _view(todo_id).auto_completion
    assert shown is not None and shown.completion_id == fresh.completion_id


def test_a_reply_that_reopens_the_todo_undoes_its_completion(db: Path) -> None:
    seed_suggestion(db, "s-1", "message_only")
    todo_id = suggestion_todo_id("s-1")
    execute(
        db,
        f"""INSERT INTO todo_items(todo_id, user_id, text, author, origin_kind,
          suggestion_id, suggestion_completion, starts_on, created_at)
          VALUES ('{todo_id}', '{USER}', '見積書を送る', 'ai', 'suggestion', 's-1',
          'opening', '2026-11-04', '{T}')""",
    )
    _complete(todo_id)
    # Opening keeps Pantaray's check, and the reply then takes it back.
    open_suggestion_todo(user_id=USER, suggestion_id="s-1", clock=NOW)
    send_message(NewActionTarget(reply_to_suggestion_id="s-1"), message_id="m-1")

    entry = read_todo(user_id=USER, todo_id=todo_id)
    assert entry is not None and entry.todo.check is None
    assert entry.auto_completions[0].undone_at is not None


def _reply(db: Path, action_id: str, suggestion_id: str) -> None:
    with closing(sqlite3.connect(db)) as connection:
        connection.row_factory = sqlite3.Row
        with connection:
            insert_opening_assistant_message(
                connection=connection,
                user_id=USER,
                action_id=action_id,
                process_id=f"run-{action_id}",
                target=NewActionTarget(reply_to_suggestion_id=suggestion_id),
                created_at=T,
                scheduled=False,
            )
