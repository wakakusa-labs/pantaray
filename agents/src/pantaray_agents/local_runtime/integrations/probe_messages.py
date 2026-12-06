"""Read a mail, chat, calendar or file service's change probe result as items:
messages, or changes to events or files.

The result is the external service's response passed through by the
connection method, so it is parsed here, once, into the few fields Pantaray
uses; anything else in it is ignored.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from pantaray_agents.schema.agent.base import JSONValue
from pantaray_agents.utils.timestamps import iso_z

from .contracts import MessageFormat, ToolSucceeded


@dataclass(frozen=True, slots=True)
class ProbedMessage:
    """One message as the probe read it; a field the service left out is None."""

    # The service's own identity of the message within the account.
    key: str
    at: datetime
    # Sent by the connected user, not to them; None while the service cannot
    # tell, as Slack before the user's own ID is known.
    by_user: bool | None
    sender: str | None
    subject: str | None
    text: str | None
    # The chat channel; for a direct message, the other person as the service
    # names them (Slack: their user ID). None for mail.
    channel: str | None
    # A one-to-one conversation rather than a channel.
    direct: bool


@dataclass(frozen=True, slots=True)
class ProbedCalendarChange:
    """One event of the calendar as the probe read it after a change. A
    cancelled event may carry nothing but its id: the rest is then None."""

    # The change: the event's id and when it changed, so a change back to an
    # earlier form is a change of its own.
    key: str
    # The event's id; a repeat's instance has its own.
    event_id: str
    # When it changed; for a cancelled event the service did not stamp, when
    # it was read.
    at: datetime
    # Whether ``at`` is the service's own stamp.
    stamped: bool
    created: datetime | None
    cancelled: bool
    # What a change must touch to count: the title, start, end, place and
    # status, as one text. A change to anything else, such as an attendee's
    # reply, leaves it as it was.
    form: str
    title: str | None
    # "Name <address>", or whichever of them the service gave.
    organizer: str | None
    organized_by_user: bool | None
    start: str | None
    end: str | None
    # When the event ends, where the service said; an all-day event's end
    # date is taken at its start in UTC.
    ends_at: datetime | None
    location: str | None


@dataclass(frozen=True, slots=True)
class ProbedFileChange:
    """One file of the drive as the probe read it: as it is now, after its
    latest change. Earlier changes since the last read are not seen."""

    file_id: str
    # When the file last changed or, for an upload that kept its own earlier
    # modified time, arrived.
    at: datetime
    created_at: datetime
    name: str | None
    # Who changed it last: "Name <address>", or whichever of them the service
    # gave; None when it names no one.
    editor: str | None
    edited_by_user: bool
    link: str | None

    @property
    def key(self) -> str:
        # The file in each form it took: one change after another of it.
        return f"{self.file_id}:{iso_z(self.at)}"


type ProbedItem = ProbedMessage | ProbedCalendarChange | ProbedFileChange


@dataclass(frozen=True, slots=True)
class MessagePage:
    """The items one result holds, in its order, and how to ask for the next
    page: the arguments that replace the probe's own, or None on the last."""

    items: tuple[ProbedItem, ...]
    next_page: dict[str, JSONValue] | None
    # False when the service says the result may lack some of what the query
    # asked for: the period is then not read whole.
    complete: bool = True


class _External(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class _GmailPreview(_External):
    body: str | None = None


class _GmailMessage(_External):
    message_id: str = Field(alias="messageId")
    at: AwareDatetime = Field(alias="messageTimestamp")
    label_ids: list[str] = Field(default=[], alias="labelIds")
    # "Name <address>", as the mail's From header gives it.
    sender: str | None = None
    subject: str | None = None
    # Empty without the payload; the preview holds the start of the body.
    message_text: str | None = Field(default=None, alias="messageText")
    preview: _GmailPreview | None = None


class _GmailMessages(_External):
    messages: list[_GmailMessage] = []
    # Empty on the last page.
    next_page_token: str | None = Field(default=None, alias="nextPageToken")


class _CalendarPerson(_External):
    email: str | None = None
    display_name: str | None = Field(default=None, alias="displayName")
    is_user: bool = Field(default=False, alias="self")


class _CalendarTime(_External):
    date_time: str | None = Field(default=None, alias="dateTime")
    # An all-day event's date.
    date: str | None = None


class _CalendarEvent(_External):
    id: str
    # Google guarantees a cancelled event only its id and status.
    updated: AwareDatetime | None = None
    created: AwareDatetime | None = None
    status: str | None = None
    summary: str | None = None
    location: str | None = None
    start: _CalendarTime | None = None
    end: _CalendarTime | None = None
    organizer: _CalendarPerson | None = None

    @model_validator(mode="after")
    def _stamped_unless_cancelled(self) -> Self:
        if self.updated is None and self.status != "cancelled":
            raise ValueError("an event that is not cancelled says when it changed")
        return self


class _CalendarEvents(_External):
    # Required: a result without it is not this shape, never an empty one.
    items: list[_CalendarEvent]
    next_page_token: str | None = Field(default=None, alias="nextPageToken")


class _DriveUser(_External):
    email: str | None = Field(default=None, alias="emailAddress")
    display_name: str | None = Field(default=None, alias="displayName")
    is_user: bool = Field(default=False, alias="me")


class _DriveFile(_External):
    id: str
    name: str | None = None
    created_time: AwareDatetime = Field(alias="createdTime")
    modified_time: AwareDatetime = Field(alias="modifiedTime")
    web_view_link: str | None = Field(default=None, alias="webViewLink")
    last_modifying_user: _DriveUser | None = Field(
        default=None, alias="lastModifyingUser"
    )


class _DriveFiles(_External):
    # Required: a result without it is not this shape, never an empty one.
    files: list[_DriveFile]
    next_page_token: str | None = Field(default=None, alias="nextPageToken")
    incomplete_search: bool = Field(default=False, alias="incompleteSearch")


class _SlackChannel(_External):
    id: str
    name: str | None = None
    is_im: bool = False


class _SlackMatch(_External):
    # Seconds since the epoch, as text: "1733450000.123456".
    ts: str
    channel: _SlackChannel
    # The author's ID (U…) and handle; a bot's message may have neither.
    user: str | None = None
    username: str | None = None
    text: str | None = None


class _SlackPaging(_External):
    page: int
    pages: int


class _SlackMatches(_External):
    matches: list[_SlackMatch] = []
    paging: _SlackPaging | None = None


class _SlackSearch(_External):
    messages: _SlackMatches


def read_messages(
    format: MessageFormat, outcome: ToolSucceeded, *, now: datetime
) -> MessagePage:
    """The page the result is, read at ``now``.

    Raises:
        ValueError: the result is not of that format (pydantic's
            ValidationError is one).
    """

    match format:
        case "gmail_messages":
            return _gmail(outcome)
        case "slack_search":
            return _slack(outcome)
        case "google_calendar_events":
            return _calendar(outcome, now=now)
        case "google_drive_files":
            return _drive(outcome)


def _gmail(outcome: ToolSucceeded) -> MessagePage:
    result = _GmailMessages.model_validate(outcome.data)
    messages = tuple(
        ProbedMessage(
            key=message.message_id,
            at=message.at,
            by_user="SENT" in message.label_ids,
            sender=message.sender,
            subject=message.subject,
            text=message.message_text
            or (None if message.preview is None else message.preview.body),
            channel=None,
            direct=False,
        )
        for message in result.messages
    )
    token = result.next_page_token
    return MessagePage(
        items=messages, next_page={"page_token": token} if token else None
    )


def _slack(outcome: ToolSucceeded) -> MessagePage:
    search = _SlackSearch.model_validate(outcome.data)
    messages = tuple(
        ProbedMessage(
            key=f"{match.channel.id}:{match.ts}",
            at=datetime.fromtimestamp(float(match.ts), UTC),
            by_user=None
            if outcome.account_user_id is None
            else match.user == outcome.account_user_id,
            # Slack names people by ID; the handle beside it, as a mail
            # sender's name stands beside its address.
            sender=_slack_sender(match),
            subject=None,
            text=match.text,
            channel=match.channel.name,
            direct=match.channel.is_im,
        )
        for match in search.messages.matches
    )
    paging = search.messages.paging
    return MessagePage(
        items=messages,
        next_page=None
        if paging is None or paging.page >= paging.pages
        else {"page": paging.page + 1},
    )


def _calendar(outcome: ToolSucceeded, *, now: datetime) -> MessagePage:
    result = _CalendarEvents.model_validate(outcome.data)
    token = result.next_page_token
    return MessagePage(
        items=tuple(_calendar_change(event, now=now) for event in result.items),
        next_page={"pageToken": token} if token else None,
    )


def _calendar_change(event: _CalendarEvent, *, now: datetime) -> ProbedCalendarChange:
    start = _calendar_time(event.start)
    end = _calendar_time(event.end)
    form = json.dumps(
        [event.summary, start, end, event.location, event.status], ensure_ascii=False
    )
    organizer = event.organizer
    stamp = "unstamped" if event.updated is None else iso_z(event.updated)
    return ProbedCalendarChange(
        key=f"{event.id}:{stamp}",
        event_id=event.id,
        at=now if event.updated is None else event.updated,
        stamped=event.updated is not None,
        created=event.created,
        cancelled=event.status == "cancelled",
        form=hashlib.sha256(form.encode()).hexdigest()[:16],
        title=event.summary,
        organizer=None if organizer is None else _person(organizer),
        organized_by_user=None if organizer is None else organizer.is_user,
        start=start,
        end=end,
        ends_at=_instant(end),
        location=event.location,
    )


def _calendar_time(time: _CalendarTime | None) -> str | None:
    return None if time is None else time.date_time or time.date


def _instant(text: str | None) -> datetime | None:
    """A dateTime or date as the calendar gives it, as an instant; None for
    one it did not give or that does not read as either."""

    if text is None:
        return None
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _drive(outcome: ToolSucceeded) -> MessagePage:
    result = _DriveFiles.model_validate(outcome.data)
    token = result.next_page_token
    return MessagePage(
        items=tuple(_file_change(file) for file in result.files),
        next_page={"pageToken": token} if token else None,
        complete=not result.incomplete_search,
    )


def _file_change(file: _DriveFile) -> ProbedFileChange:
    user = file.last_modifying_user
    return ProbedFileChange(
        file_id=file.id,
        at=_file_changed_at(file),
        created_at=file.created_time,
        name=file.name,
        editor=None if user is None else _person(user),
        edited_by_user=user is not None and user.is_user,
        link=file.web_view_link,
    )


def _file_changed_at(file: _DriveFile) -> datetime:
    return max(file.modified_time, file.created_time)


def _person(person: _CalendarPerson | _DriveUser) -> str | None:
    if person.display_name is None:
        return person.email
    if person.email is None:
        return person.display_name
    return f"{person.display_name} <{person.email}>"


def _slack_sender(match: _SlackMatch) -> str | None:
    if match.user is None:
        return match.username
    return match.user if match.username is None else f"{match.username} <{match.user}>"


def result_since(
    format: MessageFormat, outcome: ToolSucceeded, since: datetime
) -> JSONValue:
    """The result as a run sees it: only what arrived since ``since``. A mail
    result keeps the service's own shape less its earlier messages; a chat
    search, whose whole days are no period of the run's, becomes its messages.

    Raises:
        ValueError: the result is not of that format.
    """

    match format:
        case "gmail_messages":
            parsed = _GmailMessages.model_validate(outcome.data).messages
            return _raw_since(outcome.data, "messages", [m.at for m in parsed], since)
        case "slack_search":
            return [
                _message_data(message)
                for message in _slack(outcome).items
                if isinstance(message, ProbedMessage) and message.at >= since
            ]
        case "google_calendar_events":
            events = _CalendarEvents.model_validate(outcome.data).items
            # A cancelled event the service did not stamp changed in the
            # period the query asked for.
            times = [since if e.updated is None else e.updated for e in events]
            return _raw_since(outcome.data, "items", times, since)
        case "google_drive_files":
            files = _DriveFiles.model_validate(outcome.data).files
            return _raw_since(
                outcome.data, "files", [_file_changed_at(f) for f in files], since
            )


def _raw_since(
    data: JSONValue, key: str, times: list[datetime], since: datetime
) -> JSONValue:
    """The result as the service gave it, less the items of its ``key`` list
    from before ``since``; ``times`` are theirs, in order."""

    raw = data.get(key) if isinstance(data, dict) else None
    if not isinstance(data, dict) or not isinstance(raw, list):
        return data
    return {
        **data,
        key: [item for item, at in zip(raw, times, strict=True) if at >= since],
    }


def _message_data(message: ProbedMessage) -> JSONValue:
    fields: dict[str, JSONValue] = {
        "at": iso_z(message.at),
        "sender": message.sender,
        # Who a direct message is with, so the user's own one says to whom.
        "direct_message_with" if message.direct else "channel": message.channel,
        "subject": message.subject,
        "text": message.text,
    }
    if message.by_user is True:
        fields["sent_by_user"] = True
    return {key: value for key, value in fields.items() if value is not None}
