"""A look-back turn enters only work the user started and still has open, is
checked where the turn is stored, and is never read as the user's words."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from pydantic import ValidationError

from pantaray_agents.local_runtime.runtime.action_approval_review import (
    action_request_rows,
    action_request_words,
    reviewable,
)
from pantaray_agents.local_runtime.runtime.action_message_models import (
    ACTION_LOOK_BACK_STEP_NAME,
    ExistingActionTarget,
    ExpectedProcessConflictError,
    LookBackTargetClosedError,
    NewActionTarget,
    SubmitActionMessageCommand,
)
from pantaray_agents.local_runtime.todos import pickup
from pantaray_agents.local_runtime.todos.conversation import todo_message_id
from pantaray_agents.local_runtime.todos.model import Todo
from pantaray_agents.local_runtime.todos.writes import create_todo_item
from pantaray_agents.local_runtime.tooling.approval_review import (
    PendingIntegrationWrite,
    RequestTextNotByUser,
)
from pantaray_agents.schema.agent.action_message import ActionUserMessageInput

from .store_support import NOW, USER, T, execute, send_message

STEP = "## Next step\nDraft the renewal quote."


@pytest.fixture(autouse=True)
def _fixed_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pickup, "read_todo_clock", lambda: NOW)


def started_work(db: Path, text: str = "Prepare the renewal quote") -> tuple[str, str]:
    """The user's own TODO, picked up, its first run ended: (TODO, Action)."""

    todo = create_todo_item(
        user_id=USER,
        client_todo_id=text,
        project_id="project-1",
        organization_id=None,
        text=text,
        starts_on="2026-11-04",
        due=None,
        clock=NOW,
    )
    assert isinstance(todo, Todo)
    assert pickup.pick_up_todos(user_id=USER)
    with closing(sqlite3.connect(db)) as connection:
        (action_id,) = connection.execute(
            "SELECT action_id FROM agent_actions WHERE initial_user_message_id = ?",
            (todo_message_id(todo.todo_id),),
        ).fetchone()
    end_runs(db)
    return todo.todo_id, str(action_id)


def end_runs(
    db: Path, status: str = "completed", action_status: str = "success"
) -> None:
    execute(
        db,
        f"""UPDATE processes SET status = '{status}' WHERE kind = 'action';
            UPDATE jobs SET status = '{status}' WHERE job_type = 'execute_action';
            UPDATE agent_actions SET status = '{action_status}';""",
    )


def look_back_steps(db: Path) -> int:
    with closing(sqlite3.connect(db)) as connection:
        (count,) = connection.execute(
            "SELECT COUNT(*) FROM agent_action_steps WHERE step_name = ?",
            (ACTION_LOOK_BACK_STEP_NAME,),
        ).fetchone()
    return int(count)


def _send(action_id: str, message_id: str = "look-back-1") -> str:
    return send_message(
        ExistingActionTarget(action_id=action_id, expected_process_id=None),
        message_id=message_id,
        content=STEP,
        origin="look_back",
    )


@pytest.mark.parametrize(
    "state",
    [
        "ai_todo_without_a_word_from_the_user",
        "ai_todo_handed_by_the_chat_alone",
        "todo_checked",
        "todo_deleted",
        "todo_deletion_pending",
        "todo_purged",
        "stopped_by_the_user",
        "start_moved_later",
        "start_unset",
        "put_back_until_its_start",
    ],
)
def test_no_turn_enters_work_the_user_did_not_start_or_has_put_down(
    db: Path, state: str
) -> None:
    # Catches Pantaray pushing on work the user never took up, has finished,
    # deleted, stopped or set aside, checked where the turn is stored, so work
    # closed after the look-back chose it never takes the turn either.
    todo_id, action_id = started_work(db)
    if state == "stopped_by_the_user":
        end_runs(db, "canceled", "canceled")
    execute(
        db,
        {
            # An AI-written TODO Pantaray picked up, never answered by the user.
            "ai_todo_without_a_word_from_the_user": "UPDATE todo_items SET author = 'ai'; "
            "UPDATE agent_action_steps SET step_name = 'todo_pickup_request' "
            "WHERE step_type = 'user_request'",
            # The chat's own instruction, relaying none of the user's messages.
            "ai_todo_handed_by_the_chat_alone": "UPDATE todo_items SET author = 'ai'; "
            "UPDATE agent_action_steps SET user_message_json = json_set("
            "user_message_json, '$.chat_handoff', "
            'json(\'{"relayed_item_ids": [], "note": null}\')) '
            "WHERE step_type = 'user_request'",
            "todo_checked": f"UPDATE todo_items SET checked_by = 'user', checked_at = '{T}'",
            "todo_deleted": f"UPDATE todo_items SET deleted_by = 'user', deleted_at = '{T}'",
            "todo_deletion_pending": "UPDATE todo_items SET deletion_request_id = 'r', "
            f"deletion_request_reason = 'Done', deletion_requested_at = '{T}', "
            "deletion_request_state = 'pending'",
            "todo_purged": f"DELETE FROM todo_items WHERE todo_id = '{todo_id}'",
            "stopped_by_the_user": "SELECT 1",
            "start_moved_later": "UPDATE todo_items SET starts_on = '2099-01-01'",
            "start_unset": "UPDATE todo_items SET starts_on = NULL",
            # Put back, and its start came: the pickup continues it, not this.
            "put_back_until_its_start": "UPDATE todo_items SET deferred_run_id = "
            "(SELECT adopted_process_id FROM agent_action_steps "
            "WHERE step_type = 'user_request')",
        }[state],
    )

    with pytest.raises(LookBackTargetClosedError):
        _send(action_id)
    assert look_back_steps(db) == 0


def _request_words(db: Path, action_id: str) -> tuple[list[str], str | None]:
    with closing(sqlite3.connect(db)) as connection:
        connection.row_factory = sqlite3.Row
        rows = action_request_rows(connection, user_id=USER, action_id=action_id)
    user_messages, not_by_user = action_request_words(
        rows, lambda _row: (), lambda _ids: ()
    )
    return (
        [message.text for _, message in user_messages],
        None if not_by_user is None else not_by_user.source,
    )


def test_a_turn_enters_a_todo_the_user_wrote_though_pantaray_started_it(
    db: Path,
) -> None:
    # Catches a user's own TODO left out because Pantaray, not the user, sent
    # its first message.
    _todo_id, action_id = started_work(db)
    execute(
        db,
        "UPDATE agent_action_steps SET step_name = 'todo_pickup_request' "
        "WHERE step_type = 'user_request'",
    )

    _send(action_id)
    assert look_back_steps(db) == 1


def test_the_approval_review_reads_the_turn_as_pantarays_own(db: Path) -> None:
    # Catches a turn the review cannot tell from the user's earlier request,
    # which would let that request authorize sending or acting as the user in
    # a turn the user never asked for.
    _todo_id, action_id = started_work(db)
    _send(action_id)

    assert _request_words(db, action_id) == (["Prepare the renewal quote"], "look_back")
    write = PendingIntegrationWrite(
        toolkit="gmail",
        action="GMAIL_SEND_EMAIL",
        account_id="a",
        account_label="me@example.com",
        arguments={},
        justification=None,
    )
    assert not reviewable(write, RequestTextNotByUser("look_back", STEP, False))
    assert reviewable(write, None)

    # The user's own reply afterwards makes the task theirs again.
    end_runs(db)
    send_message(
        ExistingActionTarget(action_id=action_id, expected_process_id=None),
        message_id="reply-1",
        content="Send it to procurement.",
    )
    assert _request_words(db, action_id) == (
        ["Prepare the renewal quote", "Send it to procurement."],
        None,
    )


@pytest.mark.parametrize(
    "target",
    [
        NewActionTarget(),
        ExistingActionTarget(action_id="a-1", expected_process_id="run-1"),
    ],
)
def test_a_look_back_turn_neither_opens_a_conversation_nor_joins_a_run(
    target: NewActionTarget | ExistingActionTarget,
) -> None:
    # Catches a caller that would start the conversation of a suggestion the
    # user has not taken up, or join a run and take over what it was allowed.
    with pytest.raises(ValidationError):
        SubmitActionMessageCommand(
            user_id=USER,
            origin="look_back",
            target=target,
            message=ActionUserMessageInput(message_id="m-1", content=STEP),
        )


@pytest.mark.parametrize(
    ("process", "action"), [("running", "processing"), ("paused", "processing")]
)
def test_no_look_back_turn_enters_work_that_is_running_or_waiting(
    db: Path, process: str, action: str
) -> None:
    # Catches a look-back turn queued into a run that is going or waiting for
    # the user's approval, where it would act under that run's permissions.
    _todo_id, action_id = started_work(db)
    end_runs(db, process, action)

    with pytest.raises(ExpectedProcessConflictError):
        _send(action_id)
    assert look_back_steps(db) == 0
