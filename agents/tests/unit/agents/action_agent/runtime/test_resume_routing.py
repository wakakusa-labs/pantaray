from __future__ import annotations

import pytest

from pantaray_agents.agents.action_agent.runtime.conversation_service import (
    start_goal_worker_turn,
)
from pantaray_agents.agents.action_agent.runtime.models.conversation import (
    GoalConversationStateModel,
)
from pantaray_agents.agents.action_agent.runtime.state import (
    ActionAgentState,
    ActionPhase,
    build_next_action,
    build_pending_approval_request,
    build_tool_call,
    create_initial_state,
)
from pantaray_agents.application.action.resume_routing import (
    graph_route_from_resume_state,
)


def _running_worker_state() -> ActionAgentState:
    state = create_initial_state(
        user_id="user-1",
        suggestion_id="suggestion-1",
        action_id="action-1",
        started_at="2026-07-18T00:00:00Z",
        max_steps=20,
        max_tool_steps=20,
        token_budget=None,
    )
    state["context"]["use_goal_workers"] = True
    state["goal_conversations"] = {
        "G1": start_goal_worker_turn(
            GoalConversationStateModel(goal_id="G1"),
            generation=1,
            started_at="2026-07-18T00:00:01Z",
            targeted=False,
        )
    }
    return state


@pytest.mark.parametrize("phase", ("planning", "executing"))
@pytest.mark.parametrize(
    ("run_authority", "skip_persist"),
    (("superseded", False), ("authoritative", True)),
)
def test_non_authoritative_resume_finalizes_before_pending_work(
    phase: ActionPhase,
    run_authority: str,
    skip_persist: bool,
) -> None:
    state = _running_worker_state()
    state["phase"] = phase
    state["run_authority"] = run_authority
    state["skip_persist"] = skip_persist
    state["pending_approval_request"] = build_pending_approval_request(
        owner="supervisor",
        tool_id="memory_search",
        args={"query": "must not execute"},
        approval_session_id="approval-1",
        tool_request_id="request-1",
        requested_at="2026-07-18T00:00:02Z",
        intent_class="process_exec_local",
        command_summary={"query": "must not execute"},
    )
    state["next_action"] = build_next_action(
        tool=build_tool_call(
            tool_id="memory_search",
            args={"query": "must not execute"},
        ),
        decided_at="2026-07-18T00:00:02Z",
    )

    assert graph_route_from_resume_state(state) == "finalize"
