"""Deleting a Suggestion's TODO before taking it up dismisses the Suggestion."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pantaray_agents.agents.suggestion_agent.context_formatters import (
    format_recent_suggestion,
    normalize_recent_suggestion_entry,
)
from pantaray_agents.local_runtime.agent_state.recent_suggestion_history import (
    load_recent_suggestion_history,
)
from pantaray_agents.local_runtime.runtime.action_message_models import (
    NewActionTarget,
)
from pantaray_agents.local_runtime.runtime.action_suggestion_reply import (
    insert_opening_assistant_message,
)
from pantaray_agents.local_runtime.todos import core
from pantaray_agents.local_runtime.todos.model import ActionConversation, Todo
from pantaray_agents.local_runtime.todos.reads import read_todo
from pantaray_agents.local_runtime.todos.writes import (
    open_suggestion_todo,
    set_todo_check,
    suggestion_todo_id,
    update_todo,
)

from .store_support import NOW, USER, T, execute, seed_action, seed_suggestion

LATER = "2026-11-05T03:00:00.000Z"


def _seed_todo(db: Path, suggestion_id: str, contract: str) -> str:
    seed_suggestion(db, suggestion_id, contract)
    todo_id = suggestion_todo_id(suggestion_id)
    execute(
        db,
        f"""INSERT INTO todo_items(todo_id, user_id, text, author, origin_kind,
          suggestion_id, starts_on, created_at) VALUES ('{todo_id}', '{USER}',
          'From a suggestion', 'ai', 'suggestion', '{suggestion_id}', '2026-11-04',
          '{T}')""",
    )
    return todo_id


def _delete(todo_id: str, now: str = NOW.now) -> None:
    deleted = update_todo(
        user_id=USER,
        todo_id=todo_id,
        step=lambda todo: core.delete_by_user(todo, now=now),
    )
    assert isinstance(deleted, Todo) and deleted.deletion is not None


def _restore(todo_id: str) -> None:
    restored = update_todo(
        user_id=USER,
        todo_id=todo_id,
        step=lambda todo: core.restore(todo, now=LATER),
    )
    assert isinstance(restored, Todo) and restored.deletion is None


def _reaction(db: Path, suggestion_id: str) -> tuple[str | None, str | None]:
    with closing(sqlite3.connect(db)) as connection:
        row = connection.execute(
            "SELECT user_reaction, rejected_at FROM agent_suggestions "
            "WHERE suggestion_id = ?",
            (suggestion_id,),
        ).fetchone()
    return row[0], row[1]


def _dismissal_events(db: Path) -> int:
    with closing(sqlite3.connect(db)) as connection:
        return int(
            connection.execute(
                "SELECT COUNT(*) FROM hook_inbox "
                "WHERE event_name = 'suggestion.dismissed'"
            ).fetchone()[0]
        )


def _history_line(db: Path) -> str:
    with closing(sqlite3.connect(db)) as connection:
        connection.row_factory = sqlite3.Row
        rows = load_recent_suggestion_history(
            connection,
            user_id=USER,
            excluded_prompt_name="welcome",
            cutoff_iso="2000-01-01T00:00:00.000Z",
            limit=1,
        )
    entry = normalize_recent_suggestion_entry(rows[0])
    assert entry is not None
    return format_recent_suggestion(entry, datetime(2026, 11, 6, tzinfo=UTC))


@pytest.mark.parametrize(
    ("contract", "checked_by_ai"),
    [("action_offer", False), ("message_only", False), ("message_only", True)],
)
def test_deleting_an_unanswered_suggestion_todo_dismisses_it_and_the_history_says_so(
    db: Path, contract: str, checked_by_ai: bool
) -> None:
    todo_id = _seed_todo(db, "s-1", contract)
    if checked_by_ai:
        # Information Pantaray delivered as done: its TODO starts checked by the AI.
        set_todo_check(user_id=USER, todo_id=todo_id, by="ai", checked=True, clock=NOW)

    _delete(todo_id)

    assert _reaction(db, "s-1") == ("rejected", NOW.now)
    assert _dismissal_events(db) == 1
    assert "  User reaction: deleted its TODO without taking it up" in (
        _history_line(db)
    )


def _replied(db: Path, todo_id: str) -> None:
    seed_action(db, "replied", message_id="m-1", reply_to="s-1")


def _accepted(db: Path, todo_id: str) -> None:
    seed_action(db, "accepted", message_id="m-1", suggestion_id="s-1")


def _checked(db: Path, todo_id: str) -> None:
    set_todo_check(user_id=USER, todo_id=todo_id, by="user", checked=True, clock=NOW)


def _opened(db: Path, todo_id: str) -> None:
    # A TODO whose whole content is the finding: opening it checks it off.
    execute(
        db,
        "UPDATE todo_items SET suggestion_completion = 'opening' "
        f"WHERE todo_id = '{todo_id}'",
    )
    open_suggestion_todo(user_id=USER, suggestion_id="s-1", clock=NOW)


@pytest.mark.parametrize("taken_up", [_replied, _accepted, _checked, _opened])
def test_deleting_a_suggestion_todo_the_user_took_up_is_cleanup(
    db: Path, taken_up: Callable[[Path, str], None]
) -> None:
    todo_id = _seed_todo(db, "s-1", "action_offer")
    taken_up(db, todo_id)

    _delete(todo_id)

    assert _reaction(db, "s-1") == (None, None)
    assert _dismissal_events(db) == 0


def test_an_approved_deletion_request_is_not_a_dismissal(db: Path) -> None:
    todo_id = _seed_todo(db, "s-1", "message_only")
    update_todo(
        user_id=USER,
        todo_id=todo_id,
        step=lambda todo: core.request_deletion(
            todo, request_id="r-1", reason="Duplicate.", now=NOW.now
        ),
    )

    approved = update_todo(
        user_id=USER,
        todo_id=todo_id,
        step=lambda todo: core.answer_deletion(
            todo, request_id="r-1", answer="approve", now=NOW.now
        ),
    )

    assert isinstance(approved, Todo) and approved.deletion is not None
    assert _reaction(db, "s-1") == (None, None)
    assert _dismissal_events(db) == 0


def test_restoring_the_todo_takes_back_only_the_dismissal_its_deletion_made(
    db: Path,
) -> None:
    deleted_id = _seed_todo(db, "s-deleted", "message_only")
    dismissed_id = _seed_todo(db, "s-dismissed", "action_offer")
    execute(
        db,
        f"""UPDATE agent_suggestions SET user_reaction = 'rejected',
          rejected_at = '{T}' WHERE suggestion_id = 's-dismissed'""",
    )
    for todo_id in (deleted_id, dismissed_id):
        _delete(todo_id)

    for todo_id in (deleted_id, dismissed_id):
        _restore(todo_id)

    assert _reaction(db, "s-deleted") == (None, None)
    assert _reaction(db, "s-dismissed") == ("rejected", T)


def test_a_message_only_suggestion_still_never_carries_acceptance_or_action_state(
    db: Path,
) -> None:
    seed_suggestion(db, "s-1", "message_only")
    for assignment in (
        "user_reaction = 'accepted'",
        f"accepted_at = '{T}'",
        "action_status = 'processing'",
    ):
        with (
            closing(sqlite3.connect(db)) as connection,
            pytest.raises(
                sqlite3.IntegrityError,
                match="message_only suggestions must not carry action lane state",
            ),
        ):
            connection.execute(
                f"UPDATE agent_suggestions SET {assignment} WHERE suggestion_id = 's-1'"
            )


def _reply_through_the_store(db: Path) -> None:
    """The user's reply opens an Action the way the message route does."""

    seed_action(db, "replied", message_id="m-1", status="processing", run="running")
    with closing(sqlite3.connect(db)) as connection:
        connection.row_factory = sqlite3.Row
        with connection:
            insert_opening_assistant_message(
                connection=connection,
                user_id=USER,
                action_id="replied",
                process_id="run-replied",
                target=NewActionTarget(reply_to_suggestion_id="s-1"),
                created_at=T,
            )


@pytest.mark.parametrize("opened_first", [True, False])
def test_a_reply_leaves_a_todo_that_opening_completes_open_while_it_works(
    db: Path, opened_first: bool
) -> None:
    todo_id = _seed_todo(db, "s-1", "message_only")
    execute(
        db,
        "UPDATE todo_items SET suggestion_completion = 'opening' "
        f"WHERE todo_id = '{todo_id}'",
    )
    if opened_first:
        open_suggestion_todo(user_id=USER, suggestion_id="s-1", clock=NOW)
    _reply_through_the_store(db)
    open_suggestion_todo(user_id=USER, suggestion_id="s-1", clock=NOW)

    entry = read_todo(user_id=USER, todo_id=todo_id)
    assert entry is not None
    assert entry.todo.check is None
    assert isinstance(entry.conversation, ActionConversation)
