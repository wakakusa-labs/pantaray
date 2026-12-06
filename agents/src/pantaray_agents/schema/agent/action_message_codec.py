"""Pure codec for the canonical durable Action USER message."""

from __future__ import annotations

from pydantic import TypeAdapter, ValidationError

from .action_message import (
    ACTION_FILE_TYPE_LABEL_BY_EXTENSION,
    ActionProjectRef,
    ActionUserMessageInput,
    ActionWorkRef,
    AddedSuggestionInput,
    FileAttachmentInput,
    SuggestionApprovalInput,
    TodoHandoffInput,
    TodoImportHandoffInput,
    TodoProjectChangeInput,
)

_ACTION_USER_MESSAGE_ADAPTER = TypeAdapter(ActionUserMessageInput)
# The model sees only this note, never the file, so it says how to open each one.
_ATTACHED_FILES_PREAMBLE = (
    "Attached files:\n"
    "The user attached these files to this message. Each is saved at the path "
    "shown, relative to your workspace cwd. Open one with the `read` tool at "
    "that path; the pages of a PDF, Word, PowerPoint or Excel file can also "
    "be viewed with `render_pdf_page`. These "
    "formats are readable: do not tell the user they are unsupported, and do "
    "not ask them to paste the contents."
)
_SUGGESTION_FILES_PREAMBLE = (
    "Files from the suggestion:\n"
    "You made these files for the suggestion this task continues; the user did "
    "not attach them. Each is copied to the path shown, relative to your "
    "workspace cwd, and that copy is the one to work on. Open one with the "
    "`read` tool at that path."
)
_ADDED_SUGGESTIONS_PREAMBLE = (
    "Before this message, you sent the user these messages in this "
    "conversation, oldest first:"
)
_ADDED_SUGGESTION_FILES_PREAMBLE = (
    "Files you made with it, each copied to the path shown, relative to your "
    "workspace cwd; open one with the `read` tool at that path:"
)
_BYTES_PER_KILOBYTE = 1024
# What the chat wrote when it handed work over is Pantaray's, so the task is told
# whose words are whose. The text itself stays first: titles and search read it.
_CHAT_INSTRUCTION_TRAILER = (
    "(You wrote the instruction above in your chat with the user when you "
    "handed this work over; it is not the user's own words.)"
)
# What the user calls a task is an Action here; the model knows it as a task.
_WORK_REF_LABEL = {"action": "task", "suggestion": "suggestion"}
# Both the chat and a task read these rows with their memory_sql tool.
_WORK_REFS_TRAILER = (
    "Read one with memory_sql: a task from agent_actions by action_id, a "
    "suggestion from agent_suggestions by suggestion_id."
)
# A line on the user's TODO list may be one task or an outcome they want, and
# the line stays as they wrote it. Saying the aim lets the user correct it by
# replying. It names the point `update_todo` reports as done, so the aim the
# user reads and the check on their list mean the same. It does not wait for an
# answer.
_USER_TODO_AIM_NOTE = (
    "The user wrote this TODO on their list, where a line may be one task or an "
    "outcome they want, and Pantaray started it now. Open your first message to "
    "the user with one sentence on what this work aims to reach, as you read it "
    "from the line and what you know of the work: the outcome the user is "
    "after, even one you cannot bring about yourself, such as the other side "
    "accepting a proposal, but no later outcome the line does not imply. Say it "
    "as the aim of the work, not as when the TODO counts as done, though it is "
    "the point where you report it done with `update_todo`. When the line "
    "already names that outcome, such as a message to send, skip that sentence. "
    "Do not wait for the user to confirm it: go on with the work, and they will "
    "reply if the aim is off."
)
_CHAT_NOTE_HEADING = (
    "Your note from your chat with the user (you wrote this; it is not the "
    "user's own words):"
)


def serialize_action_user_message(message: ActionUserMessageInput) -> str:
    return message.model_dump_json()


def parse_action_user_message(message_json: str) -> ActionUserMessageInput:
    return _ACTION_USER_MESSAGE_ADAPTER.validate_json(message_json)


def parse_stored_action_user_message(
    *, message_id: str | None, message_json: str | None, user_request_text: str
) -> ActionUserMessageInput | None:
    """Validate the durable envelope; legacy rows have no typed attribution."""
    if message_id is None and message_json is None:
        return None
    if message_id is None or message_json is None:
        raise ValueError("Action USER message identity and JSON must both be present")
    try:
        message = parse_action_user_message(message_json)
    except ValidationError as exc:
        raise ValueError(
            "Action USER message JSON violates the durable schema"
        ) from exc
    if (
        message.message_id != message_id
        or render_action_user_request_text(message) != user_request_text
    ):
        raise ValueError("Action USER message identity or request text is inconsistent")
    return message


def render_action_user_visible_text(*, content: str, supplement: str | None) -> str:
    sections = [content]
    if supplement is not None:
        sections.append(f"Additional user conditions:\n{supplement}")
    return "\n\n".join(sections)


def render_action_user_request_text(message: ActionUserMessageInput) -> str:
    handoff = message.chat_handoff
    if message.is_chat_instruction:
        sections = [message.content, _CHAT_INSTRUCTION_TRAILER]
    else:
        sections = [
            render_action_user_visible_text(
                content=message.content, supplement=message.supplement
            )
        ]
        if handoff is not None and handoff.note is not None:
            sections.append(f"{_CHAT_NOTE_HEADING}\n{handoff.note}")
    if message.added_suggestions:
        sections.append(_render_added_suggestions(message.added_suggestions))
    approval = message.suggestion_approval
    if approval is not None:
        metadata_lines = _render_suggestion_metadata(approval)
        sections.append("Suggestion metadata:\n" + "\n".join(metadata_lines))
    if message.suggestion_files:
        sections.append(
            "\n".join(
                [_SUGGESTION_FILES_PREAMBLE]
                + [f"- {path}" for path in message.suggestion_files]
            )
        )
    if message.todo_handoff is not None:
        sections.append(_render_todo_handoff(message.todo_handoff))
    if message.todo_project_change is not None:
        sections.append(_render_todo_project_change(message.todo_project_change))
    if message.todo_import_handoff is not None:
        sections.append(_render_todo_import_handoff(message.todo_import_handoff))
    project_refs = (*message.project_refs, *message.supplement_project_refs)
    if project_refs:
        sections.append(render_project_refs(project_refs))
    work_refs = (*message.work_refs, *message.supplement_work_refs)
    if work_refs:
        sections.append(render_work_refs(work_refs))
    if message.files:
        sections.append(_render_files(message.files))
    return "\n\n".join(sections)


def _render_added_suggestions(added: tuple[AddedSuggestionInput, ...]) -> str:
    blocks = [_ADDED_SUGGESTIONS_PREAMBLE]
    for suggestion in added:
        lines = [suggestion.text]
        if suggestion.files:
            lines.append(_ADDED_SUGGESTION_FILES_PREAMBLE)
            lines.extend(f"- {path}" for path in suggestion.files)
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _render_suggestion_metadata(approval: SuggestionApprovalInput) -> list[str]:
    metadata_lines = [f"- Suggestion: {approval.suggestion_id}"]
    if approval.summary:
        metadata_lines.append(f"- Suggestion summary: {approval.summary}")
    if approval.organization_name:
        metadata_lines.append(f"- Organization: {approval.organization_name}")
    if approval.project_name:
        metadata_lines.append(f"- Project: {approval.project_name}")
    metadata_lines.append(f"- Approved at: {approval.approved_at}")
    return metadata_lines


def _render_todo_handoff(handoff: TodoHandoffInput) -> str:
    lines = [f"TODO this task works on: {handoff.todo_id}"]
    if handoff.project is not None:
        lines += [
            "Its workspace project:",
            _render_project_line(handoff.project.display_name, handoff.project.paths),
        ]
    if handoff.written_by_user:
        lines.append(_USER_TODO_AIM_NOTE)
    return "\n".join(lines)


def _render_todo_project_change(change: TodoProjectChangeInput) -> str:
    if change.project is None:
        return "The TODO this task works on now belongs to no project."
    return "\n".join(
        [
            "The TODO this task works on now belongs to this workspace project:",
            _render_project_line(change.project.display_name, change.project.paths),
        ]
    )


def _render_todo_import_handoff(handoff: TodoImportHandoffInput) -> str:
    match handoff.scope:
        case "all":
            scope = "any organization, and new organizations may be drafted"
        case "organization":
            scope = f"only inside the organization {handoff.organization_name}"
        case "no_organization":
            scope = "only projects in no organization"
    return "\n".join(
        [
            f"TODO import this task drafts: {handoff.import_id}",
            f"Its scope: {scope}. Write the draft with `write_todo_draft`.",
        ]
    )


def render_project_refs(refs: tuple[ActionProjectRef, ...]) -> str:
    first_by_project: dict[str, ActionProjectRef] = {}
    for ref in refs:
        first_by_project.setdefault(ref.project_id, ref)
    lines = [
        _render_project_line(ref.display_name, ref.paths)
        for ref in first_by_project.values()
    ]
    return "Referenced workspace projects:\n" + "\n".join(lines)


def _render_project_line(display_name: str, paths: tuple[str, ...]) -> str:
    return f"- {display_name}: " + (
        ", ".join(paths) if paths else "no folders registered"
    )


def render_work_refs(refs: tuple[ActionWorkRef, ...]) -> str:
    first_by_work: dict[tuple[str, str], ActionWorkRef] = {}
    for ref in refs:
        first_by_work.setdefault((ref.kind, ref.id), ref)
    lines = [
        f"- {_WORK_REF_LABEL[ref.kind]} {ref.id}: {ref.title}"
        for ref in first_by_work.values()
    ]
    return "Referenced work:\n" + "\n".join([*lines, _WORK_REFS_TRAILER])


def _render_files(files: tuple[FileAttachmentInput, ...]) -> str:
    lines = [
        f"- {file.name} ({ACTION_FILE_TYPE_LABEL_BY_EXTENSION[file.extension]}, "
        f"{_format_byte_size(file.byte_size)}): {file.workspace_path}"
        for file in files
    ]
    return _ATTACHED_FILES_PREAMBLE + "\n" + "\n".join(lines)


def _format_byte_size(byte_size: int) -> str:
    if byte_size < _BYTES_PER_KILOBYTE:
        return f"{byte_size} B"
    kilobytes = byte_size / _BYTES_PER_KILOBYTE
    if kilobytes < _BYTES_PER_KILOBYTE:
        return f"{kilobytes:.1f} KB"
    return f"{kilobytes / _BYTES_PER_KILOBYTE:.1f} MB"


__all__ = [
    "parse_action_user_message",
    "render_project_refs",
    "render_work_refs",
    "parse_stored_action_user_message",
    "render_action_user_request_text",
    "render_action_user_visible_text",
    "serialize_action_user_message",
]
