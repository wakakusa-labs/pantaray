"""Read durable Action assistant utterances and their publication records."""

import json
import sqlite3
from dataclasses import dataclass

from pantaray_agents.schema.agent.action_assistant_message import (
    ActionAssistantMessageStep,
)


def read_preceding_assistant_messages(
    connection: sqlite3.Connection,
    *,
    user_id: str,
    action_id: str,
    before_step_number: int,
) -> tuple[ActionAssistantMessageStep, ...]:
    return tuple(
        ActionAssistantMessageStep(
            step_id=row[0],
            step_number=row[1],
            local_step_number=row[2],
            short_step_id=row[3],
            content=row[4],
            created_at=row[5],
            assistant_phase="commentary" if row[6] == "assistant_commentary" else None,
        )
        for row in connection.execute(
            """SELECT step_id, step_number, local_step_number, short_step_id,
                      llm_response_text, created_at, step_name
            FROM agent_action_steps
            WHERE user_id = ? AND action_id = ? AND step_type = 'assistant_message'
              AND step_number < ?
            ORDER BY step_number, step_id""",
            (user_id, action_id, before_step_number),
        )
    )


@dataclass(frozen=True, slots=True)
class PublishedActionCommentary:
    process_id: str
    event_id: str
    step_number: int
    content: str


def read_published_action_commentary(
    connection: sqlite3.Connection,
    *,
    user_id: str,
    action_id: str,
    step_id: str,
) -> PublishedActionCommentary | None:
    """Resolve a committed commentary step and its first matching notification."""
    return read_published_action_commentaries(
        connection, user_id=user_id, action_id=action_id, step_ids=(step_id,)
    ).get(step_id)


def read_published_action_commentaries(
    connection: sqlite3.Connection,
    *,
    user_id: str,
    action_id: str,
    step_ids: tuple[str, ...],
) -> dict[str, PublishedActionCommentary]:
    """Resolve the requested steps through one ordered scan per owning run."""
    if not step_ids:
        return {}
    rows = connection.execute(
        """
        WITH requested_steps AS MATERIALIZED (
            SELECT step_id, adopted_process_id, user_id, action_id, step_number, llm_response_text
            FROM agent_action_steps
            WHERE step_id IN (SELECT value FROM json_each(?))
              AND user_id = ? AND action_id = ?
              AND step_type = 'assistant_message' AND step_name = 'assistant_commentary'
              AND status = 'success' AND step_number > 0 AND llm_response_text IS NOT NULL
        ), ranked AS (
            SELECT step.step_id, run.process_id, publication.event_id,
                   step.step_number, step.llm_response_text,
                   ROW_NUMBER() OVER (
                       PARTITION BY step.step_id ORDER BY publication.event_seq
                   ) AS publication_order
            FROM processes AS run
            CROSS JOIN process_events AS publication ON publication.process_id = run.process_id
              AND publication.event_name = 'action_step'
              AND json_extract(publication.payload_json, '$.step_kind') = 'assistant'
              AND json_extract(publication.payload_json, '$.process_id') = run.process_id
              AND json_type(publication.payload_json, '$.step_number') = 'integer'
              AND json_extract(publication.payload_json, '$.status') = 'success'
            CROSS JOIN requested_steps AS step ON step.adopted_process_id = run.process_id
              AND step.user_id = run.user_id AND step.action_id = run.action_id
              AND step.action_id = json_extract(publication.payload_json, '$.action_id')
              AND step.step_id = json_extract(publication.payload_json, '$.step_id')
              AND step.step_number = json_extract(publication.payload_json, '$.step_number')
            WHERE run.process_id IN (SELECT adopted_process_id FROM requested_steps)
              AND run.kind = 'action'
        )
        SELECT step_id, process_id, event_id, step_number, llm_response_text
        FROM ranked WHERE publication_order = 1
        """,
        (json.dumps(step_ids), user_id, action_id),
    )
    return {
        step_id: PublishedActionCommentary(process_id, event_id, step_number, content)
        for step_id, process_id, event_id, step_number, content in rows
    }
