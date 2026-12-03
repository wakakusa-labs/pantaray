"""Overlay bootstrap API schemas."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

OverlayActionPhase = Literal[
    "idle",
    "requesting",
    "accepted_pending_start",
    "processing",
    "terminal",
]
OverlayReactionState = Literal["accepted", "rejected"] | None
SuggestionInteractionContract = Literal["action_offer", "message_only"] | None
LiveResumeKind = Literal["none", "suggestion", "action"]


type SuggestionTodoState = Literal["waiting", "partial", "done", "handed_over"]
type SuggestionTodoAppended = Literal["notified", "quiet"]


class SuggestionTodoView(BaseModel):
    """A shown Suggestion's TODO; ``state`` is null once an Action carries it,
    and for a TODO the Suggestion was added to.

    ``handed_over`` is a TODO Pantaray has nothing left on, shown with no state.
    ``todo_id`` is the TODO's id in the TODO list, which the popup deletes it
    by; a TODO the Suggestion was added to is not the Suggestion's to delete.
    ``project_id`` and ``organization_id`` are where the TODO sits, as the TODO
    list has them; the popup names the place from the workspace settings.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    todo_id: str
    text: str
    state: SuggestionTodoState | None
    project_id: str | None
    organization_id: str | None
    # Set when the Suggestion was added to this open TODO, whose work it
    # continues, instead of becoming a TODO: `notified` when the popup shows
    # it, `quiet` when only the TODO row's unread mark tells the user.
    appended: SuggestionTodoAppended | None


class OverlaySnapshotModel(BaseModel):
    """Hydration-ready overlay snapshot."""

    suggestionId: str = Field(description="Suggestion ID")
    commandId: str | None = Field(default=None, description="Latest action command ID")
    interactionContract: SuggestionInteractionContract = Field(
        default=None, description="Suggestion interaction contract"
    )
    suggestionText: str = Field(default="", description="Rendered suggestion text")
    reactionState: OverlayReactionState = Field(
        default=None, description="Committed user reaction"
    )
    reactionTimestamp: str | None = Field(
        default=None, description="Committed reaction timestamp"
    )
    dismissReason: str | None = Field(
        default=None, description="The user's reason recorded with the dismissal"
    )
    artifacts: list[str] = Field(
        description="Files the Suggestion made, relative to its artifact folder"
    )
    todo: SuggestionTodoView | None = Field(
        description="The TODO the Suggestion became; null when it has none"
    )
    actionPhase: OverlayActionPhase = Field(description="Overlay action phase")
    actionStatus: str | None = Field(default=None, description="Durable action status")
    actionFailureCode: str | None = Field(
        default=None, description="Canonical action failure code"
    )
    actionFailureStage: str | None = Field(
        default=None, description="Canonical action failure stage"
    )
    actionFailureMessagePublic: str | None = Field(
        default=None, description="Canonical action failure message"
    )
    processId: str | None = Field(default=None, description="Current process ID")
    actionId: str | None = Field(default=None, description="Current action ID")
    updatedAt: str | None = Field(default=None, description="Latest update timestamp")
    lastSequence: int = Field(description="Last applied public event sequence")
    isLive: bool = Field(description="Whether the snapshot should live-resume")


class OverlayLiveResumeModel(BaseModel):
    """Live resume hint returned with the bootstrap snapshot."""

    kind: LiveResumeKind = Field(description="Open process kind")
    process_id: str | None = Field(default=None, description="Open process ID")
    action_id: str | None = Field(default=None, description="Open action ID")
    command_id: str | None = Field(default=None, description="Open command ID")
    accepted_at: str | None = Field(default=None, description="Accepted timestamp")


class OverlayBootstrapResponse(BaseModel):
    """Backend-owned overlay bootstrap response."""

    suggestion_id: str = Field(description="Suggestion ID")
    artifacts_root: str = Field(
        description="Absolute folder that snapshot.artifacts are relative to"
    )
    snapshot: OverlaySnapshotModel = Field(description="Replay-derived snapshot")
    last_sequence: int = Field(description="Last durable public event sequence")
    live_resume: OverlayLiveResumeModel = Field(description="Live resume hint")
