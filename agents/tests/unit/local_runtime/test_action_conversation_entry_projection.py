import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from pantaray_agents.agents.action_agent.runtime.handlers.tool_runtime.approval_preparation import (
    build_approval_denied_preparation,
)
from pantaray_agents.agents.action_agent.runtime.handlers.tool_runtime.zanei import (
    RECORDING_UNAVAILABLE_MESSAGE,
)
from pantaray_agents.agents.action_agent.tools import TOOL_REGISTRY
from pantaray_agents.local_runtime.action_conversation.entry_projection import (
    ActionConversationEntryIntegrityError,
    project_action_tool_entry,
    project_action_user_entry,
)
from pantaray_agents.local_runtime.action_conversation.history_queries import (
    ActionHistoryToolRow,
    ActionHistoryUserRow,
)
from pantaray_agents.local_runtime.runtime.action_message_models import (
    ACTION_USER_STEP_NAME,
)
from pantaray_agents.local_runtime.tooling.brokering.broker_patch_read_gate import (
    build_needs_read_output,
)
from pantaray_agents.local_runtime.tooling.brokering.broker_protocol import (
    ApplyPatchUpdateChange,
)
from pantaray_agents.local_runtime.tooling.brokering.broker_structured_patch import (
    StructuredPatchFileChange,
    create_patch_diff,
)
from pantaray_agents.local_runtime.tooling.tool_result_storage import (
    ACTION_TOOL_RESULT_INLINE_CHARACTER_LIMIT,
    release_stored_tool_result,
    store_tool_result,
)
from pantaray_agents.schema.action_conversation import ActionStepStatus
from pantaray_agents.schema.agent.action_message import (
    ActionProjectRef,
    ActionUserMessageInput,
    ActionWorkRef,
    ChatHandoffInput,
    FileAttachmentInput,
    SuggestionApprovalInput,
)
from pantaray_agents.schema.agent.action_message_codec import (
    render_action_user_request_text,
    serialize_action_user_message,
)
from pantaray_agents.schema.agent.image import ImageInput
from pantaray_agents.schema.tool_result import (
    FormalToolStepOutput,
    build_runtime_tool_error_output,
)


def _modern_user_row(
    supplement: str | None = "Run the focused regression.",
) -> ActionHistoryUserRow:
    message = ActionUserMessageInput(
        message_id="message-1",
        content="Apply the change",
        images=(ImageInput(storage_path="captures/1.png"),),
        supplement=supplement,
        suggestion_approval=SuggestionApprovalInput(
            suggestion_id="suggestion-1",
            approved_at="2026-08-30T00:00:00Z",
            summary="Private provenance",
        ),
    )
    return ActionHistoryUserRow(
        step_id="step-1",
        step_number=1,
        accepted_sequence=1,
        user_message_id=message.message_id,
        user_message_json=serialize_action_user_message(message),
        user_request_text=render_action_user_request_text(message),
        adopted_process_id="run-1",
        expected_process_id=None,
        adoption_canceled_at=None,
        step_name=ACTION_USER_STEP_NAME,
    )


def _tool_output(
    *, status: str = "success", output: object = "done", storage: str = "inline_json"
) -> str:
    return FormalToolStepOutput.model_validate(
        {
            "schema_version": 1,
            "status": status,
            "output": output,
            "output_storage_kind": storage,
            "output_owner_kind": "action_step",
        }
    ).model_dump_json()


@pytest.mark.parametrize("supplement", [None, "Run the focused regression."])
def test_projects_proposal_separately_without_internal_suggestion_metadata(
    supplement: str | None,
) -> None:
    entry = project_action_user_entry(_modern_user_row(supplement))

    assert entry.status == "adopted"
    assert entry.step_number == 1
    assert entry.content == supplement
    assert entry.model_dump(mode="json")["approved_suggestion"] == {
        "suggestion_id": "suggestion-1",
        "content": "Apply the change",
    }
    assert entry.images[0].storage_path == "captures/1.png"


_DEMO_REF = ActionProjectRef(
    project_id="project-1",
    display_name="Demo App",
    paths=("/workspace/demo-app",),
    start=6,
    end=14,
)


_CHECK_REF = ActionWorkRef(kind="action", id="action-2", title="Check", start=0, end=5)


@pytest.mark.parametrize(
    "message",
    [
        ActionUserMessageInput(
            message_id="message-1",
            content="Check Demo App",
            project_refs=(_DEMO_REF,),
            work_refs=(_CHECK_REF,),
        ),
        ActionUserMessageInput(
            message_id="message-1",
            content="Apply the change",
            supplement="Check Demo App",
            supplement_project_refs=(_DEMO_REF,),
            supplement_work_refs=(_CHECK_REF,),
            suggestion_approval=SuggestionApprovalInput(
                suggestion_id="suggestion-1", approved_at="2026-08-30T00:00:00Z"
            ),
        ),
    ],
)
def test_named_projects_and_work_follow_the_text_the_entry_shows(
    message: ActionUserMessageInput,
) -> None:
    row = replace(
        _modern_user_row(),
        user_message_json=serialize_action_user_message(message),
        user_request_text=render_action_user_request_text(message),
    )

    entry = project_action_user_entry(row)

    assert entry.content == "Check Demo App"
    assert entry.model_dump(mode="json")["project_refs"] == [
        {"display_name": "Demo App", "start": 6, "end": 14}
    ]
    assert entry.model_dump(mode="json")["work_refs"] == [
        {"kind": "action", "id": "action-2", "title": "Check", "start": 0, "end": 5}
    ]


def test_attached_files_show_by_name_and_size_without_the_model_note() -> None:
    message = ActionUserMessageInput(
        message_id="message-1",
        content="Summarize this",
        files=(
            FileAttachmentInput(
                attachment_id="0f8fad5b-d9cb-469f-a165-70867728950e",
                name="report.pdf",
                byte_size=2_048,
            ),
        ),
    )
    row = replace(
        _modern_user_row(),
        user_message_json=serialize_action_user_message(message),
        user_request_text=render_action_user_request_text(message),
    )

    entry = project_action_user_entry(row).model_dump(mode="json")

    assert entry["content"] == "Summarize this"
    assert entry["files"] == [{"name": "report.pdf", "byte_size": 2_048}]


def test_ordinary_user_text_is_not_interpreted_as_proposal_metadata() -> None:
    message = ActionUserMessageInput(
        message_id="message-1",
        content="Apply the change\n\nAdditional user conditions:\nKeep this text.",
    )
    row = replace(
        _modern_user_row(),
        user_message_json=serialize_action_user_message(message),
        user_request_text=render_action_user_request_text(message),
    )
    entry = project_action_user_entry(row)
    assert entry.content == message.content
    assert entry.approved_suggestion is None


@pytest.mark.parametrize(
    "row",
    [
        pytest.param(
            lambda row: replace(row, user_message_id="other"),
            id="message-identity",
        ),
        pytest.param(
            lambda row: replace(row, user_request_text="other"),
            id="request-text",
        ),
        pytest.param(
            lambda row: replace(row, user_message_json=None),
            id="partial-null",
        ),
        pytest.param(
            lambda row: replace(row, user_message_json="{}"),
            id="invalid-json-shape",
        ),
    ],
)
def test_rejects_corrupt_modern_user(
    row: Callable[[ActionHistoryUserRow], ActionHistoryUserRow],
) -> None:
    with pytest.raises(ActionConversationEntryIntegrityError):
        project_action_user_entry(row(_modern_user_row()))


def test_projects_legacy_user_from_durable_text_without_images() -> None:
    entry = project_action_user_entry(
        ActionHistoryUserRow(
            "legacy-step",
            1,
            1,
            None,
            None,
            "Preserved request",
            "run-1",
            None,
            None,
            ACTION_USER_STEP_NAME,
        )
    )

    assert (
        entry.step_number,
        entry.message_id,
        entry.content,
        entry.images,
        entry.status,
    ) == (
        1,
        None,
        "Preserved request",
        (),
        "adopted",
    )


@pytest.mark.parametrize(
    ("canceled_at", "expected"),
    [(None, "pending"), ("2026-08-30T00:00:00Z", "not_executed")],
)
def test_projects_unadopted_user_status(canceled_at: str | None, expected: str) -> None:
    row = replace(
        _modern_user_row(),
        step_number=None,
        adopted_process_id=None,
        adoption_canceled_at=canceled_at,
    )

    entry = project_action_user_entry(row)
    assert (entry.status, entry.step_number) == (expected, None)
    assert entry.content == "Run the focused regression."
    assert entry.approved_suggestion is not None
    assert entry.approved_suggestion.content == "Apply the change"


@pytest.mark.parametrize(
    ("status", "tool_output", "expected"),
    [
        ("processing", _tool_output(status="processing"), False),
        ("success", None, False),
        ("success", _tool_output(output={"content": "done"}), True),
        (
            "success",
            _tool_output(
                output={
                    "storage": "action_file",
                    "path": "tool-results/output.json",
                    "media_type": "application/json",
                    "byte_size": 12,
                    "character_count": 12,
                    "line_count": 1,
                },
                storage="action_file",
            ),
            True,
        ),
        (
            "success",
            _tool_output(
                output={
                    "storage": "action_file",
                    "path": "tool-results/output.bin",
                    "media_type": "application/octet-stream",
                    "byte_size": 12,
                },
                storage="action_file",
            ),
            False,
        ),
    ],
)
def test_projects_tool_output_availability(
    status: ActionStepStatus, tool_output: str | None, expected: bool
) -> None:
    entry = project_action_tool_entry(
        ActionHistoryToolRow("step-1", 1, "bash", status, tool_output, None, "run-1")
    )

    assert entry.output_available is expected


def _tool_attachment(**overrides: object) -> dict[str, object]:
    attachment: dict[str, object] = {
        "type": "file",
        "source_kind": "local_image_blob",
        "mime_type": "image/png",
        "path": "screen-abc.png",
        "storage_path": "user-1/2026-09-08/11111111-1111-4111-8111-111111111111.png",
        "ref": "tool_attachment:abc",
        "byte_size": 12,
    }
    attachment.update(overrides)
    return attachment


def test_projects_captured_images_from_the_durable_tool_output() -> None:
    entry = project_action_tool_entry(
        ActionHistoryToolRow(
            "step-1",
            1,
            "capture_screen",
            "success",
            _tool_output(
                output={"status": "captured", "attachments": [_tool_attachment()]}
            ),
            None,
            "run-1",
        )
    )

    assert [image.storage_path for image in entry.images] == [
        "user-1/2026-09-08/11111111-1111-4111-8111-111111111111.png"
    ]


def test_projects_every_drawn_pdf_page_as_its_own_image() -> None:
    """One render step attaches several images; the row shows all of them."""

    drawn = [
        f"user-1/2026-09-19/{d * 8}-{d * 4}-4{d * 3}-8{d * 3}-{d * 12}.webp"
        for d in ("2", "3")
    ]
    output = {
        "kind": "pdf_pages",
        "attachments": [
            _tool_attachment(mime_type="image/webp", storage_path=path)
            for path in drawn
        ],
    }

    entry = project_action_tool_entry(
        ActionHistoryToolRow(
            "step-1",
            1,
            "render_pdf_page",
            "success",
            _tool_output(output=output),
            None,
            "run-1",
        )
    )

    assert [image.storage_path for image in entry.images] == drawn


@pytest.mark.parametrize(
    "attachment",
    [
        pytest.param(
            {
                "type": "file",
                "mime_type": "text/plain",
                "path": "notes.txt",
                "ref": "tool_attachment:abc",
                "byte_size": 12,
            },
            id="workspace-read-attachment",
        ),
        pytest.param(
            _tool_attachment(mime_type="application/pdf"),
            id="local-blob-that-is-not-an-image",
        ),
        pytest.param(
            _tool_attachment(storage_path="  "),
            id="unnamed-image",
        ),
    ],
)
def test_exposes_no_image_for_a_non_image_tool_attachment(
    attachment: dict[str, object],
) -> None:
    entry = project_action_tool_entry(
        ActionHistoryToolRow(
            "step-1",
            1,
            "read_file",
            "success",
            _tool_output(output={"kind": "attachment", "attachments": [attachment]}),
            None,
            "run-1",
        )
    )

    assert entry.images == ()


@pytest.mark.parametrize(
    "tool_output",
    ["{}", _tool_output(status="success")],
    ids=["invalid-envelope", "status-mismatch"],
)
def test_rejects_corrupt_terminal_tool_output(tool_output: str) -> None:
    with pytest.raises(ActionConversationEntryIntegrityError):
        project_action_tool_entry(
            ActionHistoryToolRow(
                "step-1", 1, "bash", "timeout", tool_output, None, "run-1"
            )
        )


def test_rejects_processing_tool_with_terminal_output() -> None:
    with pytest.raises(ActionConversationEntryIntegrityError):
        project_action_tool_entry(
            ActionHistoryToolRow(
                "step-1", 1, "bash", "processing", _tool_output(), None, "run-1"
            )
        )


@pytest.mark.parametrize(
    ("tool_id", "status", "reported"),
    [
        pytest.param("render_html_page", "success", {"kind": "html_pages"}, id="drawn"),
        pytest.param("save_html_as_pdf", "success", {"status": "saved"}, id="saved"),
        pytest.param(
            "browser",
            "success",
            {"status": "ok", "action": "navigate", "data": {}},
            id="browser",
        ),
        pytest.param(
            "render_html_page",
            "error",
            {"status": "error", "error": {"message": "timed out"}},
            id="failed-after-reaching-the-network",
        ),
        pytest.param(
            "bash",
            "error",
            {"status": "error", "exit_code": 1, "stdout": "", "stderr": "x"},
            id="command-that-failed-after-connecting",
        ),
        pytest.param(
            "run_python",
            "success",
            {"status": "success", "exit_code": 0, "stdout": "", "stderr": ""},
            id="python",
        ),
    ],
)
def test_names_each_host_a_page_reached_once_and_its_port_only_when_unusual(
    tool_id: str, status: ActionStepStatus, reported: dict[str, object]
) -> None:
    network = [
        {"host": "fonts.googleapis.com", "port": 443},
        {"host": "fonts.gstatic.com", "port": 443},
        # The same host over plain http is the same destination on the row.
        {"host": "fonts.googleapis.com", "port": 80},
        {"host": "charts.example", "port": 8443},
    ]

    entry = project_action_tool_entry(
        ActionHistoryToolRow(
            "step-1",
            1,
            tool_id,
            status,
            _tool_output(status=status, output={**reported, "network": network}),
            None,
            "run-1",
        )
    )

    assert entry.network_hosts == (
        "fonts.googleapis.com",
        "fonts.gstatic.com",
        "charts.example:8443",
    )


def test_projects_the_row_subject_and_result_preview_together() -> None:
    entry = project_action_tool_entry(
        ActionHistoryToolRow(
            "step-1",
            1,
            "read",
            "success",
            _tool_output(output="first line\nsecond line"),
            '{"tool_id":"read","args":{"path":"tests/test_retrieval.py"}}',
            "run-1",
        )
    )

    assert entry.subject == "tests/test_retrieval.py"
    assert entry.output_preview == "first line second line"


@pytest.mark.parametrize(
    ("status", "tool_output"),
    [
        pytest.param(
            "processing", _tool_output(status="processing"), id="still-running"
        ),
        pytest.param(
            "success",
            _tool_output(
                output={
                    "storage": "action_file",
                    "path": "output-0.bin",
                    "media_type": "application/octet-stream",
                    "byte_size": 12,
                },
                storage="action_file",
            ),
            id="binary-attachment",
        ),
    ],
)
def test_previews_no_output_the_page_cannot_read(
    status: ActionStepStatus, tool_output: str
) -> None:
    entry = project_action_tool_entry(
        ActionHistoryToolRow(
            "step-1", 1, "capture_screen", status, tool_output, None, "run-1"
        )
    )

    assert entry.output_preview is None


@pytest.mark.parametrize(
    ("tool_id", "output", "expected"),
    [
        pytest.param(
            "apply_patch",
            {
                "kind": "approval_denied",
                "approval_status": "denied",
                "approval_session_id": "session-1",
                "tool_request_id": "request-1",
                "tool_id": "apply_patch",
                "executed": False,
                "message": "The requested tool call was denied by the user.",
            },
            "denied",
            id="approval-denied",
        ),
        pytest.param(
            "zanei_timeline",
            {
                "status": "recording_unavailable",
                "message": RECORDING_UNAVAILABLE_MESSAGE,
            },
            "unavailable",
            id="recording-unavailable",
        ),
        pytest.param(
            "apply_patch",
            {"kind": "patch_applied", "executed": True},
            "completed",
            id="applied",
        ),
        pytest.param(
            "zanei_timeline",
            {"events": [], "has_more": False},
            "completed",
            id="read",
        ),
        pytest.param("read", "first line", "completed", id="prose-result"),
        # A message sent instead of answering: the asked call and the rest of its batch.
        pytest.param(
            "bash",
            {"kind": "approval_set_aside"},
            "approval_set_aside",
            id="approval-set-aside",
        ),
        pytest.param(
            "bash", {"kind": "message_arrived"}, "message_arrived", id="message-arrived"
        ),
    ],
)
def test_projects_what_the_tool_actually_did(
    tool_id: str, output: object, expected: str
) -> None:
    entry = project_action_tool_entry(
        ActionHistoryToolRow(
            "step-1", 1, tool_id, "success", _tool_output(output=output), None, "run-1"
        )
    )

    assert (entry.status, entry.outcome) == ("success", expected)


_RENDERER_PREPARING_BODY = {
    "kind": "renderer_preparing",
    "path": "slides.pptx",
    "message": "Continue with read and try again later.",
}


@pytest.mark.parametrize(
    ("status", "output", "expected"),
    [
        pytest.param("success", _RENDERER_PREPARING_BODY, "preparing", id="preparing"),
        pytest.param(
            "error",
            _RENDERER_PREPARING_BODY,
            "completed",
            id="failed-step-is-not-preparing",
        ),
        pytest.param(
            "success",
            {**_RENDERER_PREPARING_BODY, "kind": "pdf_pages"},
            "completed",
            id="drawn-pages",
        ),
    ],
)
def test_projects_a_page_render_waiting_for_its_renderer(
    status: ActionStepStatus, output: object, expected: str
) -> None:
    entry = project_action_tool_entry(
        ActionHistoryToolRow(
            "step-1",
            1,
            "render_pdf_page",
            status,
            _tool_output(status=status, output=output),
            '{"tool_id":"render_pdf_page","args":{"path":"slides.pptx","pages":[1]}}',
            "run-1",
        )
    )

    assert (entry.outcome, entry.subject) == (expected, "slides.pptx")


def test_projects_a_denied_approval_the_gated_tool_actually_persists() -> None:
    """The denial the runtime writes must read as denied, field names included."""

    preparation = build_approval_denied_preparation(
        step_id="step-1",
        tool_def=TOOL_REGISTRY["apply_patch"],
        tool_request_id="request-1",
        approval_session_id="session-1",
        requested_at="2026-09-01T00:00:00Z",
    )

    entry = project_action_tool_entry(
        ActionHistoryToolRow(
            "step-1",
            1,
            "apply_patch",
            preparation.result.status,
            _tool_output(output=preparation.result.output),
            '{"tool_id":"apply_patch","args":{"changes":[{"path":"src/app.py"}]}}',
            "run-1",
        )
    )

    assert (entry.status, entry.outcome, entry.subject) == (
        "success",
        "denied",
        "src/app.py",
    )


def _handoff_row(message: ActionUserMessageInput) -> ActionHistoryUserRow:
    return replace(
        _modern_user_row(),
        user_message_id=message.message_id,
        user_message_json=serialize_action_user_message(message),
        user_request_text=render_action_user_request_text(message),
    )


def test_what_the_chat_wrote_is_pantarays_and_the_task_is_told_so() -> None:
    note_only = ActionUserMessageInput(
        message_id="chat-1",
        content="Continue from that history and list the customers.",
        chat_handoff=ChatHandoffInput(relayed_item_ids=()),
    )
    relayed = ActionUserMessageInput(
        message_id="chat-2",
        content="Come up with three puns",
        chat_handoff=ChatHandoffInput(
            relayed_item_ids=("item-1",), note="Keep them work-safe."
        ),
    )

    instruction = project_action_user_entry(_handoff_row(note_only))
    words = project_action_user_entry(_handoff_row(relayed))

    # The chat's own instruction is never shown as the user's message.
    assert instruction.content is None
    assert instruction.chat_note == "Continue from that history and list the customers."
    # Relayed words stay the user's, with the chat's note beside them.
    assert words.content == "Come up with three puns"
    assert words.chat_note == "Keep them work-safe."
    # The task reads whose words are whose; the text itself stays first.
    told = render_action_user_request_text(note_only)
    assert told.startswith("Continue from that history and list the customers.\n\n")
    assert "it is not the user's own words" in told
    assert render_action_user_request_text(relayed) == (
        "Come up with three puns\n\nYour note from your chat with the user (you "
        "wrote this; it is not the user's own words):\nKeep them work-safe."
    )


def test_a_chat_note_on_an_approval_stays_pantarays() -> None:
    message = ActionUserMessageInput(
        message_id="chat-3",
        content="Draft the case study.",
        supplement="その条件でお願い",
        suggestion_approval=SuggestionApprovalInput(
            suggestion_id="suggestion-1", approved_at="2026-08-30T00:00:00Z"
        ),
        chat_handoff=ChatHandoffInput(
            relayed_item_ids=("item-1",), note="社名は匿名化する"
        ),
    )
    entry = project_action_user_entry(_handoff_row(message))
    assert entry.approved_suggestion is not None
    assert entry.content == "その条件でお願い"
    assert entry.chat_note == "社名は匿名化する"


_UPDATE_CHANGE = {
    "op": "update",
    "path": "page.html",
    "edits": [{"old_lines": ["b"], "new_lines": ["c"]}],
}


def _patch_row(
    change: dict[str, object], output: object, *, status: ActionStepStatus = "success"
) -> ActionHistoryToolRow:
    return ActionHistoryToolRow(
        "step-1",
        1,
        "apply_patch",
        status,
        _tool_output(status=status, output=output),
        json.dumps({"tool_id": "apply_patch", "args": {"changes": [change]}}),
        "run-1",
    )


@pytest.mark.parametrize(
    ("change", "old_text", "new_text", "expected"),
    [
        (_UPDATE_CHANGE, "a\nb", "a\nc", ("update", 1, 1)),
        (
            {
                "op": "add",
                "path": "page.html",
                "new_lines": ["x", "y"],
                "trailing_newline": True,
            },
            "",
            "x\ny\n",
            ("add", 2, 0),
        ),
        ({"op": "delete", "path": "page.html"}, "x\ny\n", "", ("delete", 0, 2)),
    ],
    ids=["update", "add", "delete"],
)
def test_projects_an_applied_patch_as_its_line_counts(
    change: dict[str, object],
    old_text: str,
    new_text: str,
    expected: tuple[str, int, int],
) -> None:
    diff = create_patch_diff(
        StructuredPatchFileChange(
            operation=change["op"],  # type: ignore[arg-type]
            path="page.html",
            old_text=old_text,
            new_text=new_text,
        )
    )
    output = {"status": "success", "applied_paths": ["/w/page.html"], "diff": diff}

    entry = project_action_tool_entry(_patch_row(change, output))

    assert entry.outcome == "completed"
    assert entry.file_edit is not None
    assert (
        entry.file_edit.operation,
        entry.file_edit.added_lines,
        entry.file_edit.removed_lines,
    ) == expected


def test_a_patch_held_for_a_read_does_not_claim_an_edit() -> None:
    output = build_needs_read_output(
        path="page.html",
        text="a\nb\n",
        change=ApplyPatchUpdateChange.model_validate(_UPDATE_CHANGE),
    )

    entry = project_action_tool_entry(_patch_row(_UPDATE_CHANGE, output))

    assert (entry.status, entry.outcome, entry.file_edit) == (
        "success",
        "needs_read",
        None,
    )


@pytest.mark.parametrize(
    ("status", "output", "storage"),
    [
        (
            "error",
            build_runtime_tool_error_output(error_type="X", message="failed"),
            "inline_json",
        ),
        (
            "success",
            {
                "storage": "action_file",
                "path": "tool-results/output.json",
                "media_type": "application/json",
                "byte_size": 30_000,
                "character_count": 30_000,
                "line_count": 900,
            },
            "action_file",
        ),
    ],
    ids=["failed", "spilled"],
)
def test_a_patch_without_an_inline_diff_has_no_line_counts(
    status: ActionStepStatus, output: object, storage: str
) -> None:
    row = _patch_row(_UPDATE_CHANGE, output, status=status)
    row = replace(
        row, tool_output=_tool_output(status=status, output=output, storage=storage)
    )

    assert project_action_tool_entry(row).file_edit is None


def test_a_long_file_held_for_a_read_does_not_claim_an_edit(tmp_path: Path) -> None:
    """The returned file text pushes the result out of line; the outcome must survive."""

    output = build_needs_read_output(
        path="page.html",
        text="b\n" + "x" * 30_000 + "\n",
        change=ApplyPatchUpdateChange.model_validate(_UPDATE_CHANGE),
    )
    stored = store_tool_result(
        action_tool_results_path=tmp_path, invocation_id="step-1", output=output
    )
    assert release_stored_tool_result(stored) is None
    assert stored.storage_kind == "action_file"
    assert len(json.dumps(output)) > ACTION_TOOL_RESULT_INLINE_CHARACTER_LIMIT
    row = replace(
        _patch_row(_UPDATE_CHANGE, None),
        tool_output=_tool_output(output=stored.output_json, storage="action_file"),
    )

    entry = project_action_tool_entry(row)

    assert (entry.outcome, entry.file_edit) == ("needs_read", None)


def test_a_diff_stored_before_unterminated_lines_were_marked_has_no_counts() -> None:
    output = {
        "status": "success",
        "applied_paths": ["/w/page.html"],
        "diff": "--- page.html\n+++ page.html\n@@ -1,2 +1,2 @@\n a\n-b+c",
    }

    entry = project_action_tool_entry(_patch_row(_UPDATE_CHANGE, output))

    assert (entry.outcome, entry.file_edit) == ("completed", None)


@pytest.mark.parametrize(
    ("tool_id", "expected"),
    [("create_hook", "task.conversation-1"), ("delete_hook", None)],
)
def test_names_the_schedule_a_create_hook_step_saved(
    tool_id: str, expected: str | None
) -> None:
    # Catches a saved schedule the conversation cannot show where it was set, or a
    # deleted one shown as if this step had saved it.
    entry = project_action_tool_entry(
        ActionHistoryToolRow(
            "step-1",
            1,
            tool_id,
            "success",
            _tool_output(
                output={"status": "created", "hook_id": "task.conversation-1"}
            ),
            None,
            "run-1",
        )
    )

    assert entry.hook_id == expected
