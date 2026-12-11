"""The selected lens run continues its own conversation to make its files."""

from __future__ import annotations

import itertools
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from tests.unit.agents.suggestion_agent.prompt_support import (
    MAKE_CONFIG,
    NUDGE_CONFIG,
    OPEN_TODO_ID,
    TODO_DUE,
    serve_lens_runs,
    writer_call,
)

from pantaray_agents.agents.artifact_react import ReactLoopStep
from pantaray_agents.agents.core.mixins.llm_tool_use_mixin import ActionTurnReply
from pantaray_agents.agents.suggestion_agent.context_types import (
    SuggestionOpenTodo,
    SuggestionOpenTodos,
)
from pantaray_agents.agents.suggestion_agent.followups import (
    SCHEDULE_FOLLOWUP_TOOL_NAME,
    FollowupReview,
)
from pantaray_agents.agents.suggestion_agent.lenses import (
    SUGGESTION_LENS_PROMPT_NAME,
    SUGGESTION_SELECTOR_PROMPT_NAME,
    SampledLens,
    decide_with_lenses,
)
from pantaray_agents.agents.suggestion_agent.make import FINISH_SUGGESTION_TOOL_NAME
from pantaray_agents.agents.suggestion_agent.nudges import PastSuggestions
from pantaray_agents.agents.suggestion_agent.research import (
    FixedSuggestionResearchTools,
    SuggestionMakeTools,
)
from pantaray_agents.conversation.loop import ConversationRequest
from pantaray_agents.local_runtime.tooling.approval_review import (
    ApprovalReviewRequest,
    ApprovalReviewVerdict,
)
from pantaray_agents.local_runtime.tooling.suggestion_research.artifact_patch import (
    SuggestionArtifactPatch,
)
from pantaray_agents.mock.suggestion_research import (
    build_mock_suggestion_research_tools,
)
from pantaray_agents.schema.agent.suggestion import (
    SuggestionAgentRequest,
    SuggestionTodoAppend,
)
from pantaray_agents.utils.prompt_loader import PromptLoader
from pantaray_llm.contracts.action_turn import LlmActionTurnResponse
from pantaray_llm.contracts.conversation import LlmTurnToolResultItem
from pantaray_llm.contracts.tool_use import LlmToolCall

CHOSEN, OTHER = "take_over", "perspective"
POINT = "Pantaray can draft the reply to the venue."
MADE = "I drafted the reply to the venue."
SUBMIT = {
    "has_suggestion": True,
    "interaction_contract": "action_offer",
    "next_step": "Pantaray drafts it.",
    "key_point": POINT,
    "suggestion_summary": "### Target\nThe venue reply",
    "target_context": {"organization_name": None, "project_name": None},
    "candidates": [],
}
WRITE = {
    "changes": [
        {"op": "add", "path": "reply.md", "new_lines": ["Hi"], "trailing_newline": True}
    ]
}


def _finish(
    point: str | None = MADE,
    artifacts: tuple[str, ...] = ("reply.md",),
    contract: str = "action_offer",
):
    return (
        FINISH_SUGGESTION_TOOL_NAME,
        {
            "has_suggestion": point is not None,
            "interaction_contract": None if point is None else contract,
            "key_point": point or "",
            "next_step": "Pantaray sends the reply."
            if point is not None and contract == "action_offer"
            else None,
            "artifacts": list(artifacts),
            "todo_due": None if point is None else TODO_DUE.isoformat(),
            "continues_todo": None,
            "notify": None,
        },
    )


class _Model:
    """Plays each lens run's turns, then the chosen run's make-stage turns."""

    def __init__(self, *, research: list, make: list) -> None:
        self.ids = itertools.count()
        self.turns = {
            (CHOSEN, False): [*research, ("submit_suggestion", SUBMIT)],
            (OTHER, False): [("submit_suggestion", {**SUBMIT, "key_point": "Else."})],
            (CHOSEN, True): make,
        }
        self.requests: dict[tuple[str, bool], list[ConversationRequest]] = {}
        self.calls: list[LlmToolCall] = []

    async def send(self, request: ConversationRequest, _sink: object):
        tools = {t.name for t in request.tools}
        if "select_suggestion" in tools:
            name, arguments = "select_suggestion", {"choices": [1], "reason": "r"}
        else:
            lens = CHOSEN if f"### {CHOSEN}" in str(request.conversation[0]) else OTHER
            key = (lens, FINISH_SUGGESTION_TOOL_NAME in tools)
            self.requests.setdefault(key, []).append(request)
            name, arguments = self.turns[key].pop(0)
        call = LlmToolCall(call_id=f"c{next(self.ids)}", name=name, arguments=arguments)
        self.calls.append(call)
        return ActionTurnReply(
            response=LlmActionTurnResponse(
                mode="action_turn", messages=[], calls=[call]
            ),
            provider_turn=None,
        )


async def _allow(_request: ApprovalReviewRequest) -> ApprovalReviewVerdict:
    return ApprovalReviewVerdict(decision="allow", reason="It prepares the work.")


async def _decide(
    model: _Model,
    folder: Path,
    steps: list[ReactLoopStep],
    review: FollowupReview = _allow,
    *,
    ready_only: bool = False,
):
    loader = PromptLoader()
    lens_config = loader.load_config(SUGGESTION_LENS_PROMPT_NAME)
    lens_config.role_rules = {lens: f"### {lens}" for lens in (CHOSEN, OTHER)}
    folder.mkdir()
    mock = build_mock_suggestion_research_tools(folder.resolve())
    assert mock.make_tools is not None
    # Every make-stage tool refuses, except a real apply_patch into the folder.
    made = (
        *(t for t in mock.make_tools.definitions if t.name != "apply_patch"),
        SuggestionArtifactPatch(folder.resolve()).definition(),
    )
    tools = FixedSuggestionResearchTools(
        mock.definitions, SuggestionMakeTools(made, folder.resolve())
    )

    async def record(step: ReactLoopStep) -> None:
        steps.append(step)

    return await decide_with_lenses(
        user_id="user",
        suggestion_id="sug",
        initial_prompt="shared context",
        system_instruction="rules",
        current_time="now",
        stable_memory_context="",
        recent_suggestions="",
        past=PastSuggestions((), datetime(2026, 10, 24, tzinfo=UTC)),
        lenses=(SampledLens(CHOSEN, 0), SampledLens(OTHER, 0)),
        lens_config=lens_config,
        selector_config=loader.load_config(SUGGESTION_SELECTOR_PROMPT_NAME),
        nudge_config=NUDGE_CONFIG,
        make_config=MAKE_CONFIG,
        research_tools=tools,
        send_turn=model.send,
        record_step=record,
        project_names=(),
        open_todo_ids=frozenset({OPEN_TODO_ID}),
        review=review,
        ready_only=ready_only,
    )


@pytest.mark.asyncio
async def test_ready_make_stage_writes_a_file_without_proposing_todo_work(
    tmp_path: Path,
) -> None:
    name, arguments = _finish(contract="message_only")
    for field in ("todo_due", "continues_todo", "notify"):
        del arguments[field]
    model = _Model(research=[], make=[("apply_patch", WRITE), (name, arguments)])
    folder = tmp_path / "ready"

    decision = await _decide(model, folder, [], ready_only=True)

    assert (folder / "reply.md").read_bytes() == b"Hi\n"
    assert decision.extraction["artifacts"] == ["reply.md"]
    assert decision.extraction["todo_due"] is None
    assert decision.extraction["todo_append"] is None
    assert all(
        SCHEDULE_FOLLOWUP_TOOL_NAME not in {tool.name for tool in turn.tools}
        for turn in model.requests[(CHOSEN, True)]
    )


@pytest.mark.asyncio
async def test_the_selected_run_continues_its_research_to_make_a_file(
    tmp_path: Path,
) -> None:
    # A file it never made is refused before it writes one.
    model = _Model(
        research=[("memory_search", {"query": "venue"})],
        make=[_finish(), ("apply_patch", WRITE), _finish()],
    )
    steps: list[ReactLoopStep] = []

    decision = await _decide(model, tmp_path / "made", steps)

    research_call = model.calls[0]
    answered = {
        item.call_id: item.output
        for item in model.requests[(CHOSEN, True)][0].conversation
        if isinstance(item, LlmTurnToolResultItem)
    }
    # The same conversation: its research, then its submission answered.
    assert research_call.call_id in answered
    assert [o["status"] for o in answered.values()].count("selected") == 1
    assert decision.extraction["artifacts"] == ["reply.md"]
    assert decision.extraction["decided"] == {
        "interaction_contract": "action_offer",
        "key_point": MADE,
        "next_step": "Pantaray sends the reply.",
    }
    assert (tmp_path / "made" / "reply.md").read_text() == "Hi\n"
    # Only the chosen run's make stage could write.
    for key, requests in model.requests.items():
        names = {tool.name for request in requests for tool in request.tools}
        assert ("apply_patch" in names) is (key == (CHOSEN, True))
    # The history reads the lens from the latest llm step with a tool_output.
    recorded = [s for s in steps if s.step_kind == "llm" and s.tool_output]
    latest = max(recorded, key=lambda step: step.step_number)
    assert latest.tool_output == {"selected_lens": CHOSEN}
    assert max(step.step_number for step in steps) > latest.step_number


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("make", "kept"),
    [
        # Nothing made: the decision stands as it was.
        ([_finish(POINT, ())], POINT),
        # Making it showed the premise was wrong: the Suggestion is dropped.
        ([("apply_patch", WRITE), _finish(None, ())], None),
    ],
)
async def test_without_files_the_decision_stands_or_is_dropped(
    tmp_path: Path, make: list, kept: str | None
) -> None:
    decision = await _decide(_Model(research=[], make=make), tmp_path / "made", [])

    decided = decision.extraction["decided"]
    assert (decided and decided["key_point"]) == kept
    assert decision.extraction["artifacts"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("due", [None, "2000-01-01"])
async def test_a_due_date_missing_or_before_today_is_sent_back(
    tmp_path: Path, due: str | None
) -> None:
    name, arguments = _finish(POINT, ())
    model = _Model(
        research=[], make=[(name, {**arguments, "todo_due": due}), _finish(POINT, ())]
    )

    decision = await _decide(model, tmp_path / "made", [])

    assert len(model.requests[(CHOSEN, True)]) == 2
    assert decision.extraction["todo_due"] == TODO_DUE


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change", [{"interaction_contract": "message_only"}, {"next_step": " "}]
)
async def test_a_new_goal_without_pantarays_next_step_is_sent_back(
    tmp_path: Path, change: dict[str, object]
) -> None:
    # Advice the user carries out alone, or an offer with nothing for Pantaray
    # to do on a yes, does not go on the list as a goal.
    name, arguments = _finish(POINT, ())
    model = _Model(
        research=[], make=[(name, {**arguments, **change}), _finish(POINT, ())]
    )

    decision = await _decide(model, tmp_path / "made", [])

    assert len(model.requests[(CHOSEN, True)]) == 2
    decided = decision.extraction["decided"]
    assert decided is not None
    assert (decided["interaction_contract"], decided["next_step"]) == (
        "action_offer",
        "Pantaray sends the reply.",
    )


@pytest.mark.asyncio
async def test_a_suggestion_continuing_an_open_todo_is_added_to_it(
    tmp_path: Path,
) -> None:
    # An id that is not an open TODO's is sent back rather than saved and lost.
    # A new fact for a goal already listed needs no next step of its own.
    name, arguments = _finish(POINT, (), contract="message_only")
    continuing = {**arguments, "todo_due": None, "notify": False}
    model = _Model(
        research=[],
        make=[
            (name, {**continuing, "continues_todo": "not-a-todo"}),
            (name, {**continuing, "continues_todo": OPEN_TODO_ID}),
        ],
    )

    decision = await _decide(model, tmp_path / "made", [])

    assert len(model.requests[(CHOSEN, True)]) == 2
    assert decision.extraction["todo_due"] is None
    assert decision.extraction["todo_append"] == SuggestionTodoAppend(
        todo_id=OPEN_TODO_ID, notify=False
    )
    # A new fact for a listed goal is kept as it is, with no next step asked.
    assert decision.extraction["interaction_contract"] == "message_only"


@pytest.mark.asyncio
async def test_the_files_made_reach_the_agent_response(
    suggestion_agent, mock_llm_client, tmp_path: Path
) -> None:
    serve_lens_runs(mock_llm_client, SUBMIT, writer_call("Hi"))
    name, arguments = _finish()
    mock_llm_client.queued_responses[-2] = {"tool_id": name, "args": arguments}
    # The fixture's artifact folder, as the make stage left it.
    (tmp_path / "artifacts").mkdir()
    (tmp_path / "artifacts" / "reply.md").write_text("Hi\n")

    response = await suggestion_agent.process(
        SuggestionAgentRequest(
            suggestion_id="sug-made",
            user_id="user-test",
            short_term_insight="Replying to the venue.",
            reconsideration_reason="The venue asked for a date.",
        )
    )

    assert response.interaction_contract == "action_offer"
    assert response.artifacts == ["reply.md"]


@pytest.mark.asyncio
async def test_a_suggestion_added_to_an_open_todo_writes_no_todo_line(
    suggestion_agent,
    mock_llm_client,
) -> None:
    # Asking for a TODO line would make a second TODO for the same work.
    suggestion_agent.stable_memory = replace(
        suggestion_agent.stable_memory,
        open_todos=SuggestionOpenTodos(
            items=(
                SuggestionOpenTodo(
                    OPEN_TODO_ID, "Reply to the venue", None, None, "waiting"
                ),
            )
        ),
    )
    serve_lens_runs(
        mock_llm_client,
        SUBMIT,
        {"tool_id": "write_suggestion", "args": {"message": "The venue moved it."}},
    )
    name, arguments = _finish(POINT, ())
    mock_llm_client.queued_responses[-2] = {
        "tool_id": name,
        "args": {
            **arguments,
            "todo_due": None,
            "continues_todo": OPEN_TODO_ID,
            "notify": True,
        },
    }

    response = await suggestion_agent.process(
        SuggestionAgentRequest(
            suggestion_id="sug-added",
            user_id="user-test",
            short_term_insight="Replying to the venue.",
            reconsideration_reason="The venue moved the date.",
        )
    )

    assert response.answer == "The venue moved it."
    assert response.todo == SuggestionTodoAppend(todo_id=OPEN_TODO_ID, notify=True)


def _followup(at: str, message: str) -> tuple[str, dict[str, object]]:
    return (
        SCHEDULE_FOLLOWUP_TOOL_NAME,
        {"trigger": {"kind": "at", "at": at}, "until": None, "message": message},
    )


@pytest.mark.asyncio
async def test_follow_ups_the_review_allows_go_with_the_new_goal(
    tmp_path: Path,
) -> None:
    # Catches a follow-up set up without the review, one the review stopped
    # kept anyway, the review told the user asked for it, a follow-up that
    # cannot run accepted, or the same follow-up set up twice.
    model = _Model(
        research=[],
        make=[
            _followup("2000-01-01T09:00:00+09:00", "Draft the agenda."),
            _followup("2999-01-07T09:00:00+09:00", "Draft the agenda."),
            _followup("2999-01-07T09:00:00+09:00", "Draft the agenda."),
            _followup("2999-01-08T09:00:00+09:00", "Send the agenda to everyone."),
            _finish(artifacts=()),
        ],
    )
    reviewed: list[ApprovalReviewRequest] = []

    async def review(request: ApprovalReviewRequest) -> ApprovalReviewVerdict:
        reviewed.append(request)
        sends = "Send" in str(request.operation)
        return ApprovalReviewVerdict(
            decision="ask_user" if sends else "allow",
            reason="It would send mail." if sends else "It prepares the work.",
        )

    decision = await _decide(model, tmp_path / "made", [], review)

    answers = [
        item.output
        for item in model.requests[(CHOSEN, True)][-1].conversation
        if isinstance(item, LlmTurnToolResultItem)
    ][-4:]
    assert answers[0]["error_code"] == "INVALID_FOLLOWUP"
    assert [answer.get("status") for answer in answers[1:]] == [
        "scheduled",
        "already_scheduled",
        "not_scheduled",
    ]
    assert answers[3]["reason"] == "It would send mail."
    # The user has said nothing: the Suggestion stands in for their words.
    assert [request.conversation for request in reviewed] == [(), ()]
    not_by_user = reviewed[0].request_text_not_by_user
    assert not_by_user is not None and not_by_user.source == "suggestion"
    assert POINT in not_by_user.text
    (kept,) = decision.extraction["followups"]
    assert (kept.message, kept.until) == ("Draft the agenda.", None)
    assert kept.trigger_json == '{"at": "2999-01-07T00:00:00Z"}'
    assert kept.first_run is not None
