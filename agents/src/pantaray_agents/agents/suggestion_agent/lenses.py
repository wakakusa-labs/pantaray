"""Look at the user's aims and needs from sampled angles in parallel, then pick one.

Each Suggestion samples three distinct angles ("lenses") by weight from one
pool, and for each lens run, independently, the outcome it looks for (its
"scope"). Every lens gets its own decision run on the shared prompt plus that
lens and scope, the lens shown with a few examples drawn from its pool; a
selector run then checks the candidates against the user's memory and picks the
single best one, or none, and only the chosen run goes on to make what it
suggests.
"""

from __future__ import annotations

import asyncio
import random
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Literal

from pantaray_agents.agents.artifact_react import ReactLoopStep
from pantaray_agents.conversation.loop import Continue, Finish, IdleTurn
from pantaray_agents.conversation.window import ConversationEntry
from pantaray_agents.schema.agent.suggestion import SuggestionExtraction
from pantaray_agents.tools.contract import resolve_react_tool_definitions
from pantaray_agents.utils.prompt_loader import PromptConfig
from pantaray_llm.contracts.tool_use import LlmToolDefinition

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
SUGGESTION_SCOPE_PROMPT_NAME = "suggestion/suggestion_scopes"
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
# Design limit: three candidates take a few reads each (lessons, big picture,
# decisions); raise these when selector runs end on the last turn.
SELECTOR_MAX_LLM_TURNS = 24
SELECTOR_MAX_TOOL_CALLS = 48
_SELECT_REQUIRED = (
    "Respond with tool calls. When your check is done, call "
    f"`{SELECT_SUGGESTION_TOOL_NAME}` alone with your choice."
)
LENS_WEIGHTS = {
    "research_and_tell": 1,
    "external_change": 1,
    "take_over": 1,
    "prepare_next_step": 1,
    "likely_forgotten": 1,
    "easier_way": 1,
    "worth_building": 2,
    "step_toward_aim": 2,
    "reuse_asset": 1,
    "decision_material": 1,
    "perspective": 1,
    "new_approach": 1,
    "new_opportunity": 1,
}
LENSES_PER_SUGGESTION = 3
type Scope = Literal["near", "large", "compounding"]
# Each lens run's scope is drawn from these with equal probability.
SCOPES: tuple[Scope, ...] = ("near", "large", "compounding")
# A lens's text lists its example pool after this line, one "- " item each.
LENS_EXAMPLES_HEADING = "Examples:"
# Two cases from different people show the range of a lens without one anchoring it.
EXAMPLES_PER_LENS_RUN = 2
# Lens runs share one Suggestion's step numbers: run i records from i * stride, and
# a number taken twice overwrites a step. A turn records itself, each call that comes
# back (max_parallel_tool_calls at most) and up to two failed sends per repair.
LENS_STEP_STRIDE = 10_000
_KIND_LABELS = {"action_offer": "offer", "message_only": "advice"}


@dataclass(frozen=True, slots=True)
class SampledLens:
    name: str
    # Draws this run's examples from the lens's pool.
    example_seed: int
    # The outcome this run looks for.
    scope: Scope


@dataclass(frozen=True, slots=True)
class LensCandidate:
    lens: str
    scope: Scope
    extraction: SuggestionExtraction
    conversation: SuggestionConversation


@dataclass(frozen=True, slots=True)
class _Selection:
    chosen: LensCandidate | None
    # The step that records the choice; the make stage records after it.
    step_number: int


@dataclass(frozen=True, slots=True)
class LensDecision:
    extraction: SuggestionExtraction
    candidates: tuple[LensCandidate, ...]
    selected_lens: str | None


def sample_lenses(rng: random.Random) -> tuple[SampledLens, ...]:
    remaining = dict(LENS_WEIGHTS)
    names = []
    for _ in range(LENSES_PER_SUGGESTION):
        (name,) = rng.choices(tuple(remaining), weights=tuple(remaining.values()))
        del remaining[name]
        names.append(name)
    seeds = [rng.getrandbits(32) for _ in names]
    return tuple(
        SampledLens(name, seed, rng.choice(SCOPES))
        for name, seed in zip(names, seeds, strict=True)
    )


def lens_section(
    lens_config: PromptConfig, scope_config: PromptConfig, lens: SampledLens
) -> str:
    """The lens's definition with a seeded draw of its examples, then its scope."""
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
    scope = scope_config.require_role_rule(lens.scope).strip()
    return (
        f"{lens_config.prompt.format(lens=text).rstrip()}\n\n"
        f"{scope_config.prompt.format(scope=scope)}"
    )


def _selector_tool(count: int) -> LlmToolDefinition:
    return LlmToolDefinition(
        name=SELECT_SUGGESTION_TOOL_NAME,
        description="Choose the candidate to show the user now, or none.",
        parameters={
            "type": "object",
            "additionalProperties": False,
            "required": ["choice", "reason"],
            "properties": {
                "choice": {"type": ["integer", "null"], "minimum": 1, "maximum": count},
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
    """Check the candidates against the user's memory, then pick one or none.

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

    def decide(turn: IdleTurn) -> Finish[tuple[int | None, str]] | Continue:
        if turn.ending_call is None:
            return Continue(_SELECT_REQUIRED)
        arguments = turn.ending_call.arguments
        choice = arguments.get("choice")
        if choice is not None and (
            isinstance(choice, bool)
            or not isinstance(choice, int)
            or not 1 <= choice <= len(candidates)
        ):
            return Continue(
                f"{SELECT_SUGGESTION_TOOL_NAME} was rejected: choice must be a "
                f"candidate's number from 1 to {len(candidates)}, or null"
            )
        return Finish((choice, str(arguments.get("reason") or "")))

    choice, reason = await conversation.converse(
        tools=resolve_react_tool_definitions(
            definitions=definitions, tool_ids=SELECTOR_TOOL_IDS
        ),
        ending_tool=_selector_tool(len(candidates)),
        opening=(ConversationEntry(user_text_item(listed)),),
        steps=steps,
        decide=decide,
    )
    chosen = None if choice is None else candidates[choice - 1]
    step_number = first_step + steps.count
    await record_step(
        ReactLoopStep(
            run_id=suggestion_id,
            step_number=step_number,
            step_kind="llm",
            status="success",
            response_text=f"choice={choice}; {reason}",
            # The recent-Suggestion history reads the shown Suggestion's lens
            # here; its scope is recorded beside it.
            tool_output={
                "selected_lens": None if chosen is None else chosen.lens,
                "selected_scope": None if chosen is None else chosen.scope,
            },
        )
    )
    return _Selection(chosen, step_number)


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
    scope_config: PromptConfig,
    selector_config: PromptConfig,
    nudge_config: PromptConfig,
    make_config: PromptConfig,
    research_tools: SuggestionResearchTools,
    send_turn: SuggestionTurnSender,
    record_step: SuggestionStepRecorder,
    project_names: tuple[str, ...],
    open_todo_ids: frozenset[str],
) -> LensDecision:
    """Run one decision run per lens in parallel and select among their candidates.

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
            lens=lens_section(lens_config, scope_config, lens),
            system_instruction=system_instruction,
            research_tools=research_tools,
            nudge_config=nudge_config,
            send_turn=send_turn,
            parse_output=parse_suggestion_output,
            record_step=record,
            past=past,
            project_names=project_names,
        )

    tasks = [
        asyncio.create_task(run_lens(index, lens)) for index, lens in enumerate(lenses)
    ]
    try:
        results = await asyncio.gather(*tasks)
    except BaseException:
        # No lens run may keep calling the model or recording steps once the
        # Suggestion has failed or been cancelled.
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    candidates = tuple(
        LensCandidate(lens.name, lens.scope, result.extraction, result.conversation)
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
    if chosen is None:
        declined = _declined(candidates[0].extraction)
        return LensDecision(declined, candidates, None)

    async def record_make(step: ReactLoopStep) -> None:
        # Its llm steps carry no tool_output, so the selector's record above
        # stays the one the recent-Suggestion history reads the lens from.
        await record_step(
            replace(step, step_number=step.step_number + selection.step_number)
        )

    made = await make_suggestion_artifacts(
        user_id=user_id,
        suggestion_id=suggestion_id,
        extraction=chosen.extraction,
        conversation=chosen.conversation,
        research_tools=research_tools,
        make_config=make_config,
        record_step=record_make,
        open_todo_ids=open_todo_ids,
    )
    if made is None:
        return LensDecision(_declined(chosen.extraction), candidates, None)
    return LensDecision(made, candidates, chosen.lens)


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
        "todo": None,
    }


__all__ = [
    "LENS_WEIGHTS",
    "LensCandidate",
    "LensDecision",
    "SUGGESTION_LENS_PROMPT_NAME",
    "SELECTOR_MAX_LLM_TURNS",
    "SELECTOR_MAX_TOOL_CALLS",
    "SELECTOR_TOOL_IDS",
    "SCOPES",
    "SUGGESTION_SCOPE_PROMPT_NAME",
    "SUGGESTION_SELECTOR_PROMPT_NAME",
    "SampledLens",
    "decide_with_lenses",
    "lens_section",
    "sample_lenses",
]
