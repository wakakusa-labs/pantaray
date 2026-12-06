"""Lens runs look for one pattern each; the selector picks candidates or none."""

import asyncio
import itertools
import random
from datetime import UTC, datetime
from pathlib import Path

import pytest
from tests.unit.agents.suggestion_agent.prompt_support import (
    MAKE_CONFIG,
    NO_SUGGESTION,
    NUDGE_CONFIG,
    TODO_DUE,
)

from pantaray_agents.agents.artifact_react import ReactLoopStep
from pantaray_agents.agents.core.mixins.llm_tool_use_mixin import ActionTurnReply
from pantaray_agents.agents.suggestion_agent.lenses import (
    EXAMPLES_PER_LENS_RUN,
    LENS_STEP_STRIDE,
    LENS_WEIGHTS,
    LENSES_PER_SUGGESTION,
    SELECTOR_MAX_LLM_TURNS,
    SELECTOR_TOOL_IDS,
    SUGGESTION_LENS_PROMPT_NAME,
    SUGGESTION_SELECTOR_PROMPT_NAME,
    SampledLens,
    decide_with_lenses,
    goal_suggestion_ids,
    lens_section,
    sample_lenses,
)
from pantaray_agents.agents.suggestion_agent.make import FINISH_SUGGESTION_TOOL_NAME
from pantaray_agents.agents.suggestion_agent.nudges import PastSuggestions
from pantaray_agents.agents.suggestion_agent.react import SUGGESTION_MAX_LLM_TURNS
from pantaray_agents.agents.suggestion_agent.research import SuggestionMakeTools
from pantaray_agents.config_tunables import load_local_runtime_tunables
from pantaray_agents.conversation.loop import (
    REPAIR_MAX_ATTEMPTS,
    ConversationRequest,
    ConversationTurnsExhausted,
)
from pantaray_agents.mock.suggestion_research import (
    build_mock_suggestion_research_tools,
)
from pantaray_agents.utils.prompt_loader import PromptConfig, PromptLoader
from pantaray_llm.contracts.action_turn import LlmActionTurnResponse
from pantaray_llm.contracts.conversation import LlmTurnUserItem
from pantaray_llm.contracts.input_block import LlmInputTextBlock
from pantaray_llm.contracts.tool_use import LlmToolCall

LENSES = ("take_over", "likely_forgotten", "perspective")


def _suggestion(point: str) -> dict[str, object]:
    return {
        "has_suggestion": True,
        "interaction_contract": "action_offer",
        "next_step": "Pantaray drafts it.",
        "key_point": point,
        "suggestion_summary": f"### Target\n{point}",
        "target_context": {"organization_name": None, "project_name": None},
        "candidates": [],
    }


def _opening(request: ConversationRequest) -> str:
    # A lens run's lens, or the selector's candidates, leads its history.
    first = request.conversation[0]
    assert isinstance(first, LlmTurnUserItem)
    block = first.content[0]
    assert isinstance(block, LlmInputTextBlock)
    return block.text


def _kept(submission: dict[str, object]) -> dict[str, object]:
    return {
        "has_suggestion": True,
        "interaction_contract": submission["interaction_contract"],
        "key_point": submission["key_point"],
        "next_step": submission["next_step"],
        "artifacts": [],
        "todo_due": TODO_DUE.isoformat(),
        "continues_todo": None,
        "notify": None,
    }


def _reply(call: LlmToolCall) -> ActionTurnReply:
    return ActionTurnReply(
        response=LlmActionTurnResponse(mode="action_turn", messages=[], calls=[call]),
        provider_turn=None,
    )


def _model(selections, submissions: dict[str, dict[str, object]]):
    """Lens runs submit ``submissions``; the selector makes ``selections`` in turn,
    each a tool call's name and arguments."""

    selector_requests: list[ConversationRequest] = []
    selections = list(selections)
    call_ids = itertools.count()

    async def send(request: ConversationRequest, _sink: object) -> ActionTurnReply:
        names = {tool.name for tool in request.tools}
        if "select_suggestion" in names:
            selector_requests.append(request)
            name, arguments = selections.pop(0)
            return _reply(
                LlmToolCall(
                    call_id=f"c{next(call_ids)}", name=name, arguments=arguments
                )
            )
        lens = next(
            lens for lens in LENSES if f"### {lens.title()}" in _opening(request)
        )
        making = FINISH_SUGGESTION_TOOL_NAME in names
        return _reply(
            LlmToolCall(
                call_id=f"c{next(call_ids)}",
                name=FINISH_SUGGESTION_TOOL_NAME if making else "submit_suggestion",
                arguments=_kept(submissions[lens])
                if making
                else submissions.get(lens, NO_SUGGESTION),
            )
        )

    return send, selector_requests


def _choose(*choices: int) -> tuple[str, dict[str, object]]:
    return "select_suggestion", {"choices": list(choices), "reason": "why"}


async def _decide(send, steps: list[ReactLoopStep], research_tools=None):
    loader = PromptLoader()
    lens_config = loader.load_config(SUGGESTION_LENS_PROMPT_NAME)
    # Title each lens by its key so the fake model can tell the runs apart.
    lens_config.role_rules = {lens: f"### {lens.title()}" for lens in LENSES}

    async def record(step: ReactLoopStep) -> None:
        steps.append(step)

    return await decide_with_lenses(
        user_id="user",
        suggestion_id="sug",
        initial_prompt="shared context",
        system_instruction="rules",
        current_time="now",
        stable_memory_context="lessons index",
        recent_suggestions="earlier ideas",
        past=PastSuggestions((), datetime(2026, 10, 12, tzinfo=UTC)),
        lenses=tuple(SampledLens(lens, 0) for lens in LENSES),
        lens_config=lens_config,
        selector_config=loader.load_config(SUGGESTION_SELECTOR_PROMPT_NAME),
        nudge_config=NUDGE_CONFIG,
        make_config=MAKE_CONFIG,
        research_tools=research_tools or build_mock_suggestion_research_tools(),
        send_turn=send,
        record_step=record,
        project_names=(),
        open_todo_ids=frozenset(),
        review=_no_review,
    )


async def _no_review(_request: object) -> None:
    raise AssertionError("no follow-up is set up here")


def test_each_suggestion_samples_distinct_lenses_from_the_whole_pool() -> None:
    rng = random.Random(1)
    seen: set[str] = set()
    for _ in range(200):
        names = {lens.name for lens in sample_lenses(rng)}
        assert len(names) == LENSES_PER_SUGGESTION
        seen.update(names)
    assert seen == set(LENS_WEIGHTS)


def _shown_examples(section: str) -> list[str]:
    return [line[2:] for line in section.splitlines() if line.startswith("- ")]


def test_every_sampled_lens_has_a_text_and_examples_to_draw() -> None:
    config = PromptLoader().load_config(SUGGESTION_LENS_PROMPT_NAME)
    assert set(config.role_rules) == set(LENS_WEIGHTS)
    for name in LENS_WEIGHTS:
        section = lens_section(config, SampledLens(name, 0))
        assert len(_shown_examples(section)) == EXAMPLES_PER_LENS_RUN, name


def test_a_lens_run_shows_a_seeded_draw_from_the_lens_examples() -> None:
    pool = [f"Person {n} faces case {n}, told over two lines." for n in range(5)]
    wrapped = "".join(
        f"\n- Person {n} faces case {n},\n  told over two lines." for n in range(5)
    )
    config = PromptConfig(
        prompt="Kind:\n{lens}",
        role_rules={"lens": f"### Lens\nLook for it.\nExamples:{wrapped}"},
    )
    draws: set[tuple[str, ...]] = set()
    for seed in range(30):
        section = lens_section(config, SampledLens("lens", seed))
        shown = _shown_examples(section)

        assert section.startswith("Kind:\n### Lens\nLook for it.\nExamples:\n")
        assert len(shown) == len(set(shown)) == EXAMPLES_PER_LENS_RUN
        assert set(shown) <= set(pool)
        assert section == lens_section(config, SampledLens("lens", seed))
        draws.add(tuple(shown))
    # Different seeds show different examples, so no one case anchors every run.
    assert len(draws) > 1


@pytest.mark.asyncio
async def test_the_selector_checks_memory_then_its_choice_maps_to_that_candidate(
    tmp_path: Path,
) -> None:
    send, selector_requests = _model(
        [("read", {"path": "/memory/agent_experience/index.md"}), _choose(2)],
        {
            "take_over": _suggestion("first idea"),
            "perspective": _suggestion("third idea"),
        },
    )
    steps: list[ReactLoopStep] = []

    decision = await _decide(
        send, steps, build_mock_suggestion_research_tools(tmp_path / "made")
    )

    assert decision.selected_lens == "perspective"
    assert decision.extraction["decided"]["key_point"] == "third idea"
    assert [c.lens for c in decision.candidates] == ["take_over", "perspective"]
    first = selector_requests[0]
    # It reads the user's memory, and only that, from the memory index it is given.
    assert {tool.name for tool in first.tools} == {
        "select_suggestion",
        *SELECTOR_TOOL_IDS,
    }
    assert "lessons index" in first.prompt
    # It sees what the user was already shown.
    assert "earlier ideas" in first.prompt
    # The selector compares candidates, not patterns.
    candidates = _opening(first)
    assert "first idea" in candidates
    assert "take_over" not in candidates.lower().replace(" ", "_")
    # The history reads the lens from the latest llm step with a tool_output:
    # the selector's record, after the lens runs and its own turns, and before
    # the chosen run's make stage.
    recorded = [s for s in steps if s.step_kind == "llm" and s.tool_output]
    assert len(recorded) == 1
    assert recorded[0].tool_output == {"selected_lens": "perspective"}
    selector_steps = [s.step_number for s in steps if 30_000 < s.step_number]
    assert min(selector_steps) == 30_001
    assert recorded[0].step_number > max(
        s.step_number for s in steps if s.tool_name == "read"
    )
    assert max(selector_steps) > recorded[0].step_number


class _MakeRunIds:
    """Mock tools that note which run each make stage reads and which
    Suggestion's folder it writes into."""

    def __init__(self, folder: Path) -> None:
        self.tools = build_mock_suggestion_research_tools(folder)
        self.made: list[tuple[str, str]] = []

    async def build_tool_definitions(self, **kwargs: str):
        return await self.tools.build_tool_definitions(**kwargs)

    async def build_make_tools(
        self, *, user_id: str, run_id: str, suggestion_id: str
    ) -> SuggestionMakeTools:
        self.made.append((run_id, suggestion_id))
        return await self.tools.build_make_tools(
            user_id=user_id, run_id=run_id, suggestion_id=suggestion_id
        )


@pytest.mark.asyncio
async def test_each_chosen_goal_is_made_as_its_own_suggestion_in_the_chosen_order(
    tmp_path: Path,
) -> None:
    send, _ = _model(
        [_choose(2, 1)],
        {
            "take_over": _suggestion("first idea"),
            "perspective": _suggestion("third idea"),
        },
    )
    tools = _MakeRunIds(tmp_path / "made")
    steps: list[ReactLoopStep] = []

    decision = await _decide(send, steps, tools)

    # The first choice is this Suggestion; the next takes the first other id.
    assert decision.selected_lens == "perspective"
    assert decision.extraction["decided"]["key_point"] == "third idea"
    [other] = decision.others
    assert (other.suggestion_id, other.lens) == (
        goal_suggestion_ids("sug")[0],
        "take_over",
    )
    assert other.extraction["decided"]["key_point"] == "first idea"
    # Each reads the run's research and makes its files in its own folder.
    assert sorted(tools.made) == sorted([("sug", "sug"), ("sug", other.suggestion_id)])
    # No two steps of the run share a number.
    numbers = [s.step_number for s in steps if s.status != "processing"]
    assert len(numbers) == len(set(numbers))


@pytest.mark.asyncio
async def test_a_repeated_choice_is_sent_back_to_the_selector(tmp_path: Path) -> None:
    send, selector_requests = _model(
        [_choose(1, 1), _choose(1)], {"take_over": _suggestion("only idea")}
    )

    decision = await _decide(
        send, [], build_mock_suggestion_research_tools(tmp_path / "made")
    )

    assert len(selector_requests) == 2
    assert decision.others == ()


def test_a_lens_run_cannot_record_into_the_next_runs_step_range() -> None:
    parallel = load_local_runtime_tunables().action_agent.max_parallel_tool_calls
    per_turn = 1 + parallel + 2 * REPAIR_MAX_ATTEMPTS

    assert SUGGESTION_MAX_LLM_TURNS * per_turn < LENS_STEP_STRIDE


@pytest.mark.asyncio
async def test_the_selector_can_decline_every_candidate() -> None:
    send, _ = _model([_choose()], {"likely_forgotten": _suggestion("only idea")})
    steps: list[ReactLoopStep] = []

    decision = await _decide(send, steps)

    assert decision.selected_lens is None
    assert steps[-1].tool_output == {"selected_lens": None}
    assert decision.extraction["has_suggestion"] is False
    assert decision.extraction["decided"] is None


@pytest.mark.asyncio
async def test_an_unknown_choice_is_sent_back_to_the_selector(
    tmp_path: Path,
) -> None:
    send, selector_requests = _model(
        [_choose(3), _choose(1)], {"take_over": _suggestion("only idea")}
    )

    decision = await _decide(
        send, [], build_mock_suggestion_research_tools(tmp_path / "made")
    )

    assert len(selector_requests) == 2
    assert decision.selected_lens == "take_over"


@pytest.mark.asyncio
async def test_a_selector_that_never_chooses_fails_the_suggestion() -> None:
    # Reading without end must not pass for "no suggestion".
    send, selector_requests = _model(
        [("grep", {"pattern": "x"})] * (SELECTOR_MAX_LLM_TURNS + 2),
        {"take_over": _suggestion("only idea")},
    )

    with pytest.raises(ConversationTurnsExhausted):
        await _decide(send, [])

    assert len(selector_requests) <= SELECTOR_MAX_LLM_TURNS + 1


@pytest.mark.asyncio
async def test_no_candidate_skips_the_selector() -> None:
    send, selector_requests = _model([_choose(1)], {})

    decision = await _decide(send, [])

    assert selector_requests == []
    assert decision.extraction["has_suggestion"] is False


@pytest.mark.asyncio
async def test_a_failed_lens_run_stops_the_other_runs() -> None:
    stopped: list[str] = []

    async def send(request: ConversationRequest, _sink: object) -> ActionTurnReply:
        assert "select_suggestion" not in {t.name for t in request.tools}
        lens = _opening(request)
        if "### Take_Over" in lens:
            raise RuntimeError("model unavailable")
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopped.append(lens)
            raise
        raise AssertionError("unreachable")

    with pytest.raises(RuntimeError, match="model unavailable"):
        await _decide(send, [])

    assert len(stopped) == 2
