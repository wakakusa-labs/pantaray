"""Read durable Action assistant utterances and their publication records."""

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
    row = connection.execute(
        """
        SELECT run.process_id, publication.event_id, step.step_number, step.llm_response_text
        FROM agent_action_steps AS step
        JOIN processes AS run ON run.process_id = step.adopted_process_id
          AND run.user_id = step.user_id AND run.action_id = step.action_id
          AND run.kind = 'action'
        JOIN process_events AS publication ON publication.process_id = run.process_id
          AND publication.event_name = 'action_step'
          AND json_extract(publication.payload_json, '$.step_kind') = 'assistant'
          AND json_extract(publication.payload_json, '$.action_id') = step.action_id
          AND json_extract(publication.payload_json, '$.process_id') = run.process_id
          AND json_extract(publication.payload_json, '$.step_id') = step.step_id
          AND json_type(publication.payload_json, '$.step_number') = 'integer'
          AND json_extract(publication.payload_json, '$.step_number') = step.step_number
          AND json_extract(publication.payload_json, '$.status') = 'success'
        WHERE step.step_id = ? AND step.user_id = ? AND step.action_id = ?
          AND step.step_type = 'assistant_message' AND step.step_name = 'assistant_commentary'
          AND step.status = 'success' AND step.step_number > 0
          AND step.llm_response_text IS NOT NULL
        ORDER BY publication.event_seq
        LIMIT 1
        """,
        (step_id, user_id, action_id),
    ).fetchone()
    return PublishedActionCommentary(*row) if row is not None else None
