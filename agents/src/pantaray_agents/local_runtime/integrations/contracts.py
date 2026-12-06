"""Types shared by every external-app connection method.

The connection method (the gateway implementation) owns the tool list, the
descriptions and the input schemas; Pantaray owns only the toolkit table and
the classification rule. Everything past ``IntegrationGateway`` is the
connection method's business.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Literal, Protocol, Self

from pydantic import Field, model_validator

from pantaray_agents.local_runtime.tooling.models import InternalStrictModel
from pantaray_agents.schema.agent.base import JSONValue

# 'gmail', 'github', ...; the connection method's toolkit table is canonical.
type ToolkitSlug = str
type ToolClass = Literal["read", "write"]
type ClassOverride = Literal["write", "blocked"]


class IntegrationTool(InternalStrictModel):
    slug: str
    toolkit: ToolkitSlug
    name: str
    description: str
    # JSON Schema owned by the external service: a genuinely unstructured boundary.
    input_schema: dict[str, JSONValue]
    tool_class: ToolClass


class IntegrationAccount(InternalStrictModel):
    """One account connected to a toolkit; a toolkit may have several."""

    # The connection method's own account ID, used as the handle everywhere.
    account: str
    toolkit: ToolkitSlug
    # Email address, workspace name, ...: shown on screen and in confirmations.
    label: str


# The result shapes Pantaray reads as items (`probe_messages`).
type MessageFormat = Literal[
    "gmail_messages", "slack_search", "google_calendar_events", "google_drive_files"
]


class ChangeProbe(InternalStrictModel):
    tool_slug: str
    # May hold placeholders such as '{window_start_epoch}'.
    arguments: dict[str, JSONValue]
    # How a mail, chat, calendar or file service's result reads as items:
    # messages, or changes to events or files.
    messages: MessageFormat | None = None
    # False when the service's query names whole days only: the run then sees
    # only the messages read since the window start, so it needs `messages`.
    query_bounds_window: bool = True
    # How far back the hooks' read of an account may reach from now, after
    # an absence or a failed read.
    read_back: timedelta = timedelta(hours=24)

    @model_validator(mode="after")
    def _unbounded_query_reads_messages(self) -> Self:
        if not self.query_bounds_window and self.messages is None:
            raise ValueError("a probe whose query takes whole days reads messages")
        return self


class ToolkitEntry(InternalStrictModel):
    """One row of the connection method's toolkit table."""

    toolkit: ToolkitSlug
    display_name: str
    # The connection method's logo image; without one the settings screen draws a letter.
    logo_url: str | None = None
    class_overrides: dict[str, ClassOverride] = Field(default_factory=dict)
    probe: ChangeProbe | None = None
    # The slugs integration_list_tools lists before any search, most used first.
    # Each tool's class is the index's; a slug the index lacks is skipped.
    core_tools: tuple[str, ...] = ()
    # What the model must know about the service that its tools do not say,
    # sent with every list of the toolkit's tools.
    note: str | None = None


type IntegrationHealth = Literal[
    "ok", "not_connected", "reauthorization_required", "unavailable"
]

type IntegrationErrorKind = Literal[
    "connection_missing",
    "reauthorization_required",
    "scope_missing",
    "invalid_arguments",
    "rate_limited",
    "usage_limit_reached",
    "upstream_failed",
    "outcome_unknown",
    "permission_denied",
    "account_required",
]


class IntegrationError(InternalStrictModel):
    kind: IntegrationErrorKind
    retry_after_seconds: int | None = None
    # The accounts the model may choose from; only for 'account_required'.
    candidates: list[IntegrationAccount] = Field(default_factory=list)

    @model_validator(mode="after")
    def _candidates_only_when_choosing(self) -> Self:
        # account_required exists because two or more accounts could run the tool.
        expected_ok = (
            len(self.candidates) >= 2
            if self.kind == "account_required"
            else not self.candidates
        )
        if not expected_ok:
            raise ValueError(
                "account_required carries two or more candidates; other kinds carry none"
            )
        return self


class ToolSucceeded(InternalStrictModel):
    outcome: Literal["succeeded"] = "succeeded"
    data: JSONValue
    # The connected account's own ID in a service that names people only by ID,
    # such as Slack's U…; without it the model cannot tell the user from others.
    account_user_id: str | None = None


class ToolFailed(InternalStrictModel):
    outcome: Literal["failed"] = "failed"
    error: IntegrationError
    # The external service's own error text, such as why it rejected the
    # arguments; it reaches the model only marked untrusted.
    untrusted_detail: str | None = None


type ToolOutcome = ToolSucceeded | ToolFailed


class ApiDenial(InternalStrictModel):
    """Why the API does not allow something, as data the settings screen localizes."""

    # The whole connection method (GatewayLimits), or one account's grant such
    # as its OAuth scopes (IntegrationGateway.api_denied_reason).
    source: Literal["connection_method", "account_grant"]
    capability: Literal["connect", "execute", "tool"]
    # An identifier from the external service shown as is, such as a missing
    # OAuth scope; never prose, which could not be localized.
    detail: str | None = None


class GatewayLimits(InternalStrictModel):
    """What the connection method allows, known before the user chooses."""

    can_connect: bool
    can_execute: bool
    # Exactly one reason per unavailable capability, so a greyed-out option
    # always has one to show.
    reasons: list[ApiDenial]

    @model_validator(mode="after")
    def _one_reason_per_denied_capability(self) -> Self:
        denied = [
            capability
            for capability, allowed in (
                ("connect", self.can_connect),
                ("execute", self.can_execute),
            )
            if not allowed
        ]
        if sorted(reason.capability for reason in self.reasons) != denied or any(
            reason.source != "connection_method" for reason in self.reasons
        ):
            raise ValueError(
                "limits carry one connection_method reason per denied capability"
            )
        return self


class IntegrationGateway(Protocol):
    def toolkits(self) -> list[ToolkitEntry]: ...

    async def list_accounts(self, toolkit: ToolkitSlug) -> list[IntegrationAccount]: ...

    def health(self, account: str) -> IntegrationHealth: ...

    def limits(self) -> GatewayLimits: ...

    async def list_tools(self, toolkit: ToolkitSlug) -> list[IntegrationTool]:
        """Return the toolkit's tools already classified; blocked tools are absent."""
        ...

    def api_denied_reason(self, *, slug: str, account: str) -> ApiDenial | None:
        """Why this account's grant does not allow the tool, or None when it does."""
        ...

    async def execute(
        self,
        *,
        slug: str,
        account: str,
        arguments: dict[str, JSONValue],
        tool_request_id: str,
    ) -> ToolOutcome: ...
