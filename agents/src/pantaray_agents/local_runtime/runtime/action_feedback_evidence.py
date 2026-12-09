"""Bind a follow-up to the Action result that preceded it in the conversation."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Literal

from pantaray_agents.local_runtime.storage.migrations import MigrationError
from pantaray_agents.local_runtime.suggestion_state.public_projection import (
    EVENT_PROCESS_COMPLETED,
)
from pantaray_agents.schema.agent.action_message import ActionUserMessageInput
from pantaray_agents.tasks.action_user_message import parse_action_user_message

from .action_assistant_messages import read_published_action_commentary
from .action_logical_run_authority import (
    ActionLogicalRunSelection,
    parse_action_run_terminal_command,
    select_action_logical_run_authorities_in_connection,
)
from .action_message_models import ACTION_USER_STEP_NAME


@dataclass(frozen=True, slots=True)
class ActionFeedbackEvidence:
    action_id: str
    feedback_step_id: str
    feedback_message: ActionUserMessageInput
    prior_process_id: str
    source_event_id: str
    source_kind: Literal["terminal", "commentary"]
    prior_request: ActionUserMessageInput
    source_text: str


def load_action_feedback_evidence_in_connection(
    *,
    connection: sqlite3.Connection,
    user_id: str,
    action_id: str,
    feedback_step_id: str,
) -> ActionFeedbackEvidence | None:
    """Read evidence in the caller's snapshot for an adopted user follow-up.

    An explicit quote was bound to a committed publication at acceptance.
    Otherwise, the reply's acceptance and the terminal share sequence order. A
    terminal published after the user sent the reply cannot be its baseline.
    A send targeting a run that had not published its terminal at acceptance
    has no attributable result, even if another run has already completed.
    """

    if not connection.in_transaction:
        raise MigrationError(
            "Action feedback evidence requires a caller-owned transaction"
        )
    feedback = connection.execute(
        """
        SELECT user_message_id, user_message_json, accepted_sequence, expected_process_id
        FROM agent_action_steps
        WHERE user_id = ? AND action_id = ? AND step_id = ?
          AND step_type = 'user_request' AND status = 'success' AND step_name = ?
          AND step_number IS NOT NULL
        """,
        (user_id, action_id, feedback_step_id, ACTION_USER_STEP_NAME),
    ).fetchone()
    if feedback is None:
        return None

    message = _read_message(feedback)
    if message.feedback_source_step_id is not None:
        return _read_commentary_evidence(
            connection,
            user_id=user_id,
            action_id=action_id,
            feedback_step_id=feedback_step_id,
            message=message,
            source_step_id=message.feedback_source_step_id,
        )

    prior = connection.execute(
        """
        WITH terminal AS (
            SELECT event_id, suggestion_id
            FROM agent_process_events
            WHERE user_id = ? AND action_id = ? AND event_name = ? AND sequence < ?
            ORDER BY sequence DESC
            LIMIT 1
        )
        SELECT terminal.suggestion_id, process.process_id
        FROM terminal
        LEFT JOIN processes AS process
          ON process.terminal_event_id = terminal.event_id
         AND process.user_id = ? AND process.action_id = ? AND process.kind = 'action'
        """,
        (
            user_id,
            action_id,
            EVENT_PROCESS_COMPLETED,
            feedback["accepted_sequence"],
            user_id,
            action_id,
        ),
    ).fetchone()
    if prior is None or prior["process_id"] is None:
        return None

    prior_process_id: str = prior["process_id"]
    expected_process_id = feedback["expected_process_id"]
    if expected_process_id is not None and expected_process_id != prior_process_id:
        return None
    (authority,) = select_action_logical_run_authorities_in_connection(
        connection=connection,
        user_id=user_id,
        selections=frozenset({ActionLogicalRunSelection(action_id, prior_process_id)}),
    )
    terminal = parse_action_run_terminal_command(
        user_id=user_id,
        action_id=action_id,
        suggestion_id=prior["suggestion_id"],
        authority=authority,
    )
    if terminal.final_output is None:
        return None
    original = connection.execute(
        """
        SELECT user_message_id, user_message_json
        FROM agent_action_steps
        WHERE user_id = ? AND action_id = ? AND adopted_process_id = ?
          AND user_message_id = ? AND step_type = 'user_request' AND status = 'success'
        """,
        (user_id, action_id, prior_process_id, terminal.command_id),
    ).fetchone()
    if original is None:
        raise MigrationError(
            "Action feedback baseline is missing its original USER request"
        )
    return ActionFeedbackEvidence(
        action_id=action_id,
        feedback_step_id=feedback_step_id,
        feedback_message=message,
        prior_process_id=prior_process_id,
        source_event_id=terminal.process_completed_event_id,
        source_kind="terminal",
        prior_request=_read_message(original),
        source_text=terminal.final_output,
    )


def _read_commentary_evidence(
    connection: sqlite3.Connection,
    *,
    user_id: str,
    action_id: str,
    feedback_step_id: str,
    message: ActionUserMessageInput,
    source_step_id: str,
) -> ActionFeedbackEvidence | None:
    source = read_published_action_commentary(
        connection, user_id=user_id, action_id=action_id, step_id=source_step_id
    )
    if source is None:
        return None
    # A later USER may have been adopted by this run. Stop at the quoted step.
    original = connection.execute(
        """
        SELECT user_message_id, user_message_json
        FROM agent_action_steps
        WHERE user_id = ? AND action_id = ? AND adopted_process_id = ?
          AND step_type = 'user_request' AND status = 'success' AND step_number < ?
        ORDER BY step_number DESC, step_id DESC
        LIMIT 1
        """,
        (user_id, action_id, source.process_id, source.step_number),
    ).fetchone()
    if original is None:
        return None
    return ActionFeedbackEvidence(
        action_id=action_id,
        feedback_step_id=feedback_step_id,
        feedback_message=message,
        prior_process_id=source.process_id,
        source_event_id=source.event_id,
        source_kind="commentary",
        prior_request=_read_message(original),
        source_text=source.content,
    )


def _read_message(row: sqlite3.Row) -> ActionUserMessageInput:
    message_json = row["user_message_json"]
    if not isinstance(message_json, str):
        raise MigrationError("Action feedback evidence is missing its USER message")
    message = parse_action_user_message(message_json)
    if message.message_id != row["user_message_id"]:
        raise MigrationError(
            "Action feedback evidence USER message identity is inconsistent"
        )
    return message
