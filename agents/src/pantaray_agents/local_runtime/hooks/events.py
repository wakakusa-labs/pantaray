"""The events a hook can listen to: a closed list, each with its writer's type.

An event is written in the transaction of the write it records, through
``inbox.record_event``, so a committed write never lacks its event.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import ClassVar, Final, Literal, get_args

from pantaray_agents.hooks.definitions import EventValue
from pantaray_agents.local_runtime.runtime.job_types import (
    LOCAL_ACTION_JOB_TYPE,
    LOCAL_ACTION_SUBAGENT_JOB_TYPE,
    PROCESS_KIND_BY_JOB_TYPE,
)

JobPhase = Literal["started", "completed", "failed", "canceled"]


@dataclass(frozen=True, slots=True)
class JobLifecycleEvent:
    """A job was claimed (started) or reached its terminal status."""

    job_type: str
    phase: JobPhase

    @property
    def name(self) -> str:
        return f"{self.job_type}.{self.phase}"

    def payload(self) -> Mapping[str, EventValue]:
        return {}


@dataclass(frozen=True, slots=True)
class _DomainEvent:
    NAME: ClassVar[str]

    @property
    def name(self) -> str:
        return self.NAME

    def payload(self) -> Mapping[str, EventValue]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class InsightRecorded(_DomainEvent):
    """A short Insight was committed (a skipped window records none)."""

    NAME: ClassVar[str] = "insight.recorded"
    insight_id: str


@dataclass(frozen=True, slots=True)
class ActionTurnEnded(_DomainEvent):
    """An Action turn reached its terminal, with what it completed.

    The binding is captured here because a following turn on the same Action
    supersedes both the published revision and the turn's last step number. A
    failed or canceled turn publishes no revision.
    """

    NAME: ClassVar[str] = "action.turn_ended"
    source_id: str
    action_id: str
    action_completed_at: str
    source_action_revision_id: str | None
    turn_start_step_number: int
    turn_end_step_number: int
    action_prompt_name: str
    action_prompt_version: str
    suggestion_id: str | None


@dataclass(frozen=True, slots=True)
class ActionFeedbackRequested(_DomainEvent):
    """A user's follow-up was adopted by its Action."""

    NAME: ClassVar[str] = "action.feedback_requested"
    action_id: str
    feedback_step_id: str


@dataclass(frozen=True, slots=True)
class ActionFeedbackVerified(_DomainEvent):
    """A background revision's independent assessment was committed."""

    NAME: ClassVar[str] = "action.feedback_verified"
    action_id: str
    process_id: str


@dataclass(frozen=True, slots=True)
class ChatMessageRecorded(_DomainEvent):
    """The user or Pantaray said something in the chat."""

    NAME: ClassVar[str] = "chat.message_recorded"
    sequence: int


@dataclass(frozen=True, slots=True)
class SuggestionDismissed(_DomainEvent):
    """The user dismissed a suggestion; it may be undone or answered later."""

    NAME: ClassVar[str] = "suggestion.dismissed"
    suggestion_id: str


@dataclass(frozen=True, slots=True)
class SuggestionRated(_DomainEvent):
    """The user rated a suggestion good or bad, or gave a reason for a bad one;
    they may take the rating back later."""

    NAME: ClassVar[str] = "suggestion.rated"
    suggestion_id: str


@dataclass(frozen=True, slots=True)
class SuggestionRequested(_DomainEvent):
    """A Memory update finished with a short Insight that asks to reconsider.

    Written where the update completes, not at the job's terminal: a Memory
    update without an Insight, or one finished while recording is off, asks
    for nothing.
    """

    NAME: ClassVar[str] = "suggestion.requested"
    insight_id: str


@dataclass(frozen=True, slots=True)
class TodoSaved(_DomainEvent):
    """A TODO was stored or changed, by the user, an Action or the pickup."""

    NAME: ClassVar[str] = "todo.saved"


@dataclass(frozen=True, slots=True)
class ActivityStarted(_DomainEvent):
    """A window Zanei recorded started to match an on activity hook.

    Written by the activity watcher into the one hook's inbox; a field Zanei
    did not record, or left out as too long, is None.
    """

    NAME: ClassVar[str] = "activity"
    app_name: str | None
    bundle_id: str | None
    window_title: str | None


@dataclass(frozen=True, slots=True)
class MicrophoneStarted(_DomainEvent):
    """An app Zanei recorded using the audio input kept using it for the
    watcher's hold, in a use an on microphone hook had not fired in yet.

    Written by the activity watcher into the one hook's inbox. The fields are
    those of the record that began the held stretch: the app, and its window
    when it started using the input; one Zanei did not record is None.
    """

    NAME: ClassVar[str] = "microphone"
    app_name: str | None
    bundle_id: str | None
    window_title: str | None


@dataclass(frozen=True, slots=True)
class MessageArrived(_DomainEvent):
    """Someone else's message that a connected mail or chat service's change
    probe read matched an on message hook it had not fired yet.

    Written by the message watch into the one hook's inbox. The fields are as
    the service gave them; one it does not have, such as a chat message's
    subject or a mail's channel, is None.
    """

    NAME: ClassVar[str] = "message"
    # The service's name as Pantaray shows it: Gmail, Slack.
    service: str
    sender: str | None
    subject: str | None
    text: str | None
    channel: str | None
    # Pantaray's own word on how it read the message, such as that the period
    # it came in was not read whole; not a field a match can name.
    note: str | None = None


@dataclass(frozen=True, slots=True)
class CalendarChanged(_DomainEvent):
    """An event of the connected calendar was added, changed or cancelled,
    by anyone, the user included, and matched an on calendar hook.

    Written by the message watch into the one hook's inbox. A change only to
    what the event's form leaves out, such as an attendee's reply, fires
    nothing. A field neither the change nor the event's last seen form gave
    is None, and matches nothing.
    """

    NAME: ClassVar[str] = "calendar"
    title: str | None
    organizer: str | None
    # created, updated or cancelled.
    change: str
    # me when the user organizes the event, else someone_else.
    organized_by: str | None
    # What the event is about, quoted to the turn; not fields a match can name.
    start: str | None
    end: str | None
    location: str | None
    note: str | None = None


@dataclass(frozen=True, slots=True)
class FileChanged(_DomainEvent):
    """A file of the connected drive was added or changed, by anyone, the
    user included, and matched an on drive hook not fired by the same file
    within its again_after.

    Written by the message watch into the one hook's inbox.
    """

    NAME: ClassVar[str] = "drive"
    file_name: str | None
    # Who changed it last, "Name <address>".
    editor: str | None
    # created or updated.
    change: str
    # me when the user changed it last, else someone_else.
    edited_by: str
    # Which file, quoted to the turn; not fields a match can name.
    file_id: str
    link: str | None
    note: str | None = None


HookEvent = (
    JobLifecycleEvent
    | InsightRecorded
    | ActionTurnEnded
    | ActionFeedbackRequested
    | ActionFeedbackVerified
    | ChatMessageRecorded
    | SuggestionDismissed
    | SuggestionRated
    | SuggestionRequested
    | TodoSaved
    | ActivityStarted
    | MicrophoneStarted
    | MessageArrived
    | CalendarChanged
    | FileChanged
)

# An Action run's terminal is written by the Action terminal repository, not
# by `finalize_local_job`, so its lifecycle events would miss every finished
# turn; no hook may listen to them.
_ACTION_JOB_TYPES: Final = frozenset(
    {LOCAL_ACTION_JOB_TYPE, LOCAL_ACTION_SUBAGENT_JOB_TYPE}
)

EVENT_NAMES: Final = frozenset(
    JobLifecycleEvent(job_type=job_type, phase=phase).name
    for job_type in PROCESS_KIND_BY_JOB_TYPE.keys() - _ACTION_JOB_TYPES
    for phase in get_args(JobPhase)
) | {
    event.NAME
    for event in (
        InsightRecorded,
        ActionTurnEnded,
        ActionFeedbackRequested,
        ActionFeedbackVerified,
        ChatMessageRecorded,
        SuggestionDismissed,
        SuggestionRated,
        SuggestionRequested,
        TodoSaved,
    )
}

# The events a hook the user agreed to may listen to, each with the fields its
# match may name; the built-ins listen to EVENT_NAMES only.
USER_HOOK_EVENT_FIELDS: Final[Mapping[str, frozenset[str]]] = {
    ActivityStarted.NAME: frozenset({"app_name", "bundle_id", "window_title"}),
    MicrophoneStarted.NAME: frozenset({"app_name", "bundle_id", "window_title"}),
    MessageArrived.NAME: frozenset({"service", "sender", "subject", "text", "channel"}),
    CalendarChanged.NAME: frozenset({"title", "organizer", "change", "organized_by"}),
    FileChanged.NAME: frozenset({"file_name", "editor", "change", "edited_by"}),
}
# The fields an event quotes to the turn beside those a match may name.
USER_HOOK_EVENT_CONTEXT_FIELDS: Final[Mapping[str, frozenset[str]]] = {
    CalendarChanged.NAME: frozenset({"start", "end", "location"}),
    FileChanged.NAME: frozenset({"file_id", "link"}),
}
# The fields whose values are a fixed set of names, matched by equals only:
# containing part of one would read as naming it. A set of values is the only
# ones the field takes; None, names the service gives.
USER_HOOK_EVENT_CHOICE_FIELDS: Final[
    Mapping[str, Mapping[str, frozenset[str] | None]]
] = {
    MessageArrived.NAME: {"service": None},
    CalendarChanged.NAME: {
        "change": frozenset({"created", "updated", "cancelled"}),
        "organized_by": frozenset({"me", "someone_else"}),
    },
    FileChanged.NAME: {
        "change": frozenset({"created", "updated"}),
        "edited_by": frozenset({"me", "someone_else"}),
    },
}
# The events a user hook may listen to with no match, hearing every one; the
# others need at least one field match.
USER_HOOK_EVENTS_MATCHING_ALL: Final = frozenset(
    {MicrophoneStarted.NAME, FileChanged.NAME}
)
# The events of a thing that changes again and again, such as a file saved as
# it is edited: the same thing fires a hook again only once the hook's
# again_after has passed since it last did.
USER_HOOK_EVENTS_HELD_BACK: Final = frozenset({FileChanged.NAME})
# The events a fire hands every one of: each carries its own content. Of the
# others only the newest matters, since each says what the screen shows now.
USER_HOOK_EVENTS_HANDED_WHOLE: Final = frozenset(
    {MessageArrived.NAME, CalendarChanged.NAME, FileChanged.NAME}
)
