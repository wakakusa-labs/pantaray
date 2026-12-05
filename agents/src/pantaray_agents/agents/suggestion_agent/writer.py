"""Write the user-facing Suggestion text and its TODO from what the decision run decided.

The writer is one separate LLM call in a clean context. It sees only the decided
content, the goal the summary opens with and the answer language, never the
run's research, memory or the rest of suggestion_summary, so the text is written
from the point alone and the TODO line names the goal the completion judge reads.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict

from pantaray_agents.agents.artifact_react import ReactLoopStep
from pantaray_agents.schema.agent.action_message import (
    ACTION_MESSAGE_CONTENT_MAX_CODEPOINTS,
)
from pantaray_agents.schema.agent.suggestion import (
    SuggestionDecidedContent,
    SuggestionInteractionContract,
    SuggestionTodo,
    SuggestionTodoCompletion,
    SuggestionTodoOutcome,
)
from pantaray_agents.utils.prompt_loader import PromptConfig
from pantaray_llm.contracts.tool_use import LlmToolDefinition

from .react import SuggestionStepRecorder, SuggestionToolCallGenerator

SUGGESTION_WRITER_PROMPT_NAME = "suggestion/suggestion_writer"
# Runs on the Suggestion inference profile: Cloud serves only the purposes of its
# pinned pantaray-llm, so a writer-specific purpose would need a Cloud release.
SUGGESTION_WRITER_STAGE = "suggestion_writer"
WRITE_SUGGESTION_TOOL_NAME = "write_suggestion"
_KIND_LABELS = {"action_offer": "offer", "message_only": "advice"}
# The TODO states the writer chooses from: an outcome, or `read`, an open
# TODO whose whole content is the message, done once the user opens it.
type _TodoState = SuggestionTodoOutcome | Literal["read"]
# Per contract: the TODO states the writer may choose, then the descriptions of
# `todo_state` and `todo_note`. An offer's question is the offer itself, so only
# a notice can wait on the user's answer, and only a notice can be all there is.
_TODO_STATE_FIELDS: Mapping[
    SuggestionInteractionContract, tuple[tuple[_TodoState, ...], str, str]
] = {
    "action_offer": (
        ("open", "partial", "continue"),
        "Where that work stands once the user has the message: open when "
        "Pantaray has nothing left to do and the user takes it from here, "
        "partial when Pantaray made part of it and the rest is the user's, "
        "continue when Pantaray would carry on with the rest.",
        "For partial or continue, one short line on where the work stands; null "
        "when open.",
    ),
    "message_only": (
        ("open", "needs_user", "read"),
        "needs_user when the message asks the user for an answer the work is "
        "waiting on; open when the user acts on it themselves, such as a "
        "recommendation to follow; read when seeing what Pantaray found is all "
        "there is to it, so the TODO is done once the user opens the message.",
        "For needs_user, one short line naming the answer the work waits on; "
        "null when open.",
    ),
}


@dataclass(frozen=True, slots=True)
class WrittenSuggestion:
    answer: str
    # None while the TODO list is off and for a Suggestion added to an open TODO.
    todo: SuggestionTodo | None


@dataclass(frozen=True, slots=True)
class WriterRequest:
    system: str
    prompt: str
    tool: LlmToolDefinition
    # The due date of the TODO the writer is asked for; None asks for none.
    todo_due: date | None


class _WrittenOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str
    todo: str | None = None
    todo_state: _TodoState | None = None
    todo_note: str | None = None


def build_writer_request(
    config: PromptConfig,
    decided: SuggestionDecidedContent,
    *,
    goal: str,
    answer_language: str,
    todo_due: date | None,
) -> WriterRequest:
    """The writer's messages and tool, built from the decided content only.

    `todo_due` is the make stage's, which gives none while the TODO list is
    off and for a Suggestion added to an open TODO; without it the writer is
    asked for the message alone.
    """

    if not config.system_instruction:
        raise ValueError("The Suggestion writer prompt has no system_instruction")
    with_todo = todo_due is not None
    prompt = config.prompt.format(
        answer_language=answer_language,
        kind=_KIND_LABELS[decided["interaction_contract"]],
        goal=goal,
        key_point=decided["key_point"],
    )
    system = config.system_instruction
    placeholder = "{write_rule}\n"
    if placeholder in system:
        rule = config.require_role_rule(
            "write_with_todo" if with_todo else "write_message"
        )
        system = system.replace(placeholder, rule)
    system = system.replace("{answer_language}", answer_language)
    return WriterRequest(
        system=system,
        prompt=prompt,
        tool=writer_tool(decided["interaction_contract"], with_todo=with_todo),
        todo_due=todo_due,
    )


def writer_tool(
    contract: SuggestionInteractionContract, *, with_todo: bool
) -> LlmToolDefinition:
    """The writer's one tool; with the TODO list on, it says where the work stands."""

    properties: dict[str, object] = {
        "message": {"type": "string", "description": "The message to the user."},
    }
    if not with_todo:
        return _tool(properties, "Submit the message.")
    states, state_description, note_description = _TODO_STATE_FIELDS[contract]
    properties |= {
        "todo": {
            "type": "string",
            "description": "The TODO line.",
        },
        "todo_state": {
            "type": "string",
            "enum": list(states),
            "description": state_description,
        },
        "todo_note": {"type": ["string", "null"], "description": note_description},
    }
    return _tool(properties, "Submit the message and its TODO.")


def _tool(properties: dict[str, object], description: str) -> LlmToolDefinition:
    return LlmToolDefinition(
        name=WRITE_SUGGESTION_TOOL_NAME,
        description=description,
        parameters={
            "type": "object",
            "additionalProperties": False,
            "required": list(properties),
            "properties": properties,
        },
    )


def check_written_answer(text: str) -> str:
    """Return the trimmed text, or reject text the user could not be shown."""

    answer = text.strip()
    if not answer:
        raise ValueError("The Suggestion writer returned no text")
    if len(answer) > ACTION_MESSAGE_CONTENT_MAX_CODEPOINTS:
        raise ValueError(
            "The Suggestion writer returned more than "
            f"{ACTION_MESSAGE_CONTENT_MAX_CODEPOINTS} characters"
        )
    return answer


def parse_written_suggestion(
    arguments: Mapping[str, object],
    contract: SuggestionInteractionContract,
    *,
    todo_due: date | None,
) -> WrittenSuggestion:
    """The answer and the TODO, due on `todo_due`, which the make stage chose;
    None while the TODO list is off. The TODO list's own rules check its line
    on save."""

    output = _WrittenOutput.model_validate(arguments)
    answer = check_written_answer(output.message)
    if todo_due is None:
        return WrittenSuggestion(answer, None)
    if output.todo is None:
        raise ValueError("todo is required")
    state = output.todo_state
    if state is None or state not in _TODO_STATE_FIELDS[contract][0]:
        raise ValueError(f"todo_state {state} is not one for {contract}")
    if state in ("open", "read"):
        completion: SuggestionTodoCompletion = "opening" if state == "read" else "work"
        # An open TODO carries no report, so a note the model added is not kept.
        return WrittenSuggestion(
            answer,
            SuggestionTodo(
                text=output.todo,
                outcome="open",
                note=None,
                due_on=todo_due,
                completion=completion,
            ),
        )
    note = (output.todo_note or "").strip()
    if not note:
        raise ValueError(f"todo_note is required when todo_state is {state}")
    return WrittenSuggestion(
        answer,
        SuggestionTodo(
            text=output.todo,
            outcome=state,
            note=note,
            due_on=todo_due,
            completion="work",
        ),
    )


async def write_suggestion_answer(
    *,
    run_id: str,
    step_number: int,
    decided: SuggestionDecidedContent,
    goal: str,
    answer_language: str,
    todo_due: date | None,
    config: PromptConfig,
    generate_tool_call: SuggestionToolCallGenerator,
    record_step: SuggestionStepRecorder,
) -> WrittenSuggestion:
    """Write the answer and its TODO, and record the call as the run's next step.

    A failure is recorded on that step and raised, so the run ends through the
    model-error path and nothing is published without text.
    """

    request = build_writer_request(
        config,
        decided,
        goal=goal,
        answer_language=answer_language,
        todo_due=todo_due,
    )
    prompt = request.prompt
    await record_step(
        ReactLoopStep(
            run_id=run_id,
            step_number=step_number,
            step_kind="llm",
            status="processing",
            prompt_text=prompt,
        )
    )
    try:
        turn = await generate_tool_call(
            prompt=prompt,
            tools=(request.tool,),
            system_instruction=request.system,
            stage=SUGGESTION_WRITER_STAGE,
        )
        arguments = turn.call.arguments
        written = parse_written_suggestion(
            arguments, decided["interaction_contract"], todo_due=request.todo_due
        )
    except Exception as exc:
        # Recorded for the trace, then raised unchanged to the caller's error path.
        await record_step(
            ReactLoopStep(
                run_id=run_id,
                step_number=step_number,
                step_kind="llm",
                status="error",
                prompt_text=prompt,
                error_message=str(exc)[:1200],
            )
        )
        raise
    await record_step(
        ReactLoopStep(
            run_id=run_id,
            step_number=step_number,
            step_kind="llm",
            status="success",
            prompt_text=prompt,
            response_text=json.dumps(arguments, ensure_ascii=False),
        )
    )
    return written


__all__ = [
    "SUGGESTION_WRITER_PROMPT_NAME",
    "SUGGESTION_WRITER_STAGE",
    "WRITE_SUGGESTION_TOOL_NAME",
    "WriterRequest",
    "WrittenSuggestion",
    "build_writer_request",
    "check_written_answer",
    "parse_written_suggestion",
    "write_suggestion_answer",
    "writer_tool",
]
