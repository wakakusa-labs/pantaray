"""Read a mail or chat service's change probe result as messages.

The result is the external service's response passed through by the
connection method, so it is parsed here, once, into the few fields Pantaray
uses; anything else in it is ignored.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict

from .contracts import MessageFormat, ToolSucceeded


@dataclass(frozen=True, slots=True)
class ProbedMessage:
    """One message as the probe read it; a field the service left out is None."""

    # The service's own identity of the message within the account.
    key: str
    at: datetime
    # Sent by the connected user, not to them.
    by_user: bool
    sender: str | None
    subject: str | None
    text: str | None
    # The chat channel; None for mail and for a direct message.
    channel: str | None


class _External(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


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
        case "slack_search":
            return _slack(outcome)


def _slack(outcome: ToolSucceeded) -> tuple[ProbedMessage, ...]:
    search = _SlackSearch.model_validate(outcome.data)
    return tuple(
        ProbedMessage(
            key=f"{match.channel.id}:{match.ts}",
            at=datetime.fromtimestamp(float(match.ts), UTC),
            # Without the user's own ID every message reads as someone else's.
            by_user=match.user is not None and match.user == outcome.account_user_id,
            # Slack names people by ID; the handle beside it, as a mail
            # sender's name stands beside its address.
            sender=_slack_sender(match),
            subject=None,
            text=match.text,
            channel=None if match.channel.is_im else match.channel.name,
        )
        for match in search.messages.matches
    )


def _slack_sender(match: _SlackMatch) -> str | None:
    if match.user is None:
        return match.username
    return match.user if match.username is None else f"{match.username} <{match.user}>"
