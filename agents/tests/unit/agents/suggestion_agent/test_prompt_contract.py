"""Validate prompt rendering and examples against the runtime contracts."""

import json
import re
from datetime import date
from unittest.mock import patch

import pytest

from pantaray_agents import todo_ux_feature
from pantaray_agents.agents.insight_agent.todo_completion import (
    PROPOSAL_START_MAX_CHARS,
)
from pantaray_agents.agents.suggestion_agent import SuggestionAgent
from pantaray_agents.agents.suggestion_agent.agent import (
    SUGGESTION_INITIAL_PROMPT_MAX_CHARS,
)
from pantaray_agents.agents.suggestion_agent.context_types import (
    SuggestionFetchedContext,
    SuggestionOpenTodo,
    SuggestionOpenTodos,
    SuggestionStableMemoryContext,
)
from pantaray_agents.agents.suggestion_agent.make import (
    SUGGESTION_MAKE_PROMPT_NAME,
    make_instruction,
)
from pantaray_agents.agents.suggestion_agent.output import parse_suggestion_output
from pantaray_agents.agents.suggestion_agent.writer import (
    SUGGESTION_WRITER_PROMPT_NAME,
    build_writer_request,
)
from pantaray_agents.mock.mock_agent_repository import MockSuggestionAgentRepository
from pantaray_agents.mock.mock_llm_client import MockLLMClient
from pantaray_agents.mock.suggestion_research import (
    build_mock_suggestion_research_tools,
)
from pantaray_agents.schema.agent.suggestion import SuggestionFollowup
from pantaray_agents.utils.prompt_loader import PromptLoader


@pytest.mark.parametrize(("language", "label"), [("ja", "Japanese"), ("en", "English")])
def test_real_prompt_renders_context_and_answer_language(
    mock_repository: MockSuggestionAgentRepository,
    mock_llm_client: MockLLMClient,
    language: str,
    label: str,
) -> None:
    config = PromptLoader().load_config("suggestion/suggestion")
    with patch(
        "pantaray_agents.agents.core.base.prompt_loader.load_config",
        return_value=config,
    ):
        agent = SuggestionAgent(
            config={"llm_client": mock_llm_client},
            repository=mock_repository,
            research_tools=build_mock_suggestion_research_tools(),
            stable_memory=SuggestionStableMemoryContext(
                prompt="stable-memory-evidence",
                has_facts=True,
                has_insights=True,
                open_todos=SuggestionOpenTodos(
                    (
                        SuggestionOpenTodo(
                            "t1", "open-todo-evidence", None, None, "partial"
                        ),
                    )
                ),
            ),
        )

    context: SuggestionFetchedContext = {
        "short_term_insight": "current-work-evidence",
        "reconsideration_reason": "reconsideration-hypothesis",
        "stable_memory_context": "stable-memory-evidence",
        "action_agent_capabilities": "action-capability-limits",
        "recent_suggestions": "suggestions-with-user-responses",
        "recent_activity_descriptions": "observed-activity-evidence",
        "context_density_signal": "context-availability-signal",
        "workspace_context_prompt": "registered-workspace-context",
    }
    agent._current_language = language  # noqa: SLF001
    rendered = agent._build_prompt(context)  # noqa: SLF001
    instruction = agent._system_instruction_for_request()  # noqa: SLF001

    for value in (
        *context.values(),
        "## Open TODOs\n",
        "- open-todo-evidence (id t1; no project; partly done)\n",
    ):
        assert value in rendered
    assert f"the suggestion itself in {label}," in instruction
    assert "{answer_language}" not in instruction


@pytest.mark.parametrize("enabled", [True, False])
def test_the_judge_reads_the_open_todos_only_while_the_todo_list_is_on(
    mock_repository: MockSuggestionAgentRepository,
    mock_llm_client: MockLLMClient,
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
) -> None:
    monkeypatch.setattr(todo_ux_feature, "TODO_UX_ENABLED", enabled)
    config = PromptLoader().load_config("suggestion/suggestion")
    with patch(
        "pantaray_agents.agents.core.base.prompt_loader.load_config",
        return_value=config,
    ):
        agent = SuggestionAgent(
            config={"llm_client": mock_llm_client},
            repository=mock_repository,
            research_tools=build_mock_suggestion_research_tools(),
            stable_memory=SuggestionStableMemoryContext(
                prompt="stable-memory-evidence",
                has_facts=True,
                has_insights=True,
                open_todos=SuggestionOpenTodos(
                    (
                        SuggestionOpenTodo(
                            "t1", "open-todo-evidence", None, None, "partial"
                        ),
                    )
                ),
            ),
        )
    context: SuggestionFetchedContext = {
        "short_term_insight": "current-work-evidence",
        "reconsideration_reason": "reconsideration-hypothesis",
        "stable_memory_context": "stable-memory-evidence",
        "action_agent_capabilities": "action-capability-limits",
        "recent_suggestions": "suggestions-with-user-responses",
        "recent_activity_descriptions": "observed-activity-evidence",
        "context_density_signal": "context-availability-signal",
        "workspace_context_prompt": "registered-workspace-context",
    }
    agent._current_language = "en"  # noqa: SLF001

    rendered = agent._build_prompt(context)  # noqa: SLF001
    instruction = agent._system_instruction_for_request()  # noqa: SLF001

    section = (
        "## Open TODOs\n"
        "The user's TODO list: every TODO still open, with each one's id, project,\n"
        "due date and state.\n"
        "- open-todo-evidence (id t1; no project; partly done)\n\n"
    )
    rule = (
        PromptLoader()
        .load_config("suggestion/suggestion")
        .role_rules["open_todos_rule"]
        + "\n"
    )
    # Off, both read as they did before the TODO list, line for line.
    assert (
        "current-work-evidence\n\n"
        + (section if enabled else "")
        + "## Why reconsider now\n"
    ) in rendered
    assert (
        "do not offer to do it.\n"
        + (rule if enabled else "")
        + "\n## Evidence rules for facts\n"
    ) in instruction
    assert "open_todos" not in rendered + instruction


def test_open_todos_take_only_the_room_the_other_sections_leave(
    mock_repository: MockSuggestionAgentRepository,
    mock_llm_client: MockLLMClient,
) -> None:
    todos = tuple(
        SuggestionOpenTodo(
            f"t{index}", f"todo-{index:02d} " + "t" * 490, None, None, "not_started"
        )
        for index in range(50)
    )
    config = PromptLoader().load_config("suggestion/suggestion")
    with patch(
        "pantaray_agents.agents.core.base.prompt_loader.load_config",
        return_value=config,
    ):
        agent = SuggestionAgent(
            config={"llm_client": mock_llm_client},
            repository=mock_repository,
            research_tools=build_mock_suggestion_research_tools(),
            stable_memory=SuggestionStableMemoryContext(
                prompt="m" * 5_000,
                has_facts=True,
                has_insights=True,
                open_todos=SuggestionOpenTodos(todos, omitted=3),
            ),
        )
    context: SuggestionFetchedContext = {
        # Large enough that the other sections leave the TODOs less than all.
        "short_term_insight": "i" * 66_000,
        "reconsideration_reason": "reason",
        "stable_memory_context": "m" * 5_000,
        "action_agent_capabilities": "capabilities",
        # Near the recent suggestions' 30,000-character bound.
        "recent_suggestions": "h" * 29_000,
        "recent_activity_descriptions": "activities",
        "context_density_signal": "context_density: high",
        "workspace_context_prompt": "workspace",
    }
    agent._current_language = "en"  # noqa: SLF001

    rendered = agent._build_prompt(context)  # noqa: SLF001

    assert len(rendered) <= SUGGESTION_INITIAL_PROMPT_MAX_CHARS
    shown = re.findall(r"^- todo-(\d\d) ", rendered, re.M)
    # The newest TODOs stay, the oldest go, and the note counts every one left out.
    assert shown and shown[-1] == "49" and shown[0] != "00"
    assert f"[{3 + int(shown[0])} older open TODOs not shown]" in rendered


@pytest.mark.parametrize("label", ["Japanese", "English"])
def test_real_writer_prompt_renders_only_the_decided_content(label: str) -> None:
    request = build_writer_request(
        PromptLoader().load_config(SUGGESTION_WRITER_PROMPT_NAME),
        {
            "interaction_contract": "action_offer",
            "key_point": "decided-point",
            "next_step": "decided-step",
        },
        goal="decided-goal",
        answer_language=label,
        todo_due=date(2026, 12, 4),
        followups=(
            SuggestionFollowup(
                trigger_json='{"at": "2026-12-03T00:00:00Z"}',
                until=None,
                message="decided-followup",
                first_run="decided-first-run",
            ),
        ),
    )

    assert f"natural {label}" in request.system
    assert "{" not in request.system.replace('{"at"', "") + request.prompt.replace(
        '{"at"', ""
    )
    for value in (
        "offer",
        "decided-goal",
        "decided-step",
        "decided-point",
        "decided-followup",
        "decided-first-run",
    ):
        assert value in request.prompt
    # One line for each follow-up, which the user reads after the message.
    lines = request.tool.parameters["properties"]["followup_lines"]
    assert (lines["minItems"], lines["maxItems"]) == (1, 1)


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("contract", ["action_offer", "message_only"])
def test_the_writer_is_asked_for_a_todo_only_while_the_todo_list_is_on(
    enabled: bool, contract: str
) -> None:
    # The make stage gives the TODO's due date only while the TODO list is on.
    request = build_writer_request(
        PromptLoader().load_config(SUGGESTION_WRITER_PROMPT_NAME),
        {
            "interaction_contract": contract,
            "key_point": "decided-point",
            "next_step": "decided-step" if contract == "action_offer" else None,
        },
        goal="decided-goal",
        answer_language="Japanese",
        todo_due=date(2026, 12, 4) if enabled else None,
        followups=(),
    )

    fields = set(request.tool.parameters["properties"])
    if enabled:
        assert "todo" in fields
        assert "TODO line" in request.system
    else:
        # Off, the writer is asked for the message alone, as before the TODO list.
        assert fields == {"message"}
        assert "TODO" not in request.system
        assert request.system.endswith(
            "Then call `write_suggestion` once with the message."
        )


def test_prompt_examples_are_accepted_by_the_suggestion_parser(
    suggestion_agent: SuggestionAgent,
) -> None:
    config = PromptLoader().load_config("suggestion/suggestion")
    examples = re.findall(
        r"```json\s*(.*?)\s*```", config.system_instruction or "", re.S
    )
    assert examples
    for example in examples:
        payload = json.loads(example)
        parsed = parse_suggestion_output(raw_text=example, parsed_output=None)
        assert parsed["has_suggestion"] == payload["has_suggestion"]
        assert parsed["interaction_contract"] == payload["interaction_contract"]


@pytest.mark.parametrize("enabled", [True, False])
def test_the_make_stage_is_asked_for_a_due_date_only_while_the_todo_list_is_on(
    enabled: bool,
) -> None:
    instruction = make_instruction(
        PromptLoader().load_config(SUGGESTION_MAKE_PROMPT_NAME), with_todo=enabled
    )

    assert "{" not in instruction
    assert ("`todo_due`" in instruction) is enabled


def test_the_example_goal_fits_in_what_the_completion_judge_reads() -> None:
    # The judge reads only the start of a Suggestion's summary, where the
    # Target states the goal it checks a TODO against.
    config = PromptLoader().load_config("suggestion/suggestion")
    for example in re.findall(
        r"```json\s*(.*?)\s*```", config.system_instruction or "", re.S
    ):
        summary = json.loads(example)["suggestion_summary"]
        target = summary.split("\n### ", 1)[0]
        assert len(target) <= PROPOSAL_START_MAX_CHARS
