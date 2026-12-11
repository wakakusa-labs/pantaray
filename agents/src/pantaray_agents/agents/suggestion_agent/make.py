"""The make stage: the selected lens run, its research still in context, makes
what it suggests with tools that write only into the Suggestion's artifact
folder, and ends with ``finish_suggestion``: the decision as it now stands.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from pantaray_agents import todo_ux_feature
from pantaray_agents.conversation.loop import Continue, Finish, IdleTurn
from pantaray_agents.conversation.window import ConversationEntry
from pantaray_agents.local_runtime.todos.clock import read_todo_clock
from pantaray_agents.schema.agent.action_message import (
    ACTION_MESSAGE_CONTENT_MAX_CODEPOINTS,
)
from pantaray_agents.schema.agent.suggestion import (
    SUGGESTION_ARTIFACTS_MAX_COUNT,
    SuggestionArtifacts,
    SuggestionDecidedContent,
    SuggestionExtraction,
    SuggestionInteractionContract,
    SuggestionTodoAppend,
)
from pantaray_agents.tools.contract import (
    BrokerPolicyError,
    resolve_react_tool_definitions,
)
from pantaray_agents.tools.files.workspace_descriptor_access import (
    WorkspacePathMissingError,
    open_workspace_file_descriptor,
)
from pantaray_agents.utils.prompt_loader import PromptConfig
from pantaray_llm.contracts.conversation import LlmTurnToolResultItem
from pantaray_llm.contracts.tool_use import LlmToolDefinition

from .followups import FollowupReview, SuggestionFollowups
from .nudges import render_nudge
from .output import checked_next_step
from .react import (
    SUGGESTION_PYTHON_TOOL_ID,
    SUGGESTION_TOOL_IDS,
    SuggestionConversation,
    SuggestionRunSteps,
    SuggestionStepRecorder,
    offered_tool_ids,
)
from .research import SuggestionResearchTools

SUGGESTION_MAKE_PROMPT_NAME = "suggestion/suggestion_make"
FINISH_SUGGESTION_TOOL_NAME = "finish_suggestion"
MAKE_STAGE_TOOL_IDS = (
    *SUGGESTION_TOOL_IDS,
    "apply_patch",
    SUGGESTION_PYTHON_TOOL_ID,
    "render_html_page",
    "save_html_as_pdf",
)
# The make prompt's lines on where the Suggestion lands in the TODO list, left
# out while the TODO list is off.
TODO_FIELDS = "todo_fields"
_FINISH_REQUIRED = (
    "Respond with tool calls. When you are done, call "
    f"`{FINISH_SUGGESTION_TOOL_NAME}` alone with your decision."
)


class _MadeOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    has_suggestion: bool
    interaction_contract: SuggestionInteractionContract | None
    key_point: str = Field(max_length=ACTION_MESSAGE_CONTENT_MAX_CODEPOINTS)
    next_step: str | None = Field(
        default=None, max_length=ACTION_MESSAGE_CONTENT_MAX_CODEPOINTS
    )
    artifacts: SuggestionArtifacts
    # Offered only while the TODO list is on.
    todo_due: date | None = None
    continues_todo: str | None = None
    notify: bool | None = None


@dataclass(frozen=True, slots=True)
class _Made:
    decided: SuggestionDecidedContent | None  # None drops the Suggestion
    artifacts: list[str]
    # Where it lands in the TODO list, one or the other; both None while the
    # TODO list is off.
    todo_due: date | None
    todo_append: SuggestionTodoAppend | None


def _finish_tool(*, with_todo: bool) -> LlmToolDefinition:
    todo_fields: dict[str, object] = (
        {
            "todo_due": {
                "type": ["string", "null"],
                "description": (
                    "The new TODO's due date, YYYY-MM-DD; null when it continues "
                    "an open TODO or is dropped."
                ),
            },
            "continues_todo": {
                "type": ["string", "null"],
                "description": (
                    "The id of the open TODO whose work it continues; null for "
                    "new work or when dropped."
                ),
            },
            "notify": {
                "type": ["boolean", "null"],
                "description": (
                    "With continues_todo, whether to notify the user; null otherwise."
                ),
            },
        }
        if with_todo
        else {}
    )
    return LlmToolDefinition(
        name=FINISH_SUGGESTION_TOOL_NAME,
        description=(
            "Submit the suggestion as it stands now: with the files you made, "
            "unchanged when you made none, or dropped."
        ),
        parameters={
            "type": "object",
            "additionalProperties": False,
            "required": [
                "has_suggestion",
                "interaction_contract",
                "key_point",
                "next_step",
                "artifacts",
                *todo_fields,
            ],
            "properties": {
                **todo_fields,
                "has_suggestion": {"type": "boolean"},
                "interaction_contract": {
                    "type": ["string", "null"],
                    "enum": ["action_offer", "message_only", None],
                },
                "key_point": {
                    "type": "string",
                    "maxLength": ACTION_MESSAGE_CONTENT_MAX_CODEPOINTS,
                },
                "next_step": {
                    "type": ["string", "null"],
                    "maxLength": ACTION_MESSAGE_CONTENT_MAX_CODEPOINTS,
                    "description": (
                        "For action_offer, required: the step kept as the "
                        "offer, which Pantaray takes once the user says yes. "
                        "Null for message_only or when dropped."
                    ),
                },
                "artifacts": {
                    "type": "array",
                    "maxItems": SUGGESTION_ARTIFACTS_MAX_COUNT,
                    "items": {"type": "string"},
                    "description": (
                        "The files to show the user, relative to the artifact "
                        "folder, in the order to show them; empty when none."
                    ),
                },
            },
        },
    )


def _parse_made(
    arguments: Mapping[str, object],
    folder: Path,
    *,
    today: date | None,
    open_todo_ids: frozenset[str],
    ready_only: bool = False,
) -> _Made:
    """`today` is the user's date while the TODO list is on, and None while it is off."""

    output = _MadeOutput.model_validate(arguments)
    key_point = output.key_point.strip()
    contract = output.interaction_contract
    if not output.has_suggestion:
        if (
            key_point
            or contract is not None
            or output.next_step
            or output.artifacts
            or output.todo_due is not None
            or output.continues_todo is not None
            or output.notify is not None
        ):
            raise ValueError(
                "key_point must be empty, interaction_contract, next_step, "
                "todo_due, continues_todo and notify null and artifacts empty "
                "when has_suggestion=false"
            )
        return _Made(None, [], None, None)
    if not key_point or contract is None:
        raise ValueError(
            "key_point and interaction_contract are required when has_suggestion=true"
        )
    todo_append = None if today is None else _todo_append(output, today, open_todo_ids)
    if ready_only:
        if (
            contract != "message_only"
            or len(output.artifacts) != 1
            or Path(output.artifacts[0]).suffix.casefold() not in {".txt", ".md"}
            or output.todo_due is not None
            or output.continues_todo is not None
            or output.notify is not None
        ):
            raise ValueError(
                "Submit one finished text or Markdown file, or drop the suggestion"
            )
    elif contract == "message_only" and todo_append is None:
        raise ValueError(
            "a new goal needs Pantaray's next step: make interaction_contract "
            "action_offer and say in key_point what Pantaray would do next once "
            "the user agrees, now or later; message_only is only for a new fact "
            "added to an open TODO with continues_todo. If Pantaray can take on "
            "nothing toward this goal, call it with has_suggestion=false"
        )
    for path in output.artifacts:
        try:
            os.close(
                open_workspace_file_descriptor(root_path=folder, relative_path=path)
            )
        except (WorkspacePathMissingError, BrokerPolicyError) as exc:
            raise ValueError(f"{path} is not a file in the artifact folder") from exc
    return _Made(
        {
            "interaction_contract": contract,
            "key_point": key_point,
            "next_step": checked_next_step(contract, output.next_step),
        },
        output.artifacts,
        output.todo_due if today is not None and todo_append is None else None,
        todo_append,
    )


def _todo_append(
    output: _MadeOutput, today: date, open_todo_ids: frozenset[str]
) -> SuggestionTodoAppend | None:
    """The open TODO a shown Suggestion is added to, or None for a TODO of its own."""

    if output.continues_todo is None:
        if output.todo_due is None:
            raise ValueError(
                "todo_due or continues_todo is required when has_suggestion=true"
            )
        if output.todo_due < today:
            raise ValueError(f"todo_due must be today ({today}) or later")
        if output.notify is not None:
            raise ValueError("notify must be null without continues_todo")
        return None
    if output.todo_due is not None:
        raise ValueError("todo_due must be null with continues_todo")
    if output.continues_todo not in open_todo_ids:
        raise ValueError(
            f"continues_todo {output.continues_todo} is not an id from the Open "
            "TODOs; give one of those ids, or null with todo_due for new work"
        )
    if output.notify is None:
        raise ValueError("notify, true or false, is required with continues_todo")
    return SuggestionTodoAppend(todo_id=output.continues_todo, notify=output.notify)


async def make_suggestion_artifacts(
    *,
    user_id: str,
    run_id: str,
    suggestion_id: str,
    extraction: SuggestionExtraction,
    conversation: SuggestionConversation,
    research_tools: SuggestionResearchTools,
    make_config: PromptConfig,
    record_step: SuggestionStepRecorder,
    open_todo_ids: frozenset[str],
    review: FollowupReview,
    ready_only: bool = False,
) -> SuggestionExtraction | None:
    """Continue the selected run to make its files; None when it drops the
    Suggestion.

    It reads what the research run ``run_id`` kept and writes into the folder
    of ``suggestion_id``, which is that run's own id or one of its other goals'.
    The Suggestion job owns the folder: it removes it unless a successful
    Suggestion listing these files is saved.
    """

    submitted = conversation.ending_call
    assert submitted is not None  # The lens run ended on it.
    make_tools = await research_tools.build_make_tools(
        user_id=user_id, run_id=run_id, suggestion_id=suggestion_id
    )
    folder = make_tools.folder
    with_todo = todo_ux_feature.TODO_UX_ENABLED and not ready_only
    instruction = (
        make_config.require_role_rule("ready_file")
        if ready_only
        else make_instruction(make_config, with_todo=with_todo)
    )
    decided = extraction["decided"]
    assert decided is not None  # Only a run that decided to suggest is made.
    # A follow-up belongs to the TODO the Suggestion becomes, so only while
    # the TODO list is on.
    followups = SuggestionFollowups(
        suggestion_id=suggestion_id,
        offer="\n\nNext step: ".join(
            text for text in (decided["key_point"], decided["next_step"]) if text
        ),
        review=review,
    )
    tools = resolve_react_tool_definitions(
        definitions=make_tools.definitions,
        tool_ids=offered_tool_ids(make_tools.definitions, MAKE_STAGE_TOOL_IDS),
    )

    def decide(turn: IdleTurn) -> Finish[_Made] | Continue:
        if turn.ending_call is None:
            return Continue(_FINISH_REQUIRED)
        try:
            made = _parse_made(
                turn.ending_call.arguments,
                folder,
                # Read at each submission, so a run that crosses midnight
                # is held to the new day.
                today=date.fromisoformat(read_todo_clock().today)
                if with_todo
                else None,
                open_todo_ids=open_todo_ids,
                ready_only=ready_only,
            )
        except (ValidationError, ValueError) as exc:
            return Continue(
                f"{FINISH_SUGGESTION_TOOL_NAME} was rejected: {str(exc)[:1200]}"
            )
        # The run judged its first key point; what it made may read differently.
        notice = (
            None
            if turn.final or made.decided is None
            else conversation.repeat_notice(made.decided["key_point"])
        )
        if notice is not None:
            return Continue(
                render_nudge(
                    conversation.nudge_config, FINISH_SUGGESTION_TOOL_NAME, notice
                )
            )
        return Finish(made)

    made = await conversation.converse(
        tools=(*tools, followups.definition()) if with_todo else tools,
        ending_tool=_finish_tool(with_todo=with_todo),
        opening=(
            ConversationEntry(
                LlmTurnToolResultItem(
                    type="tool_result",
                    call_id=submitted.call_id,
                    name=submitted.name,
                    output={"status": "selected", "instruction": instruction},
                )
            ),
        ),
        steps=SuggestionRunSteps(run_id=run_id, record=record_step, prompt=instruction),
        decide=decide,
    )
    if made.decided is None:
        return None
    return {
        **extraction,
        "decided": made.decided,
        "interaction_contract": made.decided["interaction_contract"],
        "artifacts": made.artifacts,
        "todo_due": made.todo_due,
        "todo_append": made.todo_append,
        # Kept for a TODO of its own only: an open TODO's work goes on in its
        # own conversation.
        "followups": tuple(followups.scheduled) if made.todo_due is not None else (),
    }


def make_instruction(config: PromptConfig, *, with_todo: bool) -> str:
    """The make prompt, with its lines on the TODO list only while it is on."""

    placeholder = f"{{{TODO_FIELDS}}}\n"
    rule = config.require_role_rule(TODO_FIELDS) if with_todo else ""
    return config.prompt.replace(placeholder, rule).strip()


__all__ = [
    "FINISH_SUGGESTION_TOOL_NAME",
    "MAKE_STAGE_TOOL_IDS",
    "SUGGESTION_MAKE_PROMPT_NAME",
    "make_instruction",
    "make_suggestion_artifacts",
]
