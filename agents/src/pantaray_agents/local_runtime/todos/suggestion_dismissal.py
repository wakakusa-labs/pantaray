"""A Suggestion's TODO the user deletes before taking it up dismisses the Suggestion.

Only the user's own delete counts: a deletion the AI asked for and the user
approved, or one after the user answered the Suggestion or checked the TODO
off themselves, is cleanup. A TODO Pantaray checked, such as information
delivered as done, still counts. The dismissal is recorded at the deletion's
time, which is how the history and Memory tell it from other dismissals and how
restoring the TODO finds the dismissal its deletion made.

Like a dismissal in the popup, it is stored on the Suggestion and published as
its `suggestion_reaction_committed` event, from which the popup's snapshot and
the history projection are folded; a restore publishes a null reaction, which
takes the dismissal back.
"""

from __future__ import annotations

import sqlite3
import uuid

from pantaray_agents.local_runtime.hooks.events import SuggestionDismissed
from pantaray_agents.local_runtime.hooks.inbox import record_event
from pantaray_agents.local_runtime.runtime.utc_timestamps import now_utc_iso
from pantaray_agents.local_runtime.suggestion_state.event_names import (
    EVENT_SUGGESTION_REACTION_COMMITTED,
)
from pantaray_agents.local_runtime.suggestion_state.public_process_events import (
    append_public_process_event,
)
from pantaray_agents.local_runtime.suggestion_state.public_projection import (
    rebuild_history_projection,
)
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
    _publish_reaction(
        connection,
        user_id=user_id,
        suggestion_id=todo.origin.suggestion_id,
        reaction="rejected",
        at=deletion.at,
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
    """Take back the dismissal that `deletion` of the restored TODO made,
    unless the user has replied to the Suggestion since.

    A pending dismissal event is dropped by the Memory update's gate, which
    hands on only Suggestions still dismissed.
    """

    if deletion.by != "user" or not isinstance(todo.origin, SuggestionOrigin):
        return
    now = now_utc_iso()
    withdrawn = connection.execute(
        """
        UPDATE agent_suggestions
        SET user_reaction = NULL, rejected_at = NULL, updated_at = :now
        WHERE user_id = :user_id AND suggestion_id = :suggestion_id
          AND user_reaction = 'rejected' AND rejected_at = :at
          -- A reply has opened the Suggestion's conversation: the dismissal
          -- stays, so accepting cannot open a second one.
          AND NOT EXISTS (
              SELECT 1 FROM agent_action_steps AS reply
              WHERE reply.user_id = :user_id
                AND reply.source_suggestion_id = :suggestion_id
          )
        """,
        {
            "now": now,
            "user_id": user_id,
            "suggestion_id": todo.origin.suggestion_id,
            "at": deletion.at,
        },
    )
    if withdrawn.rowcount == 1:
        _publish_reaction(
            connection,
            user_id=user_id,
            suggestion_id=todo.origin.suggestion_id,
            reaction=None,
            at=now,
        )


def _publish_reaction(
    connection: sqlite3.Connection,
    *,
    user_id: str,
    suggestion_id: str,
    reaction: str | None,
    at: str,
) -> None:
    """Append the Suggestion's reaction event and refold its history row."""

    append_public_process_event(
        connection=connection,
        event_id=str(uuid.uuid4()),
        suggestion_id=suggestion_id,
        user_id=user_id,
        action_id=None,
        event_name=EVENT_SUGGESTION_REACTION_COMMITTED,
        payload={
            "data": {
                "suggestion_id": suggestion_id,
                "reaction": reaction,
                "committed_at": at,
                "reason": None,
            },
            "meta": {"suggestion_id": suggestion_id, "kind": "suggestion"},
        },
        created_at=at,
    )
    rebuild_history_projection(
        connection=connection, user_id=user_id, suggestion_id=suggestion_id
    )
