"""The TODO list's HTTP and WS shapes; Electron's `todoContracts.ts` mirrors them.

Requests are validated here once. Responses are views of the store's TODOs: a
row's state is `display_state`, and its conversation is named by id only.
"""

from __future__ import annotations

import datetime as dt
from typing import Annotated, Literal, Self, assert_never
from zoneinfo import ZoneInfo

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    field_validator,
    model_validator,
)

from pantaray_agents.local_runtime.todos.core import (
    DELETED_TODO_RETENTION,
    shown_auto_completion,
)
from pantaray_agents.local_runtime.todos.db import (
    AllScope,
    AnyProject,
    NoOrganizationScope,
    NoProject,
    OneProject,
    OrganizationScope,
    TodoProjectFilter,
    TodoScope,
)
from pantaray_agents.local_runtime.todos.display import (
    TodoDisplayState,
    display_state,
)
from pantaray_agents.local_runtime.todos.model import (
    ActionConversation,
    EndedRun,
    HookOrigin,
    LocalDate,
    NoConversation,
    RecurrenceOrigin,
    SuggestionConversation,
    SuggestionOrigin,
    Todo,
    TodoAuthor,
    TodoConversation,
    TodoDue,
    TodoOrigin,
    WrittenOrigin,
)
from pantaray_agents.local_runtime.todos.reads import TodoEntry, TodoListSort
from pantaray_agents.schema.agent.action_message import (
    ACTION_MESSAGE_CONTENT_MAX_CODEPOINTS,
    FileAttachmentInput,
    bounded_files,
    bounded_images,
)
from pantaray_agents.schema.agent.image import ImageInput
from pantaray_agents.utils.timestamps import parse_iso8601_utc

type _Id = Annotated[str, Field(min_length=1, max_length=128)]


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class _View(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TodoDueBody(_Request):
    date: dt.date
    repeat: Literal["none", "weekly"]

    def due(self) -> TodoDue:
        return TodoDue(date=self.date.isoformat(), repeat=self.repeat)


class TodoScopeQuery(_Request):
    """`organization_id` is given exactly when `scope` is ``organization``."""

    scope: Literal["all", "organization", "no_organization"]
    organization_id: _Id | None = None

    @model_validator(mode="after")
    def _organization_id_matches_scope(self) -> Self:
        if (self.scope == "organization") != (self.organization_id is not None):
            raise ValueError(
                "organization_id is required exactly for scope=organization"
            )
        return self

    def todo_scope(self) -> TodoScope:
        if self.organization_id is not None:
            return OrganizationScope(organization_id=self.organization_id)
        return NoOrganizationScope() if self.scope == "no_organization" else AllScope()


class TodoProjectQuery(TodoScopeQuery):
    """`project_id` is given exactly when `project` is ``project``."""

    project: Literal["any", "project", "no_project"]
    project_id: _Id | None = None

    @model_validator(mode="after")
    def _project_id_matches_filter(self) -> Self:
        if (self.project == "project") != (self.project_id is not None):
            raise ValueError("project_id is required exactly for project=project")
        return self

    def project_filter(self) -> TodoProjectFilter:
        if self.project_id is not None:
            return OneProject(project_id=self.project_id)
        return NoProject() if self.project == "no_project" else AnyProject()


class TodoListQuery(TodoProjectQuery):
    sort: TodoListSort = "added"


class TodoPlaceRequest(_Request):
    """`organization_id` puts a TODO with no project in that organization; one
    with a project is in the project's, so not both. Neither leaves it in no
    organization."""

    project_id: _Id | None
    organization_id: _Id | None

    @model_validator(mode="after")
    def _one_place(self) -> Self:
        if self.project_id is not None and self.organization_id is not None:
            raise ValueError("project_id and organization_id are not given together")
        return self


class TodoCreateRequest(TodoPlaceRequest):
    """`client_todo_id` is the idempotency key; an omitted `starts_on` starts
    it today and `null` leaves it with no start. The text is one line, as the
    core decides. Its place is as for `TodoPlaceRequest`."""

    client_todo_id: _Id
    # The pickup hands the text to an Action as its first message.
    text: Annotated[str, Field(max_length=ACTION_MESSAGE_CONTENT_MAX_CODEPOINTS)]
    starts_on: dt.date | None = None
    due: TodoDueBody | None
    # Staged files and stored images, as the Action composer sends them; the
    # pickup hands them to the Action with the text.
    files: tuple[FileAttachmentInput, ...] = ()
    images: tuple[ImageInput, ...] = ()

    _bound_files = field_validator("files", mode="before")(bounded_files)
    _bound_images = field_validator("images", mode="before")(bounded_images)


class TodoCheckRequest(_Request):
    checked: StrictBool


class TodoDueRequest(_Request):
    due: TodoDueBody | None


class TodoStartRequest(_Request):
    starts_on: dt.date | None  # null: no start, so the AI does not pick it up


class TodoReplyRequest(_Request):
    """The user's reply to what Pantaray added to a TODO nothing has started."""

    content: Annotated[
        str, Field(min_length=1, max_length=ACTION_MESSAGE_CONTENT_MAX_CODEPOINTS)
    ]


class TodoDeletionAnswerRequest(_Request):
    answer: Literal["approve", "keep"]


class NoConversationRef(_View):
    kind: Literal["none"] = "none"


class SuggestionConversationRef(_View):
    suggestion_id: str
    kind: Literal["suggestion"] = "suggestion"


class ActionConversationRef(_View):
    action_id: str
    # The event that ended its latest run when it answered or failed: a new one
    # is an outcome the user may not have seen yet. Null while a run goes on or
    # waits, and for a canceled run, which the user's own stop or move of the
    # start date ended.
    latest_completion_event_id: str | None
    kind: Literal["action"] = "action"


type TodoConversationRef = Annotated[
    NoConversationRef | SuggestionConversationRef | ActionConversationRef,
    Field(discriminator="kind"),
]


class WrittenOriginRef(_View):
    kind: Literal["written"] = "written"


class SuggestionOriginRef(_View):
    kind: Literal["suggestion"] = "suggestion"


class RecurrenceOriginRef(_View):
    kind: Literal["recurrence"] = "recurrence"


class HookOriginRef(_View):
    # The conversation that asked for the hook whose fire wrote this TODO; it
    # may have been deleted since.
    origin_action_id: str
    kind: Literal["hook"] = "hook"


type TodoOriginRef = Annotated[
    WrittenOriginRef | SuggestionOriginRef | RecurrenceOriginRef | HookOriginRef,
    Field(discriminator="kind"),
]


class PendingDeletionRequestView(_View):
    request_id: str
    reason: str


class ActionTodoDeletionRequestView(PendingDeletionRequestView):
    """The pending request of the TODO an Action serves, with that TODO."""

    todo_id: str


class AutoCompletionView(_View):
    """Pantaray's comment on a TODO it checked off: why, and the excerpts of
    what it observed that show it."""

    completion_id: str
    reason: str
    quotes: tuple[str, ...]
    completed_at: str


class AppendedSuggestionView(_View):
    """A Suggestion added to the TODO's conversation as Pantaray's message."""

    suggestion_id: str
    text: str
    # The files it made, relative to its artifact folder, read by its id like
    # any Suggestion's.
    artifacts: tuple[str, ...]
    appended_at: str
    # The USER message of the TODO's conversation it came before, which
    # carried it to the Action; null until one has.
    handed_message_id: str | None


class TodoView(_View):
    todo_id: str
    project_id: str | None
    # Its own organization while it has no project; null with a project.
    organization_id: str | None
    text: str
    author: TodoAuthor
    origin: TodoOriginRef
    starts_on: LocalDate | None  # the AI picks it up from this date; null never
    due: TodoDue | None
    state: Annotated[TodoDisplayState, Field(discriminator="kind")]
    deletion_request: PendingDeletionRequestView | None  # only while pending
    conversation: TodoConversationRef
    # While Pantaray's check of it on what it observed stands.
    auto_completion: AutoCompletionView | None
    # The Suggestions that continue its work, oldest first; the latest is new
    # to the user until they have seen it.
    appended: tuple[AppendedSuggestionView, ...]


class TodoCheckResult(_View):
    todo: TodoView
    # The next instance of a checked weekly TODO.
    next_todo: TodoView | None


class TodoListPage(_View):
    today: LocalDate  # the backend owns the clock
    # In the order asked for, checked ones in their places.
    items: tuple[TodoView, ...]


class DeletedTodoView(_View):
    todo_id: str
    project_id: str | None
    text: str
    deleted_by: Literal["user", "ai_approved_by_user"]
    deleted_at: str
    purge_on: LocalDate  # the local date from which it can no longer be restored


class TodoChangedMessage(_View):
    """WS ``todo_changed``: the owner's TODOs changed; the screen reads them again."""

    revision: int


def todo_view(entry: TodoEntry, *, today: LocalDate) -> TodoView:
    todo, conversation = entry.todo, entry.conversation
    request = todo.deletion_request
    completion = shown_auto_completion(todo, entry.auto_completions)
    return TodoView(
        todo_id=todo.todo_id,
        project_id=todo.project_id,
        organization_id=todo.organization_id,
        text=todo.text,
        author=todo.author,
        origin=_origin_ref(todo.origin),
        starts_on=todo.starts_on,
        due=todo.due,
        state=display_state(todo, conversation, today),
        deletion_request=(
            PendingDeletionRequestView(
                request_id=request.request_id, reason=request.reason
            )
            if request is not None and request.state == "pending"
            else None
        ),
        conversation=_conversation_ref(conversation),
        auto_completion=(
            None
            if completion is None
            else AutoCompletionView(
                completion_id=completion.completion_id,
                reason=completion.reason,
                quotes=completion.quotes,
                completed_at=completion.created_at,
            )
        ),
        appended=tuple(
            AppendedSuggestionView(
                suggestion_id=added.suggestion_id,
                text=added.answer,
                artifacts=added.artifacts,
                appended_at=added.appended_at,
                handed_message_id=added.handed_message_id,
            )
            for added in entry.appended
        ),
    )


def deleted_todo_view(todo: Todo, zone: ZoneInfo) -> DeletedTodoView:
    deletion = todo.deletion
    assert deletion is not None
    purge_at = parse_iso8601_utc(deletion.at) + DELETED_TODO_RETENTION
    return DeletedTodoView(
        todo_id=todo.todo_id,
        project_id=todo.project_id,
        text=todo.text,
        deleted_by=deletion.by,
        deleted_at=deletion.at,
        purge_on=purge_at.astimezone(zone).date().isoformat(),
    )


def _origin_ref(origin: TodoOrigin) -> TodoOriginRef:
    match origin:
        case WrittenOrigin():
            return WrittenOriginRef()
        case SuggestionOrigin():
            return SuggestionOriginRef()
        case RecurrenceOrigin():
            return RecurrenceOriginRef()
        case HookOrigin(origin_action_id=origin_action_id):
            return HookOriginRef(origin_action_id=origin_action_id)
        case _:
            assert_never(origin)


def _conversation_ref(conversation: TodoConversation) -> TodoConversationRef:
    match conversation:
        case NoConversation():
            return NoConversationRef()
        case SuggestionConversation(suggestion_id=suggestion_id):
            return SuggestionConversationRef(suggestion_id=suggestion_id)
        case ActionConversation(
            action_id=action_id, latest_run=EndedRun(outcome="success" | "error") as run
        ):
            return ActionConversationRef(
                action_id=action_id,
                latest_completion_event_id=run.completion_event_id,
            )
        case ActionConversation(action_id=action_id):
            return ActionConversationRef(
                action_id=action_id, latest_completion_event_id=None
            )
        case _:
            assert_never(conversation)
