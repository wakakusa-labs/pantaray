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

from pydantic import BaseModel, ConfigDict

from pantaray_agents.agents.artifact_react import ReactLoopStep
from pantaray_agents.schema.agent.action_message import (
    ACTION_MESSAGE_CONTENT_MAX_CODEPOINTS,
)
from pantaray_agents.schema.agent.suggestion import (
    SuggestionDecidedContent,
    SuggestionFollowup,
    SuggestionTodo,
)
from pantaray_agents.utils.prompt_loader import PromptConfig
from pantaray_llm.contracts.tool_use import LlmToolDefinition

from .followups import describe_followups
from .react import SuggestionStepRecorder, SuggestionToolCallGenerator

SUGGESTION_WRITER_PROMPT_NAME = "suggestion/suggestion_writer"
# Runs on the Suggestion inference profile: Cloud serves only the purposes of its
# pinned pantaray-llm, so a writer-specific purpose would need a Cloud release.
SUGGESTION_WRITER_STAGE = "suggestion_writer"
WRITE_SUGGESTION_TOOL_NAME = "write_suggestion"
_KIND_LABELS = {"action_offer": "offer", "message_only": "advice"}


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
    # The later turns set up with that TODO, which the message tells of.
    followups: tuple[SuggestionFollowup, ...]


class _WrittenOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str
    todo: str | None = None
    todo_note: str | None = None
    followup_lines: list[str] | None = None


def build_writer_request(
    config: PromptConfig,
    decided: SuggestionDecidedContent,
    *,
    goal: str,
    answer_language: str,
    todo_due: date | None,
    followups: tuple[SuggestionFollowup, ...],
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
        next_step=decided["next_step"] or "none",
        followups=describe_followups(followups),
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
        tool=writer_tool(with_todo=with_todo, followups=len(followups)),
        todo_due=todo_due,
        followups=followups,
    )


def writer_tool(*, with_todo: bool, followups: int = 0) -> LlmToolDefinition:
    """The writer's one tool; with the TODO list on, it also writes the TODO,
    and one line for each of its ``followups``."""

    properties: dict[str, object] = {
        "message": {"type": "string", "description": "The message to the user."},
    }
    if not with_todo:
        return _tool(properties, "Submit the message.")
    properties |= {
        "todo": {"type": "string", "description": "The TODO line."},
        "todo_note": {
            "type": "string",
            "description": (
                "One short line on where the work toward the goal stands, such "
                "as what Pantaray has made and that it waits for the go-ahead."
            ),
        },
    }
    if followups:
        properties["followup_lines"] = {
            "type": "array",
            "minItems": followups,
            "maxItems": followups,
            "items": {"type": "string", "minLength": 1},
            "description": (
                "One sentence for each follow-up, in the order given, saying "
                "what Pantaray will do and when; shown after the message."
            ),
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
    *,
    todo_due: date | None,
    followups: tuple[SuggestionFollowup, ...],
) -> WrittenSuggestion:
    """The answer and the TODO, due on `todo_due`, which the make stage chose;
    None while the TODO list is off. The TODO list's own rules check its line
    on save.

    A TODO is written only for a new goal, which is an offer: it waits for the
    user's go-ahead on Pantaray's next step.
    """

    output = _WrittenOutput.model_validate(arguments)
    lines = [line.strip() for line in output.followup_lines or ()]
    # Each follow-up runs without the user's reply, so the message the user
    # reads says so: the host shows the lines, whatever the message says.
    if len(lines) != len(followups) or not all(lines):
        raise ValueError(f"followup_lines needs {len(followups)} sentences")
    answer = check_written_answer(
        "\n\n".join((output.message.strip(), "\n".join(lines)))
        if lines
        else output.message
    )
    if todo_due is None:
        return WrittenSuggestion(answer, None)
    note = (output.todo_note or "").strip()
    if output.todo is None or not note:
        raise ValueError("todo and todo_note are required")
    return WrittenSuggestion(
        answer,
        SuggestionTodo(
            text=output.todo,
            outcome="continue",
            note=note,
            due_on=todo_due,
            completion="work",
            followups=followups,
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
    followups: tuple[SuggestionFollowup, ...],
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
        followups=followups,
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
            arguments, todo_due=request.todo_due, followups=request.followups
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
