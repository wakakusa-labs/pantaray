"""Read durable Action assistant utterances and their publication records."""

import sqlite3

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


def read_published_action_commentary_process_id(
    connection: sqlite3.Connection,
    *,
    user_id: str,
    action_id: str,
    step_id: str,
) -> str | None:
    """Resolve a committed commentary step and its matching public notification."""
    row = connection.execute(
        """
        SELECT step.adopted_process_id
        FROM agent_action_steps AS step
        JOIN processes AS run ON run.process_id = step.adopted_process_id
          AND run.user_id = step.user_id AND run.action_id = step.action_id
          AND run.kind = 'action'
        WHERE step.step_id = ? AND step.user_id = ? AND step.action_id = ?
          AND step.step_type = 'assistant_message' AND step.step_name = 'assistant_commentary'
          AND step.status = 'success' AND step.step_number > 0
          AND EXISTS (
              SELECT 1 FROM process_events AS publication
              WHERE publication.process_id = run.process_id
                AND publication.event_name = 'action_step'
                AND json_extract(publication.payload_json, '$.step_kind') = 'assistant'
                AND json_extract(publication.payload_json, '$.action_id') = step.action_id
                AND json_extract(publication.payload_json, '$.process_id') = run.process_id
                AND json_extract(publication.payload_json, '$.step_id') = step.step_id
                AND json_type(publication.payload_json, '$.step_number') = 'integer'
                AND json_extract(publication.payload_json, '$.step_number') = step.step_number
                AND json_extract(publication.payload_json, '$.status') = 'success'
          )
        """,
        (step_id, user_id, action_id),
    ).fetchone()
    return row[0] if row is not None else None
