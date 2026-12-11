"""The run's evidence sections, rendered as the Memory update prompt shows them."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

from pantaray_agents.local_runtime.memory_catalog.memory_indexes import (
    project_instruction_path,
)
from pantaray_agents.local_runtime.runtime.action_feedback_evidence import (
    load_action_feedback_evidence_in_connection,
)
from pantaray_agents.local_runtime.runtime.action_feedback_outcome import (
    load_verified_action_feedback,
)
from pantaray_agents.local_runtime.runtime.memory_dismissal_range import (
    DismissedSuggestion,
)
from pantaray_agents.local_runtime.runtime.memory_rating_range import (
    RatedSuggestion,
)
from pantaray_agents.local_runtime.storage.chat_messages import ChatMessage
from pantaray_agents.schema.agent.action_message_codec import (
    render_action_user_visible_text,
    render_project_refs,
)
from pantaray_agents.tasks.types import MemoryUpdateActionTerminal
from pantaray_agents.utils.local_time import describe_utc_timestamp, local_period


def render_chat_messages(messages: tuple[ChatMessage, ...]) -> str:
    entries: list[str] = []
    for message in messages:
        content = message.content
        speaker = "user" if content.kind == "user_message" else "Pantaray"
        notes = [describe_utc_timestamp(message.created_at)]
        if content.quote_item_id is not None:
            notes.append(f"quoting {content.quote_item_id}")
        if content.kind == "user_message" and (content.images or content.files):
            notes.append(
                f"with {len(content.images)} image(s) and {len(content.files)} file(s)"
            )
        entries.append(
            f"### chat item {message.item_id}, {speaker} ({', '.join(notes)})\n"
            f"{content.text}"
        )
    return "\n\n".join(entries)


def render_suggestion_feedback(
    dismissed: tuple[DismissedSuggestion, ...], rated: tuple[RatedSuggestion, ...]
) -> str:
    """Each suggestion once, under its text what the user did with it, in the
    order of the first thing they did."""

    entries: dict[str, tuple[str, list[tuple[str, str]]]] = {}
    for suggestion in dismissed:
        line = (
            "The user deleted its TODO without taking it up"
            if suggestion.todo_deleted
            else "Dismissed"
        )
        entries.setdefault(suggestion.suggestion_id, (suggestion.answer, []))[1].append(
            (
                suggestion.rejected_at,
                _with_reason(
                    f"{line} ({describe_utc_timestamp(suggestion.rejected_at)})",
                    suggestion.dismiss_reason,
                ),
            )
        )
    for rating in rated:
        entries.setdefault(rating.suggestion_id, (rating.answer, []))[1].append(
            (
                rating.rated_at,
                _with_reason(
                    f"Rated {rating.rating} by the user "
                    f"({describe_utc_timestamp(rating.rated_at)})",
                    rating.reason,
                ),
            )
        )
    ordered = sorted(entries.items(), key=lambda entry: (min(entry[1][1]), entry[0]))
    return "\n\n".join(
        f"### suggestion {suggestion_id}\n{answer}\n\n"
        + "\n".join(f"- {line}" for _, line in sorted(lines))
        for suggestion_id, (answer, lines) in ordered
    )


def _with_reason(line: str, reason: str | None) -> str:
    return line if reason is None else f"{line}, the user's reason: {reason}"


def render_short_insights(
    *, connection: sqlite3.Connection, user_id: str, insight_ids: tuple[str, ...]
) -> str:
    if not insight_ids:
        return ""
    placeholders = ",".join("?" for _ in insight_ids)
    rows = connection.execute(
        f"""
        SELECT insights.insight_id, insights.short_term_insight_data,
               insights.created_at, activity.description,
               activity.period_start, activity.period_end
        FROM agent_insights AS insights
        LEFT JOIN activity_logs AS activity
          ON activity.user_id = insights.user_id
         AND activity.log_id = insights.insight_id AND activity.status = 'success'
        WHERE insights.user_id = ? AND insights.status = 'success'
          AND insights.insight_id IN ({placeholders})
        ORDER BY insights.created_at ASC, insights.insight_id ASC
        """,
        (user_id, *insight_ids),
    ).fetchall()
    return "\n\n".join(
        f"### short-term Insight {row['insight_id']} "
        f"({describe_utc_timestamp(row['created_at'])})\n"
        f"{str(row['short_term_insight_data'] or '').strip()}\n\n"
        + (
            "#### Objective Activity "
            f"({local_period(row['period_start'], row['period_end'])})\n"
            f"{row['description']}"
            if row["description"] is not None
            else "Objective Activity: unavailable for this Insight."
        )
        for row in rows
    )


@dataclass(frozen=True, slots=True)
class MemoryRequest:
    """One note the Action's remember tool recorded in a turn this run binds."""

    request_id: str
    action_id: str
    short_step_id: str
    # The memory_note node's source_record_id, which the remember tool keys by
    # the step that recorded it.
    note_record_id: str
    note: str


@dataclass(frozen=True, slots=True)
class VerifiedFeedbackMemoryEvidence:
    prompt: str
    project_instruction_paths: frozenset[str]


def render_verified_feedback(
    *,
    connection: sqlite3.Connection,
    user_id: str,
    verified_process_ids: tuple[str, ...],
) -> VerifiedFeedbackMemoryEvidence:
    verified = []
    writable_paths: set[str] = set()
    for process_id in verified_process_ids:
        outcome = load_verified_action_feedback(
            connection, user_id=user_id, process_id=process_id
        )
        if outcome is None:
            continue
        evidence = load_action_feedback_evidence_in_connection(
            connection=connection,
            user_id=user_id,
            action_id=outcome.action_id,
            feedback_step_id=outcome.feedback_step_id,
        )
        if evidence is None or evidence.source_event_id != outcome.source_event_id:
            continue
        message = evidence.feedback_message
        prior = evidence.prior_request
        prior_projects = (*prior.project_refs, *prior.supplement_project_refs)
        feedback_projects = (*message.project_refs, *message.supplement_project_refs)
        project_ids = {ref.project_id for ref in feedback_projects or prior_projects}
        instruction_path = None
        if len(project_ids) == 1:
            (project_id,) = project_ids
            if connection.execute(
                "SELECT 1 FROM workspace_projects "
                "WHERE user_id = ? AND project_id = ? AND status = 'active'",
                (user_id, project_id),
            ).fetchone():
                instruction_path = project_instruction_path(project_id)
                writable_paths.add(instruction_path)
        verified.append(
            json.dumps(
                {
                    "source": "independently_verified_action_revision",
                    "action_id": outcome.action_id,
                    "user_message": render_action_user_visible_text(
                        content=message.content, supplement=message.supplement
                    ),
                    "original_request_projects": (
                        render_project_refs(prior_projects) if prior_projects else None
                    ),
                    "follow_up_projects": (
                        render_project_refs(feedback_projects)
                        if feedback_projects
                        else None
                    ),
                    "standing_project_instruction_path": instruction_path,
                    "correction_excerpt": outcome.feedback_excerpt,
                    "verification_attempts": outcome.attempts,
                    "passed_criteria": [
                        {
                            "criterion": finding.criterion,
                            "reviewer_observation": finding.observed_result,
                        }
                        for finding in outcome.findings
                    ],
                },
                ensure_ascii=False,
            )
        )
    if not verified:
        return VerifiedFeedbackMemoryEvidence("", frozenset())
    return VerifiedFeedbackMemoryEvidence(
        prompt="### Independently verified Action revisions\n"
        + "\n".join(f"- {item}" for item in verified),
        project_instruction_paths=frozenset(writable_paths),
    )


def load_memory_requests(
    *,
    connection: sqlite3.Connection,
    user_id: str,
    terminals: tuple[MemoryUpdateActionTerminal, ...],
) -> tuple[MemoryRequest, ...]:
    requests: list[MemoryRequest] = []
    for terminal in terminals:
        rows = connection.execute(
            _REMEMBER_STEPS_SQL,
            (
                user_id,
                terminal["action_id"],
                terminal["turn_start_step_number"],
                terminal["turn_end_step_number"],
            ),
        ).fetchall()
        for row in rows:
            requests.append(
                MemoryRequest(
                    request_id=f"R{len(requests) + 1}",
                    action_id=terminal["action_id"],
                    short_step_id=str(row["short_step_id"]),
                    note_record_id=f"{terminal['action_id']}:{row['step_id']}",
                    note=str(row["note"]),
                )
            )
    return tuple(requests)


def render_session_memories(
    *,
    connection: sqlite3.Connection,
    user_id: str,
    terminals: tuple[MemoryUpdateActionTerminal, ...],
) -> str:
    # The session memory at a turn's end may have been written in an earlier
    # turn of the same Action, so the search starts at the Action's first step.
    entries: list[str] = []
    for terminal in terminals:
        row = connection.execute(
            _SESSION_MEMORY_SQL,
            (user_id, terminal["action_id"], 1, terminal["turn_end_step_number"]),
        ).fetchone()
        if row is not None:
            entries.append(
                f"- action_id: {terminal['action_id']} (step {row['short_step_id']}) "
                f"content: {json.dumps(row['content'], ensure_ascii=False)}"
            )
    return "\n".join(entries)


# A step retried under one short_step_id resolves to its latest attempt, as the
# Action history tools resolve it, so only a call that finally succeeded counts.
_RESOLVED_STEPS_CTE = """
WITH ranked_steps AS (
    SELECT
        step_id, short_step_id, step_number, local_step_number, step_name,
        status, created_at, tool_args,
        ROW_NUMBER() OVER (
            PARTITION BY short_step_id
            ORDER BY
                completed_at IS NULL ASC,
                completed_at DESC,
                created_at DESC,
                step_id DESC
        ) AS resolution_rank
    FROM agent_action_steps
    WHERE user_id = ? AND action_id = ? AND step_number BETWEEN ? AND ?
      AND short_step_id IS NOT NULL
)
"""

_REMEMBER_STEPS_SQL = (
    _RESOLVED_STEPS_CTE
    + """
SELECT step_id, short_step_id, json_extract(tool_args, '$.args.note') AS note
FROM ranked_steps
WHERE resolution_rank = 1 AND step_name = 'tool::remember' AND status = 'success'
ORDER BY step_number, local_step_number, created_at, short_step_id
"""
)

_SESSION_MEMORY_SQL = (
    _RESOLVED_STEPS_CTE
    + """
SELECT short_step_id, json_extract(tool_args, '$.args.content') AS content
FROM ranked_steps
WHERE resolution_rank = 1 AND step_name = 'tool::write_session_memory'
  AND status = 'success'
ORDER BY step_number DESC, local_step_number DESC, created_at DESC
LIMIT 1
"""
)


__all__ = [
    "MemoryRequest",
    "load_memory_requests",
    "render_chat_messages",
    "render_session_memories",
    "render_suggestion_feedback",
    "render_short_insights",
    "render_verified_feedback",
]
