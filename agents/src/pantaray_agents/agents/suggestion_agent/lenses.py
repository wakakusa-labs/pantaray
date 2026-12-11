"""Look at the user's aims and needs from sampled angles in parallel, then pick.

Each Suggestion samples distinct angles ("lenses") by weight from one pool.
Every lens gets its own decision run on the shared prompt plus that lens, shown
with a few examples drawn from the lens's pool; a selector run then checks the
candidates against the user's memory and picks the ones worth showing, each for
a different goal, or none. Each chosen run goes on to make what it suggests:
the first as this Suggestion, the others as Suggestions of their own.
"""

from __future__ import annotations

import asyncio
import random
import re
import uuid
from collections.abc import Awaitable, Sequence
from dataclasses import dataclass, replace

from pantaray_agents.agents.artifact_react import ReactLoopStep
from pantaray_agents.conversation.loop import Continue, Finish, IdleTurn
from pantaray_agents.conversation.window import ConversationEntry
from pantaray_agents.schema.agent.suggestion import SuggestionExtraction
from pantaray_agents.tools.contract import resolve_react_tool_definitions
from pantaray_agents.utils.prompt_loader import PromptConfig
from pantaray_llm.contracts.tool_use import LlmToolDefinition

from .followups import FollowupReview
from .make import make_suggestion_artifacts
from .nudges import PastSuggestions
from .output import parse_suggestion_output
from .react import (
    LensRunResult,
    SuggestionConversation,
    SuggestionRunSteps,
    SuggestionStepRecorder,
    SuggestionTurnSender,
    run_suggestion_react,
    user_text_item,
)
from .research import SuggestionResearchTools

SUGGESTION_LENS_PROMPT_NAME = "suggestion/suggestion_lenses"
SUGGESTION_SELECTOR_PROMPT_NAME = "suggestion/suggestion_selector"
SELECT_SUGGESTION_TOOL_NAME = "select_suggestion"
# The selector reads the user's memory, and only that, to check the candidates.
SELECTOR_TOOL_IDS = (
    "memory_search",
    "get_memory_reference",
    "read",
    "list",
    "glob",
    "grep",
)
# Design limit: five candidates take a few reads each (lessons, big picture,
# decisions); raise these when selector runs end on the last turn.
SELECTOR_MAX_LLM_TURNS = 40
SELECTOR_MAX_TOOL_CALLS = 80
_SELECT_REQUIRED = (
    "Respond with tool calls. When your check is done, call "
    f"`{SELECT_SUGGESTION_TOOL_NAME}` alone with your choice."
)
# Relative draw weights: unnoticed structural goals and stalled aims come up
# most, routine friction least, so the easy-to-find kind does not crowd out the
# rest. A recorded Suggestion may name a lens no longer here; it is only text.
LENS_WEIGHTS = {
    "perspective": 18,
    "step_toward_aim": 14,
    "external_change": 14,
    "new_approach": 12,
    "new_opportunity": 10,
    "likely_forgotten": 10,
    "check_premise": 8,
    "open_decision": 7,
    "recurring_friction": 7,
}
# Each lens run brings at most one candidate, so a generation shows at most this
# many goals.
LENSES_PER_SUGGESTION = 5
# A lens's text lists its example pool after this line, one "- " item each.
LENS_EXAMPLES_HEADING = "Examples:"
# Two cases from different people show the range of a lens without one anchoring it.
EXAMPLES_PER_LENS_RUN = 2
# Lens runs share one Suggestion's step numbers: run i records from i * stride, and
# a number taken twice overwrites a step. A turn records itself, each call that comes
# back (max_parallel_tool_calls at most) and up to two failed sends per repair. The
# make stages record after the selector the same way.
LENS_STEP_STRIDE = 10_000
# The other goals' Suggestion ids derive from the run's own, so a retried job
# makes and cleans up the same ones.
_GOAL_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "pantaray:suggestion_goal:v1")
_KIND_LABELS = {"action_offer": "offer", "message_only": "advice"}


@dataclass(frozen=True, slots=True)
class SampledLens:
    name: str
    # Draws this run's examples from the lens's pool.
    example_seed: int


@dataclass(frozen=True, slots=True)
class LensCandidate:
    lens: str
    extraction: SuggestionExtraction
    conversation: SuggestionConversation


@dataclass(frozen=True, slots=True)
class _Selection:
    chosen: tuple[LensCandidate, ...]
    # The step that records the choice; the make stages record after it.
    step_number: int


@dataclass(frozen=True, slots=True)
class MadeGoal:
    """A chosen goal after the first, made as a Suggestion of its own."""

    suggestion_id: str
    extraction: SuggestionExtraction
    lens: str


@dataclass(frozen=True, slots=True)
class LensDecision:
    # This Suggestion: the first chosen goal, or none.
    extraction: SuggestionExtraction
    candidates: tuple[LensCandidate, ...]
    selected_lens: str | None
    others: tuple[MadeGoal, ...] = ()


def goal_suggestion_ids(suggestion_id: str) -> tuple[str, ...]:
    """The Suggestion ids the run's goals after its first may take, in order."""

    return tuple(
        str(uuid.uuid5(_GOAL_NAMESPACE, f"{suggestion_id}:{index}"))
        for index in range(1, LENSES_PER_SUGGESTION)
    )


def sample_lenses(rng: random.Random) -> tuple[SampledLens, ...]:
    remaining = dict(LENS_WEIGHTS)
    names = []
    for _ in range(LENSES_PER_SUGGESTION):
        (name,) = rng.choices(tuple(remaining), weights=tuple(remaining.values()))
        del remaining[name]
        names.append(name)
    return tuple(SampledLens(name, rng.getrandbits(32)) for name in names)


def lens_section(lens_config: PromptConfig, lens: SampledLens) -> str:
    """The lens's definition with a seeded draw of its examples."""
    definition, _, pool_text = lens_config.require_role_rule(lens.name).partition(
        f"\n{LENS_EXAMPLES_HEADING}\n"
    )
    # Unwrap each "- " item; its continuation lines are indented.
    items = re.split(r"^- ", pool_text, flags=re.MULTILINE)[1:]
    pool = [" ".join(item.split()) for item in items]
    chosen = random.Random(lens.example_seed).sample(
        pool, min(EXAMPLES_PER_LENS_RUN, len(pool))
    )
    examples = "".join(f"\n- {example}" for example in chosen)
    text = f"{definition}\n{LENS_EXAMPLES_HEADING}{examples}" if chosen else definition
    return lens_config.prompt.format(lens=text)


def _selector_tool(count: int) -> LlmToolDefinition:
    return LlmToolDefinition(
        name=SELECT_SUGGESTION_TOOL_NAME,
        description="Choose the candidates to show the user now, or none.",
        parameters={
            "type": "object",
            "additionalProperties": False,
            "required": ["choices", "reason"],
            "properties": {
                "choices": {
                    "type": "array",
                    "items": {"type": "integer", "minimum": 1, "maximum": count},
                    "maxItems": count,
                    "uniqueItems": True,
                    "description": "Candidate numbers in the order to show them; "
                    "empty for none.",
                },
                "reason": {"type": "string"},
            },
        },
    )


def _format_candidates(candidates: Sequence[LensCandidate]) -> str:
    blocks = []
    for number, candidate in enumerate(candidates, 1):
        decided = candidate.extraction["decided"]
        if decided is None:
            raise ValueError("A selector candidate needs decided content")
        blocks.append(
            f"### Candidate {number}\n"
            f"Kind: {_KIND_LABELS[decided['interaction_contract']]}\n"
            f"Point: {decided['key_point']}\n"
            f"Next step: {decided['next_step'] or 'none'}\n"
            f"Context:\n{candidate.extraction['suggestion_summary']}"
        )
    return "\n\n".join(blocks)


async def _select(
    *,
    user_id: str,
    suggestion_id: str,
    candidates: Sequence[LensCandidate],
    current_time: str,
    stable_memory_context: str,
    recent_suggestions: str,
    past: PastSuggestions,
    selector_config: PromptConfig,
    nudge_config: PromptConfig,
    research_tools: SuggestionResearchTools,
    send_turn: SuggestionTurnSender,
    record_step: SuggestionStepRecorder,
    first_step: int,
) -> _Selection:
    """Check the candidates against the user's memory, then pick some or none.

    A run that ends without a valid choice fails the Suggestion, as a lens
    run's does.
    """

    if selector_config.system_instruction is None:
        raise ValueError("The Suggestion selector prompt has no system_instruction")
    context = selector_config.prompt.format(
        current_time=current_time,
        stable_memory_context=stable_memory_context,
        recent_suggestions=recent_suggestions,
    )
    listed = f"## Candidates\n{_format_candidates(candidates)}"
    definitions = await research_tools.build_tool_definitions(
        user_id=user_id, run_id=suggestion_id
    )
    conversation = SuggestionConversation(
        context=context,
        system_instruction=selector_config.system_instruction,
        send_turn=send_turn,
        past=past,
        nudge_config=nudge_config,
        max_turns=SELECTOR_MAX_LLM_TURNS,
        max_tool_calls=SELECTOR_MAX_TOOL_CALLS,
    )

    async def record(step: ReactLoopStep) -> None:
        await record_step(replace(step, step_number=step.step_number + first_step - 1))

    steps = SuggestionRunSteps(
        run_id=suggestion_id, record=record, prompt=f"{context.rstrip()}\n\n{listed}"
    )

    def decide(turn: IdleTurn) -> Finish[tuple[list[int], str]] | Continue:
        if turn.ending_call is None:
            return Continue(_SELECT_REQUIRED)
        arguments = turn.ending_call.arguments
        choices = arguments.get("choices")
        if (
            not isinstance(choices, list)
            or len(set(choices)) != len(choices)
            or not all(
                isinstance(choice, int)
                and not isinstance(choice, bool)
                and 1 <= choice <= len(candidates)
                for choice in choices
            )
        ):
            return Continue(
                f"{SELECT_SUGGESTION_TOOL_NAME} was rejected: choices must list "
                f"distinct candidate numbers from 1 to {len(candidates)}, or be empty"
            )
        return Finish((choices, str(arguments.get("reason") or "")))

    choices, reason = await conversation.converse(
        tools=resolve_react_tool_definitions(
            definitions=definitions, tool_ids=SELECTOR_TOOL_IDS
        ),
        ending_tool=_selector_tool(len(candidates)),
        opening=(ConversationEntry(user_text_item(listed)),),
        steps=steps,
        decide=decide,
    )
    chosen = tuple(candidates[choice - 1] for choice in choices)
    step_number = first_step + steps.count
    await record_step(
        ReactLoopStep(
            run_id=suggestion_id,
            step_number=step_number,
            step_kind="llm",
            status="success",
            response_text=f"choices={choices}; {reason}",
            # The recent-Suggestion history reads the shown Suggestion's lens here;
            # the other goals' lenses are recorded when they are saved.
            tool_output={"selected_lens": chosen[0].lens if chosen else None},
        )
    )
    return _Selection(chosen, step_number)


async def _all_or_none[T](runs: Sequence[Awaitable[T]]) -> list[T]:
    """Run in parallel; one failure fails all, and stops the rest from calling
    the model or recording steps."""

    tasks = [asyncio.ensure_future(run) for run in runs]
    try:
        return await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


async def decide_with_lenses(
    *,
    user_id: str,
    suggestion_id: str,
    initial_prompt: str,
    system_instruction: str,
    current_time: str,
    stable_memory_context: str,
    recent_suggestions: str,
    past: PastSuggestions,
    lenses: Sequence[SampledLens],
    lens_config: PromptConfig,
    selector_config: PromptConfig,
    nudge_config: PromptConfig,
    make_config: PromptConfig,
    research_tools: SuggestionResearchTools,
    send_turn: SuggestionTurnSender,
    record_step: SuggestionStepRecorder,
    project_names: tuple[str, ...],
    open_todo_ids: frozenset[str],
    review: FollowupReview,
    ready_only: bool = False,
) -> LensDecision:
    """Run one decision run per lens in parallel, select among their candidates
    and make each chosen one.

    Any run's failure fails the Suggestion, as a single run's failure does, and
    stops the other runs.
    """

    async def run_lens(index: int, lens: SampledLens) -> LensRunResult:
        offset = index * LENS_STEP_STRIDE

        async def record(step: ReactLoopStep) -> None:
            await record_step(replace(step, step_number=step.step_number + offset))

        return await run_suggestion_react(
            user_id=user_id,
            suggestion_id=suggestion_id,
            context=initial_prompt,
            lens=lens_section(lens_config, lens),
            system_instruction=system_instruction,
            research_tools=research_tools,
            nudge_config=nudge_config,
            send_turn=send_turn,
            parse_output=parse_suggestion_output,
            record_step=record,
            past=past,
            project_names=project_names,
        )

    results = await _all_or_none(
        [run_lens(index, lens) for index, lens in enumerate(lenses)]
    )
    candidates = tuple(
        LensCandidate(lens.name, result.extraction, result.conversation)
        for lens, result in zip(lenses, results, strict=True)
        if result.extraction["decided"] is not None
    )
    if not candidates:
        return LensDecision(results[0].extraction, (), None)

    selection = await _select(
        user_id=user_id,
        suggestion_id=suggestion_id,
        candidates=candidates,
        current_time=current_time,
        stable_memory_context=stable_memory_context,
        recent_suggestions=recent_suggestions,
        past=past,
        selector_config=selector_config,
        nudge_config=nudge_config,
        research_tools=research_tools,
        send_turn=send_turn,
        record_step=record_step,
        first_step=len(lenses) * LENS_STEP_STRIDE + 1,
    )
    chosen = selection.chosen
    if not chosen:
        declined = _declined(candidates[0].extraction)
        return LensDecision(declined, candidates, None)
    suggestion_ids = (suggestion_id, *goal_suggestion_ids(suggestion_id))

    async def make(index: int, candidate: LensCandidate) -> SuggestionExtraction | None:
        offset = selection.step_number + index * LENS_STEP_STRIDE

        async def record_make(step: ReactLoopStep) -> None:
            # Its llm steps carry no tool_output, so the selector's record above
            # stays the one the recent-Suggestion history reads the lens from.
            await record_step(replace(step, step_number=step.step_number + offset))

        return await make_suggestion_artifacts(
            user_id=user_id,
            run_id=suggestion_id,
            suggestion_id=suggestion_ids[index],
            extraction=candidate.extraction,
            conversation=candidate.conversation,
            research_tools=research_tools,
            make_config=make_config,
            record_step=record_make,
            open_todo_ids=open_todo_ids,
            review=review,
            ready_only=ready_only,
        )

    made = await _all_or_none(
        [make(index, candidate) for index, candidate in enumerate(chosen)]
    )
    first = made[0]
    others = tuple(
        MadeGoal(suggestion_ids[index], extraction, chosen[index].lens)
        for index, extraction in enumerate(made)
        if index and extraction is not None
    )
    if first is None:
        return LensDecision(_declined(chosen[0].extraction), candidates, None, others)
    return LensDecision(first, candidates, chosen[0].lens, others)


def _declined(extraction: SuggestionExtraction) -> SuggestionExtraction:
    return {
        **extraction,
        "answer": "",
        "decided": None,
        "suggestion_summary": None,
        "target_context": None,
        "has_suggestion": False,
        "interaction_contract": None,
        "todo_due": None,
        "todo_append": None,
        "followups": (),
        "todo": None,
    }


__all__ = [
    "LENS_WEIGHTS",
    "LensCandidate",
    "LensDecision",
    "MadeGoal",
    "SUGGESTION_LENS_PROMPT_NAME",
    "SELECTOR_MAX_LLM_TURNS",
    "SELECTOR_MAX_TOOL_CALLS",
    "SELECTOR_TOOL_IDS",
    "SUGGESTION_SELECTOR_PROMPT_NAME",
    "SampledLens",
    "decide_with_lenses",
    "goal_suggestion_ids",
    "lens_section",
    "sample_lenses",
]
