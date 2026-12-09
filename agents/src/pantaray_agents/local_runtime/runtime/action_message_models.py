"""Typed command and result models for Action USER message submission."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated, Final, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from pantaray_agents.schema.action_conversation import ActionStatus
from pantaray_agents.schema.agent.action_message import (
    ActionMessageFailureType,
    ActionMessageId,
    ActionUserMessageInput,
    bounded_content,
    validate_action_user_message_for_submit,
)

# Every USER row carries ``step_type = 'user_request'``, so the run it opens is
# found the same way whoever sent it. ``step_name`` is what separates the
# origins: a resume is a button press with no message to show, a TODO pickup
# is Pantaray starting work the AI wrote down, a hook request is Pantaray
# sending a task's prompt as it comes due, and a look-back request is Pantaray
# handing the work the next step its look-back found, so the conversation
# projection drops these rows while the run itself stays ordinary.
ACTION_USER_STEP_NAME = "user_request"
ACTION_RESUME_STEP_NAME = "resume_request"
ACTION_TODO_PICKUP_STEP_NAME = "todo_pickup_request"
ACTION_HOOK_STEP_NAME = "hook_request"
ACTION_LOOK_BACK_STEP_NAME = "look_back_request"
# The USER rows Pantaray writes, never the user: nothing shows or reads them as
# the user's words.
ACTION_HOST_STEP_NAMES: Final = frozenset(
    {
        ACTION_RESUME_STEP_NAME,
        ACTION_TODO_PICKUP_STEP_NAME,
        ACTION_HOOK_STEP_NAME,
        ACTION_LOOK_BACK_STEP_NAME,
    }
)
# The same names as an SQL list for ``step_name IN ...``; they are constants.
ACTION_HOST_STEP_NAMES_SQL: Final = (
    f"({','.join(f"'{name}'" for name in sorted(ACTION_HOST_STEP_NAMES))})"
)

type ActionMessageOrigin = Literal["user", "resume", "todo_pickup", "hook", "look_back"]
ACTION_STEP_NAME_BY_ORIGIN: Final[Mapping[ActionMessageOrigin, str]] = {
    "user": ACTION_USER_STEP_NAME,
    "resume": ACTION_RESUME_STEP_NAME,
    "todo_pickup": ACTION_TODO_PICKUP_STEP_NAME,
    "hook": ACTION_HOOK_STEP_NAME,
    "look_back": ACTION_LOOK_BACK_STEP_NAME,
}

# What the model reads at the top of a resumed turn. It is the whole message the
# user "sent", so it must say what happened and what not to redo. A resume also
# carries the messages the user sent while the run worked (Send now), which this
# text must not talk over: it never asks to continue ahead of them.
ACTION_RESUME_REQUEST_TEXT = (
    "The user stopped this run before it finished and has started a new turn. "
    "Any messages the user sent while it worked come before this one: they say "
    "what the user wants now, so follow them even where they differ from the work "
    "already done. Otherwise pick up from where the work stopped: do not repeat a "
    "tool call that already took effect, and do not restate what you already "
    "reported."
)

# What the model reads after the TODO text it wrote, which opens the
# conversation as its own message. The user sent nothing, so this says so.
ACTION_TODO_PICKUP_REQUEST_TEXT = (
    "Pantaray started this turn, not the user: your message above is a TODO you "
    "wrote earlier, and you are picking it up now. Do the next part of the work "
    "it describes. The user has not asked for it in their own words."
)


# The turn that continues a TODO's conversation on the day its work was put
# back to; the conversation above already holds the work.
ACTION_TODO_CONTINUE_REQUEST_TEXT = (
    "Pantaray started this turn, not the user: continue the work from where it "
    "stopped, without repeating a tool call that already took effect."
)


# What the model reads after a task's prompt, which a ``hook`` turn sends as it
# came due. The prompt comes first, so it is what the conversation is titled by.
ACTION_HOOK_REQUEST_NOTE = (
    "Pantaray started this turn, not the user: the message above is a scheduled "
    "task's message, sent now because it came due. The user has not asked for "
    "this turn in their own words."
)
# Added for a task that fires again. A conversation it opens anew does not list
# it among its hooks, so without this the turn proposes the same watch again.
ACTION_HOOK_REPEATS_NOTE = (
    "This task fires again on its own, so do not create a hook for the same "
    "watch or schedule."
)


def action_hook_request_text(prompt: str, *, repeats: bool) -> str:
    """The content of a ``hook`` turn's USER row for a task's prompt."""

    note = (
        f"{ACTION_HOOK_REQUEST_NOTE} {ACTION_HOOK_REPEATS_NOTE}"
        if repeats
        else ACTION_HOOK_REQUEST_NOTE
    )
    return f"{prompt}\n\n{note}"


# What the model reads after the next step a ``look_back`` turn hands over. Only
# the reply shows in the conversation, so the reply has to say what was done.
ACTION_LOOK_BACK_REQUEST_NOTE = (
    "Pantaray started this turn, not the user: looking back on this work, it "
    "found the next step above, which is due and which you can make without "
    "the user. The user has not asked for it in their own words, so ask them "
    "before sending, publishing or acting through their accounts. The user sees "
    "only your reply, so say there what you made and why now."
)


class NewActionTarget(BaseModel):
    """Create a new Action, optionally from an approved Suggestion."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    kind: Literal["new"] = "new"
    suggestion_id: ActionMessageId | None = None
    reply_to_suggestion_id: ActionMessageId | None = None
    # The text of the AI-written TODO a ``todo_pickup`` continues: the Action
    # opens with it as the assistant's first message.
    todo_text: Annotated[str, AfterValidator(bounded_content)] | None = None

    @model_validator(mode="after")
    def _separate_origins(self) -> Self:
        origins = (self.suggestion_id, self.reply_to_suggestion_id, self.todo_text)
        if sum(origin is not None for origin in origins) > 1:
            raise ValueError(
                "Suggestion approval, reply and TODO origins cannot be combined"
            )
        return self


class ExistingActionTarget(BaseModel):
    """Append a USER turn to one existing Action conversation."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    kind: Literal["existing"] = "existing"
    action_id: ActionMessageId
    expected_process_id: ActionMessageId | None


class ActionHookTurn(BaseModel):
    """The task, and the version its fire read, whose claimed turn this is."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    hook_id: ActionMessageId
    version: int


ActionMessageTarget = Annotated[
    NewActionTarget | ExistingActionTarget,
    Field(discriminator="kind"),
]


class SubmitActionMessageCommand(BaseModel):
    """The single typed input accepted by ``submit_action_message``."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    user_id: ActionMessageId
    target: ActionMessageTarget = Field(default_factory=NewActionTarget)
    message: ActionUserMessageInput
    # ``resume`` is the user asking for the stopped run to be continued. It is an
    # ordinary follow-up turn; only the step name and this guard differ.
    # ``todo_pickup`` is Pantaray starting an AI-written TODO: a new Action that
    # opens with ``todo_text`` and carries the fixed request as its USER row; or
    # continuing a TODO's existing Action, with the fixed continuation.
    # ``hook`` is Pantaray sending a task's prompt (``action_hook_request_text``).
    # ``look_back`` is Pantaray handing work the user started its next step; it
    # never starts a conversation, so a suggestion the user has not taken up
    # stays unstarted, and never joins a run.
    origin: ActionMessageOrigin = "user"
    # Set exactly for a ``hook`` message, which is sent only while that turn
    # is still the task's to send (checked where the turn is stored).
    hook_turn: ActionHookTurn | None = None

    _validate_message = field_validator("message")(
        validate_action_user_message_for_submit
    )

    @model_validator(mode="after")
    def _require_todo_pickup_shape(self) -> Self:
        target = self.target
        if (self.origin == "hook") != (self.hook_turn is not None):
            raise ValueError("A task's turn, and only it, names the task turn")
        # It never joins a run that is going or waiting for approval: with no
        # expected process, the submit refuses an Action that has one.
        if self.origin == "look_back" and not (
            isinstance(target, ExistingActionTarget)
            and target.expected_process_id is None
        ):
            raise ValueError(
                "A look-back hand-off continues an existing Action between runs"
            )
        if self.origin != "todo_pickup":
            # The user's reply to an AI-written TODO nothing has started opens
            # with that TODO too.
            if (
                isinstance(target, NewActionTarget)
                and target.todo_text is not None
                and self.origin != "user"
            ):
                raise ValueError("Only a TODO pickup or reply opens with TODO text")
            return self
        if isinstance(target, ExistingActionTarget):
            if self.message.content != ACTION_TODO_CONTINUE_REQUEST_TEXT:
                raise ValueError("A TODO continuation carries the fixed request text")
            return self
        if target.todo_text is None:
            raise ValueError("A TODO pickup opens a new Action with its TODO text")
        if self.message.content != ACTION_TODO_PICKUP_REQUEST_TEXT:
            raise ValueError("A TODO pickup carries the fixed request text")
        return self


@dataclass(frozen=True, slots=True)
class StartedActionMessageResult:
    disposition: Literal["started"]
    action_id: str
    message_id: str
    user_step_id: str
    action_status: ActionStatus
    process_id: str
    job_id: str
    inserted: bool


@dataclass(frozen=True, slots=True)
class DeferredActionMessageResult:
    disposition: Literal["pending", "not_executed"]
    action_id: str
    message_id: str
    user_step_id: str
    action_status: ActionStatus
    # The paused run this message resumed by answering its pending approval; it
    # takes the message at its next THINK. ``None`` when no run was resumed.
    process_id: str | None
    job_id: None
    inserted: bool


type SubmitActionMessageResult = (
    StartedActionMessageResult | DeferredActionMessageResult
)


@dataclass(frozen=True, slots=True)
class _ExistingSubmission:
    result: SubmitActionMessageResult
    action_created: bool
    suggestion_id: str | None
    reply_to_suggestion_id: str | None
    expected_process_id: str | None
    user_message_json: str


@dataclass(frozen=True, slots=True)
class _StepPosition:
    step_number: int
    local_step_number: int
    short_step_id: str
    parent_step_id: str | None


class ActionMessageSubmissionError(RuntimeError):
    """Base failure raised by the canonical Action message submit boundary."""


class ActionFeedbackSourceUnavailableError(ActionMessageSubmissionError):
    """The cited commentary is unavailable to this Action message."""


class ActionMessageConflictError(ActionMessageSubmissionError):
    """The message identity or requested Action transition conflicts with storage."""

    failure_type: ActionMessageFailureType = "ActionConflict"


class ActionNotFoundError(ActionMessageSubmissionError):
    failure_type: ActionMessageFailureType = "ActionNotFound"


class MessageIdentityConflictError(ActionMessageConflictError):
    failure_type: ActionMessageFailureType = "MessageIdentityConflict"


class ExpectedProcessConflictError(ActionMessageConflictError):
    failure_type: ActionMessageFailureType = "ExpectedProcessConflict"


class LookBackTargetClosedError(ActionMessageConflictError):
    """The work no longer takes a look-back's step: the user closed, stopped or
    set it aside (``takes_look_back_turn``)."""


class HookTurnWithdrawnError(ActionMessageConflictError):
    """The task's turn is no longer its to send: the task was switched off,
    stopped, changed or deleted since it claimed the turn."""


class MessageWithdrawnError(ActionMessageConflictError):
    """The user withdrew this message before any run took it; it never runs."""

    failure_type: ActionMessageFailureType = "MessageWithdrawn"


__all__ = [
    "ACTION_HOOK_REQUEST_NOTE",
    "ACTION_HOOK_STEP_NAME",
    "ACTION_HOST_STEP_NAMES",
    "ACTION_HOST_STEP_NAMES_SQL",
    "ACTION_LOOK_BACK_REQUEST_NOTE",
    "ACTION_LOOK_BACK_STEP_NAME",
    "ACTION_RESUME_REQUEST_TEXT",
    "ACTION_RESUME_STEP_NAME",
    "ACTION_STEP_NAME_BY_ORIGIN",
    "ACTION_TODO_CONTINUE_REQUEST_TEXT",
    "ACTION_TODO_PICKUP_REQUEST_TEXT",
    "ACTION_TODO_PICKUP_STEP_NAME",
    "ACTION_USER_STEP_NAME",
    "ActionHookTurn",
    "ActionMessageOrigin",
    "action_hook_request_text",
    "ActionFeedbackSourceUnavailableError",
    "ActionMessageConflictError",
    "ActionNotFoundError",
    "ActionMessageSubmissionError",
    "ActionMessageTarget",
    "DeferredActionMessageResult",
    "ExistingActionTarget",
    "ExpectedProcessConflictError",
    "HookTurnWithdrawnError",
    "MessageIdentityConflictError",
    "LookBackTargetClosedError",
    "MessageWithdrawnError",
    "NewActionTarget",
    "StartedActionMessageResult",
    "SubmitActionMessageCommand",
    "SubmitActionMessageResult",
]
