"""Pure runtime-state reset for a durable follow-up USER turn."""

from __future__ import annotations

import copy
from collections.abc import MutableMapping
from typing import cast

from pantaray_agents.agents.action_agent.runtime.handlers.nodes import common
from pantaray_agents.agents.action_agent.runtime.state import ActionAgentState


def reset_state_for_new_user_turn(
    state: ActionAgentState,
    *,
    started_at: str,
) -> ActionAgentState:
    """Return a reset continuation state without projecting the durable USER."""

    reset = copy.deepcopy(state)
    if reset.get("next_action") is not None:
        _release_pending_call_slots(reset)
    reset["phase"] = "init"
    reset["status"] = "processing"
    reset["started_at"] = started_at
    reset["updated_at"] = started_at
    reset["next_action"] = None
    reset["final_output"] = None
    reset["errors"] = []
    reset["chunks_sent"] = 0
    # The step budget (max_steps / max_tool_steps) bounds one run, so each USER turn
    # spends its own; carrying the counts over would end every turn after the budget
    # is spent the moment it opens.
    reset["llm_steps_taken"] = 0
    reset["tool_steps_taken"] = 0
    reset["steps_taken"] = 0
    reset["run_authority"] = "authoritative"
    reset["skip_persist"] = False
    reset["superseded_reason"] = None
    reset["superseded_at"] = None
    mutable_state = cast(MutableMapping[str, object], reset)
    for field_name in (
        "pending_approval_request",
        "current_approval_blockers",
        "supervisor_pending_final_answer",
        "supervisor_memory_draft",
        "manifest_id",
        "execution_session_id",
        "execution_network_policy",
        "action_temp_dir",
        "app_runtime_python",
        "read_access_scope",
        "cancel_check_consecutive_failures",
        "cancel_check_first_failure_at",
        "cancel_check_last_failure_at",
    ):
        mutable_state.pop(field_name, None)
    reset["goal_conversations"] = {}
    return reset


def _release_pending_call_slots(state: ActionAgentState) -> None:
    """Take back what the dropped calls reserved: their step and local numbers.

    A pending call holds the step number its THINK (or approval-pause row) already
    occupies, and the batch reserved local numbers for all its calls up front.
    Only the retained rows are durable, so the next USER follows them.
    """

    history = common.get_history_for_scope(state, common.SUPERVISOR_SCOPE_HANDLE)
    if any(entry["step_number"] == state["step"] for entry in history):
        state["step"] += 1
    durable_locals = [
        common.parse_short_step_id(ref).local_step_number
        for entry in history
        if (ref := entry.get("short_step_id"))
    ]
    if durable_locals:
        state["context"]["local_step_counters"][common.SUPERVISOR_SCOPE_HANDLE] = max(
            durable_locals
        )


__all__ = ["reset_state_for_new_user_turn"]
