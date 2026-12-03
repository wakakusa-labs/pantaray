"""Which rated suggestions the next unified Memory run is handed.

A rating is a source of its own, handed as dismissals are: each change the user
makes to a rating they keep is an event in the Memory update hook's inbox, a
run is handed the suggestions still rated, pinned in its job payload by
suggestion id, and reads each rating as it stands when the run starts. A rating
taken back before then is not handed.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Literal

from .memory_dismissal_range import fit_one_run


@dataclass(frozen=True, slots=True)
class RatedSuggestion:
    suggestion_id: str
    rated_at: str
    answer: str
    rating: Literal["good", "bad"]
    reason: str | None


def is_rated(
    connection: sqlite3.Connection, *, user_id: str, suggestion_id: str
) -> bool:
    row = connection.execute(
        "SELECT 1 FROM agent_suggestions "
        "WHERE user_id = ? AND suggestion_id = ? AND rating IS NOT NULL",
        (user_id, suggestion_id),
    ).fetchone()
    return row is not None


def ratings_for_one_run(
    connection: sqlite3.Connection, *, user_id: str, suggestion_ids: tuple[str, ...]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Of the pending ratings still held, those that fit one run and the rest,
    oldest rating first."""

    placeholders = ",".join("?" for _ in suggestion_ids)
    rows = connection.execute(
        f"""
        SELECT suggestion_id,
               LENGTH(answer) + COALESCE(LENGTH(rating_reason), 0)
        FROM agent_suggestions
        WHERE user_id = ? AND rating IS NOT NULL
          AND suggestion_id IN ({placeholders})
        ORDER BY rated_at, suggestion_id
        """,
        (user_id, *suggestion_ids),
    ).fetchall()
    return fit_one_run(rows)


def read_rated_suggestions(
    connection: sqlite3.Connection, *, user_id: str, suggestion_ids: tuple[str, ...]
) -> tuple[RatedSuggestion, ...]:
    """The pinned ratings still held, oldest first."""

    placeholders = ",".join("?" for _ in suggestion_ids)
    rows = connection.execute(
        f"""
        SELECT suggestion_id, rated_at, answer, rating, rating_reason
        FROM agent_suggestions
        WHERE user_id = ? AND rating IS NOT NULL
          AND suggestion_id IN ({placeholders})
        ORDER BY rated_at, suggestion_id
        """,
        (user_id, *suggestion_ids),
    ).fetchall()
    return tuple(
        RatedSuggestion(
            suggestion_id=str(row[0]),
            rated_at=str(row[1]),
            answer=str(row[2]),
            rating="good" if row[3] == "good" else "bad",
            reason=None if row[4] is None else str(row[4]),
        )
        for row in rows
    )


__all__ = [
    "RatedSuggestion",
    "is_rated",
    "ratings_for_one_run",
    "read_rated_suggestions",
]
