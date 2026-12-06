from __future__ import annotations

import json
from typing import Literal

import pytest
from pydantic import ValidationError

from pantaray_agents import todo_ux_feature
from pantaray_agents.local_runtime.storage.migrations import MigrationError
from pantaray_agents.repositories.action_runtime_resume_contract import (
    parse_action_resume_user_step,
)
from pantaray_agents.schema.agent.action import (
    ActionUserMessageInput,
    SuggestionApprovalInput,
)
from pantaray_agents.schema.agent.action_message import (
    ActionProjectRef,
    ActionWorkRef,
    FileAttachmentInput,
    TodoHandoffInput,
    TodoHandoffProject,
    TodoImportHandoffInput,
)
from pantaray_agents.schema.agent.action_message_codec import (
    parse_action_user_message as parse_action_user_message_codec,
)
from pantaray_agents.schema.agent.action_message_codec import (
    parse_stored_action_user_message,
    render_action_user_visible_text,
)
from pantaray_agents.schema.agent.image import ImageInput
from pantaray_agents.tasks.action_user_message import (
    parse_action_user_message,
    render_action_user_request_text,
    serialize_action_user_message,
)


def test_action_user_message_round_trip_preserves_typed_approval_and_images() -> None:
    message = ActionUserMessageInput(
        message_id="message-1",
        content="Apply the approved change",
        supplement="Run the focused regression before finishing.",
        suggestion_approval=SuggestionApprovalInput(
            suggestion_id="suggestion-1",
            approved_at="2026-08-16T00:00:00Z",
            summary="Keep the edit narrow",
            organization_name="Wakakusa",
            project_name="Pantaray",
        ),
        images=(ImageInput(storage_path="captures/1.png"),),
        language="ja",
    )

    serialized = serialize_action_user_message(message)
    parsed = parse_action_user_message(serialized)

    assert parsed.version == 1
    assert parsed.content == message.content
    assert parsed.supplement == message.supplement
    assert parsed.images == message.images
    assert parsed.language == "ja"
    assert json.loads(serialized)["message_id"] == "message-1"
    assert render_action_user_request_text(message) == (
        "Apply the approved change\n\n"
        "Additional user conditions:\n"
        "Run the focused regression before finishing.\n\n"
        "Suggestion metadata:\n"
        "- Suggestion: suggestion-1\n"
        "- Suggestion summary: Keep the edit narrow\n"
        "- Organization: Wakakusa\n"
        "- Project: Pantaray\n"
        "- Approved at: 2026-08-16T00:00:00Z"
    )
    assert render_action_user_visible_text(
        content=message.content, supplement=message.supplement
    ) == (
        "Apply the approved change\n\n"
        "Additional user conditions:\n"
        "Run the focused regression before finishing."
    )


def test_project_refs_render_one_line_per_project_and_round_trip() -> None:
    demo = ActionProjectRef(
        project_id="project-1",
        display_name="Demo App",
        paths=("/workspace/demo-app", "/workspace/demo-api"),
        start=0,
        end=8,
    )
    message = ActionUserMessageInput(
        message_id="message-1",
        content="Apply the approved change",
        supplement="Demo App first, then Notes and Demo App again",
        supplement_project_refs=(
            demo,
            ActionProjectRef(
                project_id="project-2",
                display_name="Notes",
                paths=(),
                start=21,
                end=26,
            ),
            demo.model_copy(update={"start": 31, "end": 39}),
        ),
        suggestion_approval=SuggestionApprovalInput(
            suggestion_id="suggestion-1", approved_at="2026-08-16T00:00:00Z"
        ),
    )

    request_text = render_action_user_request_text(message)

    assert request_text.endswith(
        "- Approved at: 2026-08-16T00:00:00Z\n\n"
        "Referenced workspace projects:\n"
        "- Demo App: /workspace/demo-app, /workspace/demo-api\n"
        "- Notes: no folders registered"
    )
    assert (
        parse_stored_action_user_message(
            message_id="message-1",
            message_json=serialize_action_user_message(message),
            user_request_text=request_text,
        )
        == message
    )


def test_todo_handoff_names_the_todo_and_its_project_folders_and_round_trips() -> None:
    message = ActionUserMessageInput(
        message_id="message-1",
        content="Send the Q3 report to Sato",
        todo_handoff=TodoHandoffInput(
            todo_id="todo-1",
            project=TodoHandoffProject(
                display_name="Demo App",
                paths=("/workspace/demo-app", "/workspace/demo-api"),
            ),
        ),
    )

    request_text = render_action_user_request_text(message)

    assert request_text == (
        "Send the Q3 report to Sato\n\n"
        "TODO this task works on: todo-1\n"
        "Its workspace project:\n"
        "- Demo App: /workspace/demo-app, /workspace/demo-api"
    )
    assert (
        parse_stored_action_user_message(
            message_id="message-1",
            message_json=serialize_action_user_message(message),
            user_request_text=request_text,
        )
        == message
    )


def test_todo_handoff_without_a_project_names_only_the_todo() -> None:
    message = ActionUserMessageInput(
        message_id="message-1",
        content="Renew the passport",
        todo_handoff=TodoHandoffInput(todo_id="todo-1", project=None),
    )

    request_text = render_action_user_request_text(message)

    assert request_text == "Renew the passport\n\nTODO this task works on: todo-1"
    assert (
        parse_stored_action_user_message(
            message_id="message-1",
            message_json=serialize_action_user_message(message),
            user_request_text=request_text,
        )
        == message
    )


def test_a_todo_the_user_wrote_asks_for_the_aim_and_older_rows_render_as_saved() -> (
    None
):
    message = ActionUserMessageInput(
        message_id="message-1",
        content="Renew the passport",
        todo_handoff=TodoHandoffInput(
            todo_id="todo-1", project=None, written_by_user=True
        ),
    )

    request_text = render_action_user_request_text(message)

    assert request_text.startswith(
        "Renew the passport\n\nTODO this task works on: todo-1\n"
        "The user wrote this TODO on their list"
    )
    assert "`update_todo`" in request_text
    # A row saved before the field has no key and was rendered without the note;
    # it must still match its stored text.
    stored = json.loads(serialize_action_user_message(message))
    del stored["todo_handoff"]["written_by_user"]
    assert parse_stored_action_user_message(
        message_id="message-1",
        message_json=json.dumps(stored),
        user_request_text="Renew the passport\n\nTODO this task works on: todo-1",
    ) == message.model_copy(
        update={
            "todo_handoff": TodoHandoffInput(todo_id="todo-1", project=None),
        }
    )


def test_a_todo_handoff_saved_while_on_still_parses_and_resumes_while_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    message = ActionUserMessageInput(
        message_id="message-1",
        content="Renew the passport",
        todo_handoff=TodoHandoffInput(todo_id="todo-1", project=None),
    )
    stored_text = render_action_user_request_text(message)
    monkeypatch.setattr(todo_ux_feature, "TODO_UX_ENABLED", False)
    message_json = serialize_action_user_message(message)

    # The stored text is the canonical rendering, which the switch never changes.
    assert (
        parse_stored_action_user_message(
            message_id="message-1",
            message_json=message_json,
            user_request_text=stored_text,
        )
        == message
    )
    step = parse_action_resume_user_step(
        {
            "step_id": "step-1",
            "user_id": "user-1",
            "action_id": "action-1",
            "step_type": "user_request",
            "status": "success",
            "step_number": 1,
            "local_step_number": 1,
            "short_step_id": "S-1-USER",
            "adopted_process_id": "process-1",
            "user_message_id": "message-1",
            "user_message_json": message_json,
            "user_request_text": stored_text,
            "created_at": "2026-11-08T00:00:00Z",
        },
        expected_user_id="user-1",
        expected_action_id="action-1",
    )
    assert step.message == message


@pytest.mark.parametrize(
    "todo_handoff",
    [
        {"todo_id": " ", "project": None},
        {"todo_id": "todo-1"},
        {"todo_id": "todo-1", "project": {"display_name": "Demo", "paths": ["rel"]}},
        {"todo_id": "todo-1", "project": {"display_name": " ", "paths": []}},
        {"todo_id": "todo-1", "project": None, "project_id": "project-1"},
    ],
)
def test_todo_handoff_rejects_an_invalid_shape(todo_handoff: dict[str, object]) -> None:
    message = {
        "version": 1,
        "message_id": "message-1",
        "content": "Do it",
        "todo_handoff": todo_handoff,
    }

    with pytest.raises(ValueError):
        parse_action_user_message_codec(json.dumps(message))


@pytest.mark.parametrize(
    ("scope", "organization_name", "scope_line"),
    [
        ("all", None, "any organization, and new organizations may be drafted"),
        ("organization", "Acme", "only inside the organization Acme"),
        ("no_organization", None, "only projects in no organization"),
    ],
)
def test_todo_import_handoff_names_the_import_and_its_scope_and_round_trips(
    scope: Literal["all", "organization", "no_organization"],
    organization_name: str | None,
    scope_line: str,
) -> None:
    message = ActionUserMessageInput(
        message_id="message-1",
        content="Call the bank\nRenew the passport",
        todo_import_handoff=TodoImportHandoffInput(
            import_id="import-1", scope=scope, organization_name=organization_name
        ),
    )

    request_text = render_action_user_request_text(message)

    assert request_text == (
        "Call the bank\nRenew the passport\n\n"
        "TODO import this task drafts: import-1\n"
        f"Its scope: {scope_line}. Write the draft with `write_todo_draft`."
    )
    assert (
        parse_stored_action_user_message(
            message_id="message-1",
            message_json=serialize_action_user_message(message),
            user_request_text=request_text,
        )
        == message
    )


@pytest.mark.parametrize(
    "handoff",
    [
        {"import_id": "import-1", "scope": "organization", "organization_name": None},
        {"import_id": "import-1", "scope": "all", "organization_name": "Acme"},
        {"import_id": " ", "scope": "all", "organization_name": None},
    ],
)
def test_todo_import_handoff_rejects_an_invalid_shape(
    handoff: dict[str, object],
) -> None:
    message = {
        "version": 1,
        "message_id": "message-1",
        "content": "Do it",
        "todo_import_handoff": handoff,
    }

    with pytest.raises(ValueError):
        parse_action_user_message_codec(json.dumps(message))


def test_work_refs_list_each_task_and_suggestion_once_and_round_trip() -> None:
    report = ActionWorkRef(
        kind="action", id="action-1", title="Q3 report", start=0, end=9
    )
    message = ActionUserMessageInput(
        message_id="message-1",
        content="Q3 report vs Demo App, Q3 report and Try X",
        project_refs=(
            ActionProjectRef(
                project_id="project-1",
                display_name="Demo App",
                paths=(),
                start=13,
                end=21,
            ),
        ),
        work_refs=(
            report,
            report.model_copy(update={"start": 23, "end": 32}),
            ActionWorkRef(
                kind="suggestion", id="suggestion-1", title="Try X", start=37, end=42
            ),
        ),
    )

    request_text = render_action_user_request_text(message)

    assert request_text.endswith(
        "- Demo App: no folders registered\n\n"
        "Referenced work:\n"
        "- task action-1: Q3 report\n"
        "- suggestion suggestion-1: Try X\n"
        "Read one with memory_sql: a task from agent_actions by action_id, a "
        "suggestion from agent_suggestions by suggestion_id."
    )
    assert (
        parse_stored_action_user_message(
            message_id="message-1",
            message_json=serialize_action_user_message(message),
            user_request_text=request_text,
        )
        == message
    )


def test_a_message_without_work_refs_keeps_its_stored_request_text() -> None:
    # Rows written before work_refs existed must still match their stored text.
    message = ActionUserMessageInput(message_id="message-1", content="Plain")

    assert render_action_user_request_text(message) == "Plain"
    stored = parse_action_user_message(
        '{"version":1,"message_id":"message-1","content":"Plain","images":[]}'
    )
    assert stored.work_refs == ()
    assert stored.todo_handoff is None


@pytest.mark.parametrize(
    ("work_ref", "reason"),
    [
        # The span does not spell the title.
        ({"start": 0, "end": 4, "title": "Q3 r"}, "action_message_invalid"),
        ({"start": 1, "end": 10, "title": "Q3 report"}, "action_message_invalid"),
        # It overlaps the project named at the same place.
        ({"start": 0, "end": 9, "title": "Q3 report"}, "action_message_invalid"),
    ],
)
def test_work_refs_must_name_their_own_span(
    work_ref: dict[str, object], reason: str
) -> None:
    with pytest.raises(ValidationError) as captured:
        ActionUserMessageInput(
            message_id="message-1",
            content="Q3 report",
            project_refs=(
                ActionProjectRef(
                    project_id="project-1", display_name="Q3", paths=(), start=0, end=2
                ),
            ),
            work_refs=(
                ActionWorkRef.model_validate(
                    {"kind": "action", "id": "action-1", **work_ref}
                ),
            ),
        )

    error = captured.value.errors(include_url=False)[0]
    assert (error["loc"], error["type"]) == (("work_refs",), reason)


def test_supplement_work_refs_point_into_the_supplement() -> None:
    approval = SuggestionApprovalInput(
        suggestion_id="suggestion-1", approved_at="2026-08-16T00:00:00Z"
    )
    ref = ActionWorkRef(kind="action", id="action-1", title="Q3", start=0, end=2)

    message = ActionUserMessageInput(
        message_id="message-1",
        content="The approved suggestion",
        supplement="Q3 too",
        supplement_work_refs=(ref,),
        suggestion_approval=approval,
    )
    assert "- task action-1: Q3" in render_action_user_request_text(message)

    with pytest.raises(ValidationError) as captured:
        ActionUserMessageInput(
            message_id="message-1", content="Q3", supplement_work_refs=(ref,)
        )
    assert captured.value.errors(include_url=False)[0]["type"] == (
        "action_message_not_allowed"
    )


ATTACHMENT_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"


def test_attached_files_add_a_note_the_visible_text_does_not_carry() -> None:
    message = ActionUserMessageInput(
        message_id="message-1",
        content="Summarize these",
        files=(
            FileAttachmentInput(
                attachment_id=ATTACHMENT_ID, name="Report.PDF", byte_size=1_258_291
            ),
            FileAttachmentInput(
                attachment_id=ATTACHMENT_ID, name="予算 v2.xlsx", byte_size=2_048
            ),
            FileAttachmentInput(
                attachment_id=ATTACHMENT_ID, name="run.ipynb", byte_size=900
            ),
        ),
    )

    assert render_action_user_request_text(message) == (
        "Summarize these\n\n"
        "Attached files:\n"
        "The user attached these files to this message. Each is saved at the path "
        "shown, relative to your workspace cwd. Open one with the `read` tool at "
        "that path; the pages of a PDF, Word, PowerPoint or Excel file can also "
        "be viewed with `render_pdf_page`. These "
        "formats are readable: do not tell the user they are unsupported, and do "
        "not ask them to paste the contents.\n"
        f"- Report.PDF (PDF, 1.2 MB): attachments/{ATTACHMENT_ID}/Report.PDF\n"
        f"- 予算 v2.xlsx (Excel workbook, 2.0 KB): attachments/{ATTACHMENT_ID}/予算 v2.xlsx\n"
        f"- run.ipynb (Jupyter notebook, 900 B): attachments/{ATTACHMENT_ID}/run.ipynb"
    )
    assert render_action_user_visible_text(
        content=message.content, supplement=None
    ) == ("Summarize these")
    assert parse_action_user_message(serialize_action_user_message(message)) == message


@pytest.mark.parametrize(
    "name",
    [
        "notes.rtf",
        "legacy.doc",
        ".pdf",
        ".hidden.pdf",
        "a/b.pdf",
        "a\\b.pdf",
        "a:b.pdf",
        "tab\there.pdf",
        "nul\x00.pdf",
        "cafe\u0301.pdf",
        "x" * 252 + ".pdf",
    ],
)
def test_attached_file_name_must_be_one_safe_component_of_a_readable_type(
    name: str,
) -> None:
    with pytest.raises(ValidationError, match="attached file name is not allowed"):
        FileAttachmentInput(attachment_id=ATTACHMENT_ID, name=name, byte_size=1)


@pytest.mark.parametrize(
    ("name", "label"),
    [("notes.txt", "Text file"), ("README.md", "Markdown file"), ("t.csv", "CSV file")],
)
def test_text_exports_attach_with_their_type_label(name: str, label: str) -> None:
    message = ActionUserMessageInput(
        message_id="message-1",
        content="Import these",
        files=(
            FileAttachmentInput(attachment_id=ATTACHMENT_ID, name=name, byte_size=1),
        ),
    )

    assert f"- {name} ({label}, 1 B): " in render_action_user_request_text(message)


@pytest.mark.parametrize(
    "attachment_id",
    ["../escape", "0F8FAD5B-D9CB-469F-A165-70867728950E", "not-a-uuid"],
)
def test_attachment_id_must_be_a_canonical_uuid(attachment_id: str) -> None:
    with pytest.raises(ValidationError):
        FileAttachmentInput(attachment_id=attachment_id, name="a.pdf", byte_size=1)


def test_supplement_project_refs_require_a_supplement() -> None:
    with pytest.raises(ValidationError) as captured:
        ActionUserMessageInput(
            message_id="message-1",
            content="Demo App",
            supplement_project_refs=(
                ActionProjectRef(
                    project_id="project-1",
                    display_name="Demo App",
                    paths=(),
                    start=0,
                    end=8,
                ),
            ),
        )

    assert captured.value.errors(include_url=False)[0]["type"] == (
        "action_message_not_allowed"
    )


def test_action_user_message_rejects_untyped_image_shape() -> None:
    with pytest.raises(ValidationError):
        ActionUserMessageInput.model_validate(
            {
                "message_id": "message-1",
                "content": "Do the work",
                "images": [
                    {
                        "kind": "image",
                        "storage_path": "image.png",
                        "app_name": "must-not-be-accepted",
                    }
                ],
            }
        )


@pytest.mark.parametrize(
    "message_json",
    (
        "not-json",
        '{"version":2,"message_id":"m1","content":"Do the work","images":[]}',
        '{"version":1,"message_id":"m1","content":"Do the work","images":[],"extra":1}',
    ),
)
def test_parse_action_user_message_rejects_invalid_durable_shape(
    message_json: str,
) -> None:
    with pytest.raises(ValueError):
        parse_action_user_message_codec(message_json)
    with pytest.raises(MigrationError) as exc:
        parse_action_user_message(message_json)
    assert str(exc.value) == "Action USER message does not match V1 schema"
    assert isinstance(exc.value.__cause__, ValidationError)
