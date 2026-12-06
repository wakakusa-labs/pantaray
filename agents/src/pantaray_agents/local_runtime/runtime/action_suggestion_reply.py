"""Snapshot the assistant message a new Action opens with, before its first USER.

A Suggestion the user answers in words opens this way. A message-only Suggestion is
answered so, and so is an offer the user dismissed: writing after dismissing it asks
for something else. The dismissal stays as recorded. A TODO the AI wrote opens this
way too when Pantaray picks it up: the TODO is the AI's words, and the USER row that
follows is Pantaray's, not the user's.
"""

import sqlite3
import uuid

from pantaray_agents.schema.agent.action import ActionUserMessageInput

from .action_message_models import (
    ACTION_HOST_STEP_NAMES_SQL,
    ActionMessageConflictError,
    ExistingActionTarget,
    NewActionTarget,
    SubmitActionMessageCommand,
)
from .action_message_process_disposition import (
    classify_action_process_disposition_in_connection,
)
from .action_suggestion_adapter import (
    record_suggestion_acceptance,
    validate_suggestion_action_start,
)


def opening_assistant_text_sql(action: str) -> str:
    """SQL for the assistant message the Action aliased ``action`` opens with, or NULL.

    Only an opening written here is ever an Action's first numbered step.
    """

    return f"""(SELECT CASE WHEN opening.step_type='assistant_message'
                 THEN opening.llm_response_text END
      FROM agent_action_steps AS opening
        INDEXED BY idx_agent_action_steps_action_timeline
      WHERE opening.action_id={action}.action_id AND opening.user_id={action}.user_id
        AND opening.step_number IS NOT NULL
        AND opening.step_type IN ('user_request','assistant_message','tool_execution')
      ORDER BY opening.step_number,opening.step_id LIMIT 1)"""


def action_request_text_sql(*, action: str, request: str) -> str:
    """SQL for what the Action aliased ``action`` was asked, in words.

    That is the text of its initial USER row, aliased ``request``, unless
    Pantaray wrote that row for a TODO: then it is the TODO the Action opens
    with. A task's turn opens with no such message, and its row starts with the
    task's prompt.
    """

    return f"""(CASE WHEN {request}.step_name IN {ACTION_HOST_STEP_NAMES_SQL}
      THEN COALESCE({opening_assistant_text_sql(action)}, {request}.user_request_text)
      ELSE {request}.user_request_text END)"""


def insert_opening_assistant_message(
    *,
    connection: sqlite3.Connection,
    user_id: str,
    action_id: str,
    process_id: str,
    target: NewActionTarget,
    created_at: str,
    scheduled: bool,
) -> None:
    """Join the first USER's transaction after its process exists, before numbering it.

    ``scheduled`` is a turn of the follow-up a Suggestion set up with its TODO,
    which opens that Suggestion's conversation without the user's reply.
    """
    if target.reply_to_suggestion_id is not None:
        _insert_suggestion_reply_message(
            connection=connection,
            user_id=user_id,
            action_id=action_id,
            process_id=process_id,
            suggestion_id=target.reply_to_suggestion_id,
            scheduled=scheduled,
        )
    elif target.todo_text is not None:
        _insert_opening_step(
            connection=connection,
            user_id=user_id,
            action_id=action_id,
            process_id=process_id,
            text=target.todo_text,
            source_suggestion_id=None,
            written_at=created_at,
        )


def _insert_suggestion_reply_message(
    *,
    connection: sqlite3.Connection,
    user_id: str,
    action_id: str,
    process_id: str,
    suggestion_id: str,
    scheduled: bool,
) -> None:
    # An offer opens here once declined; its follow-up, scheduled with it, opens
    # it before the user has answered, as the Suggestion said it would.
    source = connection.execute(
        """SELECT answer,created_at FROM agent_suggestions
        WHERE user_id=? AND suggestion_id=? AND status='success' AND has_suggestion=1
          AND (interaction_contract='message_only'
               OR (interaction_contract='action_offer'
                   AND (user_reaction='rejected'
                        OR (? AND user_reaction IS NULL))))
          AND LENGTH(TRIM(answer))>0
          -- A Suggestion added to a TODO is answered in that TODO's conversation.
          AND NOT EXISTS (SELECT 1 FROM todo_suggestion_appends AS added
                          WHERE added.suggestion_id=agent_suggestions.suggestion_id)""",
        (user_id, suggestion_id, int(scheduled)),
    ).fetchone()
    if source is None:
        raise ActionMessageConflictError("Suggestion is not available for reply")
    if not _insert_opening_step(
        connection=connection,
        user_id=user_id,
        action_id=action_id,
        process_id=process_id,
        text=source["answer"],
        source_suggestion_id=suggestion_id,
        written_at=source["created_at"],
    ):
        raise ActionMessageConflictError("Suggestion already has a reply conversation")


def _insert_opening_step(
    *,
    connection: sqlite3.Connection,
    user_id: str,
    action_id: str,
    process_id: str,
    text: str,
    source_suggestion_id: str | None,
    written_at: str,
) -> bool:
    inserted = connection.execute(
        """INSERT INTO agent_action_steps(
            step_id,action_id,user_id,step_number,local_step_number,short_step_id,
            step_type,step_name,status,goal_handle,llm_response_text,
            adopted_process_id,source_suggestion_id,retry_count,prompt_tokens,
            completion_tokens,started_at,completed_at,created_at)
        VALUES (?,?,?,1,1,'S-1-ASSISTANT','assistant_message','assistant_message',
                'success','S',?,?,?,0,0,0,?,?,?)
        ON CONFLICT(user_id,source_suggestion_id) WHERE source_suggestion_id IS NOT NULL
        DO NOTHING""",
        (
            str(uuid.uuid4()),
            action_id,
            user_id,
            text,
            process_id,
            source_suggestion_id,
            written_at,
            written_at,
            written_at,
        ),
    )
    return inserted.rowcount == 1


def continue_suggestion_conversation(
    *,
    connection: sqlite3.Connection,
    command: SubmitActionMessageCommand,
    created_at: str,
) -> SubmitActionMessageCommand:
    """A Suggestion has one conversation: its approval, or a task's turn, that
    would open a second continues it. The approval is recorded on the
    Suggestion and lands as the user's reply (`approval_as_reply`), so the
    conversation keeps its provenance; it joins a run that is going, and a
    task's turn waits for one (`ExpectedProcessConflictError`)."""

    target = command.target
    if not isinstance(target, NewActionTarget):
        return command
    suggestion_id = target.suggestion_id or (
        target.reply_to_suggestion_id if command.origin == "hook" else None
    )
    if suggestion_id is None:
        return command
    row = connection.execute(
        """SELECT action_id FROM agent_actions WHERE user_id = ? AND suggestion_id = ?
           UNION
           SELECT action_id FROM agent_action_steps
           WHERE user_id = ? AND source_suggestion_id = ?""",
        (command.user_id, suggestion_id, command.user_id, suggestion_id),
    ).fetchone()
    if row is None:
        return command
    action_id = str(row[0])
    message = command.message
    if target.suggestion_id is not None:
        reply = approval_as_reply(message)
        # An offer is approved once: one the user answered stays refused.
        validate_suggestion_action_start(
            connection=connection,
            user_id=command.user_id,
            suggestion_id=suggestion_id,
            message=message,
        )
        record_suggestion_acceptance(
            connection=connection,
            event_id=str(uuid.uuid4()),
            user_id=command.user_id,
            suggestion_id=suggestion_id,
            message=message,
            created_at=created_at,
        )
        message = reply
    return command.model_copy(
        update={
            "message": message,
            "target": ExistingActionTarget(
                action_id=action_id,
                expected_process_id=None
                if command.origin == "hook"
                else _running_process(
                    connection, user_id=command.user_id, action_id=action_id
                ),
            ),
        }
    )


def approval_as_reply(message: ActionUserMessageInput) -> ActionUserMessageInput:
    """An approval as the user's reply: the words they added to it. The offer's
    own text never becomes theirs; the review reads it as the offer they
    approved (`action_request_words`). The screens and the chat approve only
    with the user's words."""

    if message.supplement is None:
        raise ActionMessageConflictError("An approval here needs the user's words")
    return message.model_copy(
        update={
            "content": message.supplement,
            "project_refs": message.supplement_project_refs,
            "work_refs": message.supplement_work_refs,
            "suggestion_approval": None,
            "supplement": None,
            "supplement_project_refs": (),
            "supplement_work_refs": (),
        }
    )


def _running_process(
    connection: sqlite3.Connection, *, user_id: str, action_id: str
) -> str | None:
    """The run a message to the Action joins: its latest, while it goes."""

    if (
        classify_action_process_disposition_in_connection(
            connection=connection,
            user_id=user_id,
            action_id=action_id,
            expected_process_id=None,
        ).disposition
        != "stale"
    ):
        return None
    row = connection.execute(
        """SELECT adopted_process_id FROM agent_action_steps
           WHERE user_id = ? AND action_id = ? AND adopted_process_id IS NOT NULL
           ORDER BY accepted_sequence DESC LIMIT 1""",
        (user_id, action_id),
    ).fetchone()
    return str(row[0])
