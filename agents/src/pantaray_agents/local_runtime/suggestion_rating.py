"""The user's rating of a suggestion: good, or bad with their reason if any.

A rating is the user's verdict and nothing more: it accepts, dismisses, checks
or deletes nothing. Each change to a rating the user keeps records a
`suggestion.rated` event for the Memory update in the write's transaction;
taking it back records none, and the update's gate drops the pending ones.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Literal

from pantaray_agents.local_runtime.hooks.events import SuggestionRated
from pantaray_agents.local_runtime.hooks.inbox import record_event
from pantaray_agents.local_runtime.storage.transactions import immediate_transaction
from pantaray_agents.local_runtime.todos.writes import suggestion_todo_id


@dataclass(frozen=True, slots=True)
class Good:
    kind: Literal["good"] = "good"


@dataclass(frozen=True, slots=True)
class Bad:
    # The user's words on what missed; never empty.
    reason: str | None
    kind: Literal["bad"] = "bad"


type SuggestionRating = Good | Bad


@dataclass(frozen=True, slots=True)
class RatingState:
    rating: SuggestionRating | None
    # The suggestion's TODO while it is not deleted; None when there is none.
    deletable_todo_id: str | None


@dataclass(frozen=True, slots=True)
class RatingWrite:
    state: RatingState
    # The write turned the rating good from anything else.
    became_good: bool


def read_rating(
    connection: sqlite3.Connection, *, user_id: str, suggestion_id: str
) -> RatingState | None:
    """The suggestion's rating; None when the user has no such suggestion."""

    row = _rating_row(connection, user_id=user_id, suggestion_id=suggestion_id)
    if row is None:
        return None
    return _state(
        connection, user_id=user_id, suggestion_id=suggestion_id, rating=_decode(row)
    )


def write_rating(
    connection: sqlite3.Connection,
    *,
    user_id: str,
    suggestion_id: str,
    rating: SuggestionRating | None,
    now: str,
) -> RatingWrite | None:
    """Make `rating` the suggestion's rating, None taking it back; a resend
    changes nothing. None when the user has no such suggestion."""

    with immediate_transaction(connection):
        row = _rating_row(connection, user_id=user_id, suggestion_id=suggestion_id)
        if row is None:
            return None
        current = _decode(row)
        if rating != current:
            connection.execute(
                """
                UPDATE agent_suggestions
                SET rating = ?, rating_reason = ?, rated_at = ?
                WHERE user_id = ? AND suggestion_id = ?
                """,
                (
                    None if rating is None else rating.kind,
                    rating.reason if isinstance(rating, Bad) else None,
                    None if rating is None else now,
                    user_id,
                    suggestion_id,
                ),
            )
            if rating is not None:
                record_event(
                    connection,
                    user_id=user_id,
                    event=SuggestionRated(suggestion_id=suggestion_id),
                    occurred_at=now,
                )
        state = _state(
            connection, user_id=user_id, suggestion_id=suggestion_id, rating=rating
        )
    return RatingWrite(
        state=state,
        became_good=isinstance(rating, Good) and not isinstance(current, Good),
    )


def _rating_row(
    connection: sqlite3.Connection, *, user_id: str, suggestion_id: str
) -> tuple[str | None, str | None] | None:
    # Only a suggestion the user was shown can be rated.
    row = connection.execute(
        "SELECT rating, rating_reason FROM agent_suggestions "
        "WHERE user_id = ? AND suggestion_id = ? AND has_suggestion = 1",
        (user_id, suggestion_id),
    ).fetchone()
    return None if row is None else (row[0], row[1])


def _decode(row: tuple[str | None, str | None]) -> SuggestionRating | None:
    match row:
        case (None, None):
            return None
        case ("good", None):
            return Good()
        case ("bad", reason):
            return Bad(reason=reason)
    # The table's CHECK constraints admit no other row.
    raise ValueError(f"Unsupported stored suggestion rating: {row[0]!r}")


def _state(
    connection: sqlite3.Connection,
    *,
    user_id: str,
    suggestion_id: str,
    rating: SuggestionRating | None,
) -> RatingState:
    todo = connection.execute(
        "SELECT todo_id FROM todo_items "
        "WHERE user_id = ? AND todo_id = ? AND deleted_at IS NULL",
        (user_id, suggestion_todo_id(suggestion_id)),
    ).fetchone()
    return RatingState(
        rating=rating, deletable_todo_id=None if todo is None else str(todo[0])
    )


__all__ = [
    "Bad",
    "Good",
    "RatingState",
    "RatingWrite",
    "SuggestionRating",
    "read_rating",
    "write_rating",
]
