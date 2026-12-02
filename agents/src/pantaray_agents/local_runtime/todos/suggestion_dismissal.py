"""A Suggestion's TODO the user deletes before taking it up dismisses the Suggestion.

Only the user's own delete counts: a deletion the AI asked for and the user
approved, or one after the user answered the Suggestion or checked the TODO
off themselves, is cleanup. A TODO Pantaray checked, such as information
delivered as done, still counts. The dismissal is recorded at the deletion's time, which is
how the history and Memory tell it from other dismissals and how restoring the
TODO finds the dismissal its deletion made.
"""

from __future__ import annotations

import sqlite3

from pantaray_agents.local_runtime.hooks.events import SuggestionDismissed
from pantaray_agents.local_runtime.hooks.inbox import record_event
from pantaray_agents.local_runtime.runtime.utc_timestamps import now_utc_iso
from pantaray_agents.local_runtime.todos.model import (
    SuggestionConversation,
    SuggestionOrigin,
    Todo,
    TodoConversation,
    TodoDeletion,
)


def dismiss_on_delete(
    connection: sqlite3.Connection,
    *,
    user_id: str,
    todo: Todo,
    deletion: TodoDeletion,
    conversation: TodoConversation,
) -> None:
    """Dismiss the Suggestion of the TODO the user just deleted, if they never
    took it up; `conversation` is the TODO's, read in this transaction."""

    if (
        deletion.by != "user"
        or (todo.check is not None and todo.check.by == "user")
        or not isinstance(todo.origin, SuggestionOrigin)
        or not isinstance(conversation, SuggestionConversation)
        or conversation.answered
    ):
        return
    connection.execute(
        """
        UPDATE agent_suggestions
        SET user_reaction = 'rejected', rejected_at = :at, updated_at = :at
        WHERE user_id = :user_id AND suggestion_id = :suggestion_id
        """,
        {
            "at": deletion.at,
            "user_id": user_id,
            "suggestion_id": todo.origin.suggestion_id,
        },
    )
    record_event(
        connection,
        user_id=user_id,
        event=SuggestionDismissed(suggestion_id=todo.origin.suggestion_id),
        occurred_at=deletion.at,
    )


def withdraw_on_restore(
    connection: sqlite3.Connection, *, user_id: str, todo: Todo, deletion: TodoDeletion
) -> None:
    """Take back the dismissal that `deletion` of the restored TODO made.

    A pending dismissal event is dropped by the Memory update's gate, which
    hands on only Suggestions still dismissed.
    """

    if deletion.by != "user" or not isinstance(todo.origin, SuggestionOrigin):
        return
    connection.execute(
        """
        UPDATE agent_suggestions
        SET user_reaction = NULL, rejected_at = NULL, updated_at = :now
        WHERE user_id = :user_id AND suggestion_id = :suggestion_id
          AND user_reaction = 'rejected' AND rejected_at = :at
        """,
        {
            "now": now_utc_iso(),
            "user_id": user_id,
            "suggestion_id": todo.origin.suggestion_id,
            "at": deletion.at,
        },
    )
