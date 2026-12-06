"""Read a mail, chat or calendar service's change probe result as items:
messages, or changes to events.

The result is the external service's response passed through by the
connection method, so it is parsed here, once, into the few fields Pantaray
uses; anything else in it is ignored.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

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


type CalendarChange = Literal["created", "updated", "cancelled"]


@dataclass(frozen=True, slots=True)
class ProbedCalendarChange:
    """One event of the calendar as the probe read it after a change."""

    # The event's id (a repeat's instance id) and its form: the title, start,
    # end, place and status. A change to anything else, such as an attendee's
    # reply, leaves the key as it was.
    key: str
    # When the event last changed.
    at: datetime
    title: str | None
    # "Name <address>", or whichever of them the service gave.
    organizer: str | None
    change: CalendarChange
    organized_by_user: bool
    start: str | None
    end: str | None
    location: str | None


type ProbedItem = ProbedMessage | ProbedCalendarChange


@dataclass(frozen=True, slots=True)
class MessagePage:
    """The items one result holds, in its order, and how to ask for the next
    page: the arguments that replace the probe's own, or None on the last."""

    items: tuple[ProbedItem, ...]
    next_page: dict[str, JSONValue] | None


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
    updated: AwareDatetime
    created: AwareDatetime | None = None
    status: str | None = None
    summary: str | None = None
    location: str | None = None
    start: _CalendarTime | None = None
    end: _CalendarTime | None = None
    organizer: _CalendarPerson | None = None


class _CalendarEvents(_External):
    # Required: a result without it is not this shape, never an empty one.
    items: list[_CalendarEvent]
    next_page_token: str | None = Field(default=None, alias="nextPageToken")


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


def read_messages(format: MessageFormat, outcome: ToolSucceeded) -> MessagePage:
    """The page the result is.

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
            return _calendar(outcome)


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


# A change this close to the event's creation is its creation; the service
# stamps the two apart by the time it takes to save it.
_CREATED_WITHIN: Final = timedelta(minutes=1)


def _calendar(outcome: ToolSucceeded) -> MessagePage:
    result = _CalendarEvents.model_validate(outcome.data)
    token = result.next_page_token
    return MessagePage(
        items=tuple(_calendar_change(event) for event in result.items),
        next_page={"pageToken": token} if token else None,
    )


def _calendar_change(event: _CalendarEvent) -> ProbedCalendarChange:
    start = _calendar_time(event.start)
    end = _calendar_time(event.end)
    form = json.dumps(
        [event.summary, start, end, event.location, event.status], ensure_ascii=False
    )
    change: CalendarChange = (
        "cancelled"
        if event.status == "cancelled"
        else "created"
        if event.created is not None
        and event.updated - event.created <= _CREATED_WITHIN
        else "updated"
    )
    organizer = event.organizer
    return ProbedCalendarChange(
        key=f"{event.id}:{hashlib.sha256(form.encode()).hexdigest()[:16]}",
        at=event.updated,
        title=event.summary,
        organizer=None if organizer is None else _person(organizer),
        change=change,
        organized_by_user=organizer is not None and organizer.is_user,
        start=start,
        end=end,
        location=event.location,
    )


def _calendar_time(time: _CalendarTime | None) -> str | None:
    return None if time is None else time.date_time or time.date


def _person(person: _CalendarPerson) -> str | None:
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
            return _raw_since(outcome.data, "items", [e.updated for e in events], since)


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
