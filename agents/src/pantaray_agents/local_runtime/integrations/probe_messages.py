"""Read a mail or chat service's change probe result as messages.

The result is the external service's response passed through by the
connection method, so it is parsed here, once, into the few fields Pantaray
uses; anything else in it is ignored.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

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


class _SlackMatches(_External):
    matches: list[_SlackMatch] = []


class _SlackSearch(_External):
    messages: _SlackMatches


def read_messages(
    format: MessageFormat, outcome: ToolSucceeded
) -> tuple[ProbedMessage, ...]:
    """The messages in the result, in its order.

    Raises:
        ValueError: the result is not of that format (pydantic's
            ValidationError is one).
    """

    match format:
        case "gmail_messages":
            return _gmail(outcome)
        case "slack_search":
            return _slack(outcome)


def _gmail(outcome: ToolSucceeded) -> tuple[ProbedMessage, ...]:
    return tuple(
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
        for message in _GmailMessages.model_validate(outcome.data).messages
    )


def _slack(outcome: ToolSucceeded) -> tuple[ProbedMessage, ...]:
    search = _SlackSearch.model_validate(outcome.data)
    return tuple(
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


def _slack_sender(match: _SlackMatch) -> str | None:
    if match.user is None:
        return match.username
    return match.user if match.username is None else f"{match.username} <{match.user}>"
