"""Recover a legacy parallel checkpoint from its complete durable tool batch."""

from __future__ import annotations

import json
import sqlite3
from typing import cast

from pydantic import ValidationError

from pantaray_agents.agents.action_agent.runtime.checkpoint import (
    RUNTIME_STATE_CHECKPOINT_VERSION,
    build_runtime_state_checkpoint,
    restore_runtime_state_checkpoint,
)
from pantaray_agents.agents.action_agent.runtime.handlers.nodes.act.builders import (
    _build_tool_history_entry,
)
from pantaray_agents.agents.action_agent.runtime.handlers.nodes.act.helpers import (
    _apply_tool_result_state,
)
from pantaray_agents.agents.action_agent.runtime.handlers.nodes.common import (
    SUPERVISOR_SCOPE_HANDLE,
    append_history_entry,
    build_short_step_id,
    get_history_for_scope,
)
from pantaray_agents.agents.action_agent.runtime.handlers.tool_runtime.outcome_line import (
    build_outcome_line,
)
from pantaray_agents.agents.action_agent.runtime.models.failure import (
    ResumeFailureException,
)
from pantaray_agents.agents.action_agent.runtime.models.tool_call import (
    PendingToolCallModel,
)
from pantaray_agents.agents.action_agent.runtime.state import (
    ActionAgentState,
    HistoryEntry,
    build_tool_call,
)
from pantaray_agents.agents.action_agent.tools import TOOL_CONCURRENCY, split_step_note
from pantaray_agents.agents.action_agent.tools.base import ToolPolicyValidationError
from pantaray_agents.conversation.tool_batch import plan_tool_batch
from pantaray_agents.local_runtime.tooling.invocation_audit import BROKERED_TOOL_IDS
from pantaray_agents.local_runtime.tooling.tool_result_finalization import (
    FinalizedToolOutput,
)
from pantaray_agents.schema.action_tool_call import ActionToolCallOrigin
from pantaray_agents.schema.agent.action import StepType
from pantaray_agents.schema.agent.base import JSONValue
from pantaray_agents.schema.tool_result import FormalToolStepOutput
from pantaray_llm.contracts.action_turn import LlmActionTurnResponse


def recover_legacy_parallel_checkpoint_in_connection(
    connection: sqlite3.Connection,
    *,
    user_id: str,
    action_id: str,
    host: sqlite3.Row,
    checkpoint: object,
) -> dict[str, JSONValue] | None:
    """Return a repaired read copy when the lost progress is provable.

    The legacy retention rule could keep the checkpoint on the last reserved
    tool row before all siblings had completed. Their final rows survive.
    """
    version = host["runtime_state_checkpoint_version"]
    if (
        version != RUNTIME_STATE_CHECKPOINT_VERSION
        or not isinstance(checkpoint, dict)
        or type(cursor := checkpoint.get("step")) is not int
        or cursor > host["step_number"]
        or checkpoint.get("phase") != "executing"
        or checkpoint.get("status") != "processing"
        or checkpoint.get("next_action") is not None
        or checkpoint.get("pending_approval_request") is not None
        or checkpoint.get("current_approval_blockers")
    ):
        return None

    think = connection.execute(
        """SELECT step.step_id, step.step_number, step.local_step_number,
                  step.llm_response_text, action.suggestion_id
        FROM agent_action_steps AS host
        JOIN agent_action_steps AS step ON step.step_id = host.llm_step_id
          AND step.action_id = host.action_id AND step.user_id = host.user_id
        JOIN agent_actions AS action ON action.user_id = host.user_id
          AND action.action_id = host.action_id
        WHERE host.user_id = ? AND host.action_id = ? AND host.step_id = ?
          AND host.goal_handle = 'S' AND host.step_type = 'tool_execution'
          AND step.goal_handle = 'S' AND step.step_type = 'llm_output'
          AND step.step_name = 'supervisor_think' AND step.status = 'success'""",
        (user_id, action_id, host["step_id"]),
    ).fetchone()
    if think is None or think["local_step_number"] is None:
        return None

    think_id = think["step_id"]
    try:
        calls = _parallel_calls(think_id, think["llm_response_text"])
        if not calls or host["step_number"] != think["step_number"] + len(calls) - 1:
            return None
        state = restore_runtime_state_checkpoint(
            cast(dict[str, JSONValue], checkpoint),
            expected_action_id=action_id,
            expected_suggestion_id=think["suggestion_id"],
            expected_user_id=user_id,
        )
        rows = connection.execute(
            """SELECT step_id, step_number, local_step_number, short_step_id, step_name,
                      call_id, tool_args, tool_output, started_at, completed_at, status
            FROM agent_action_steps
            WHERE user_id = ? AND action_id = ? AND goal_handle = 'S'
              AND step_type = 'tool_execution' AND llm_step_id = ?
            ORDER BY step_number""",
            (user_id, action_id, think_id),
        ).fetchall()
        missing = _missing_history(
            state,
            host=host,
            think=think,
            calls=calls,
            rows=rows,
        )
        if not missing:
            return None
        for entry in sorted(missing, key=lambda result: result["completed_at"]):
            append_history_entry(
                state, scope_handle=SUPERVISOR_SCOPE_HANDLE, entry=entry
            )
            _apply_tool_result_state(
                state, completed_at=entry["completed_at"], reset_validation_streak=True
            )
        # Restore omits unset optional fields that the checkpoint builder reads.
        state.setdefault("final_output", None)
        state.setdefault("superseded_reason", None)
        state.setdefault("superseded_at", None)
        return build_runtime_state_checkpoint(state)
    except (
        ResumeFailureException,
        ValidationError,
        ToolPolicyValidationError,
        json.JSONDecodeError,
    ):
        # The canonical resume path validates and reports the original state
        # when it does not contain enough evidence for this repair.
        return None


def _parallel_calls(
    think_id: str, response_json: str | None
) -> tuple[PendingToolCallModel, ...]:
    if response_json is None:
        return ()
    response = LlmActionTurnResponse.model_validate_json(response_json)
    calls: list[PendingToolCallModel] = []
    for call in response.calls:
        note, args = split_step_note(call.arguments)
        calls.append(
            PendingToolCallModel(
                call=build_tool_call(tool_id=call.name.strip(), args=args),
                step_note=note,
                origin=ActionToolCallOrigin(llm_step_id=think_id, call_id=call.call_id),
            )
        )
    if len({call.origin.call_id for call in calls}) != len(calls):
        return ()
    plan = plan_tool_batch(
        calls,
        concurrency=TOOL_CONCURRENCY,
        max_parallel=len(calls),
        remaining_tool_steps=len(calls),
    )
    return (
        plan.calls if plan.mode == "parallel" and len(plan.calls) == len(calls) else ()
    )


def _missing_history(
    state: ActionAgentState,
    *,
    host: sqlite3.Row,
    think: sqlite3.Row,
    calls: tuple[PendingToolCallModel, ...],
    rows: list[sqlite3.Row],
) -> list[HistoryEntry]:
    start, local_start = think["step_number"], think["local_step_number"]
    scope = SUPERVISOR_SCOPE_HANDLE
    local_counters = state["context"].get("local_step_counters")
    if (
        len(rows) != len(calls)
        or rows[-1]["step_id"] != host["step_id"]
        or not isinstance(local_counters, dict)
        or local_counters.get(scope) != local_start + len(calls) - 1
    ):
        return []
    latest = [
        entry
        for entry in get_history_for_scope(state, scope)
        if entry["step_number"] >= start
    ]
    if not latest or (
        latest[0]["step_id"],
        latest[0]["step_type"],
        latest[0]["step_number"],
        latest[0].get("short_step_id"),
        latest[0]["phase"],
    ) != (
        think["step_id"],
        StepType.LLM_OUTPUT,
        start,
        build_short_step_id(scope, local_start, StepType.LLM_OUTPUT),
        "executing",
    ):
        return []
    present = {entry["step_id"]: entry for entry in latest[1:]}
    if (
        len(present) != len(latest) - 1
        or len(present) != state["step"] - start
        or host["step_id"] not in present
        or not present.keys() <= {row["step_id"] for row in rows}
    ):
        return []

    missing: list[HistoryEntry] = []
    for index, (row, call) in enumerate(zip(rows, calls, strict=True)):
        short_id = build_short_step_id(
            scope, local_start + index, StepType.TOOL_EXECUTION
        )
        if (
            row["call_id"],
            row["step_number"],
            row["local_step_number"],
            row["short_step_id"],
            row["step_name"],
            row["status"],
        ) != (
            call.origin.call_id,
            start + index,
            local_start + index,
            short_id,
            f"tool::{call.tool_id}",
            "success",
        ):
            return []
        existing = present.get(row["step_id"])
        if existing is not None:
            if (
                existing["step_type"],
                existing["step_number"],
                existing.get("short_step_id"),
                existing.get("llm_step_id"),
                existing.get("call_id"),
                existing["tool_id"],
                existing["phase"],
            ) != (
                StepType.TOOL_EXECUTION,
                start + index,
                short_id,
                call.origin.llm_step_id,
                call.origin.call_id,
                call.tool_id,
                "executing",
            ):
                return []
            continue
        recovered = _stored_tool_history(row, call)
        if recovered is None:
            return []
        missing.append(recovered)
    return missing


def _stored_tool_history(
    row: sqlite3.Row, call: PendingToolCallModel
) -> HistoryEntry | None:
    # A missing broker result can carry attachments or repo instructions that
    # its formal output does not preserve.
    if (
        call.tool_id in BROKERED_TOOL_IDS
        or row["tool_args"] is None
        or row["tool_output"] is None
        or not row["started_at"]
        or not row["completed_at"]
    ):
        return None
    if json.loads(row["tool_args"]) != {
        "tool_id": call.tool_id,
        "args": call.call.args,
    }:
        return None
    stored = FormalToolStepOutput.model_validate_json(row["tool_output"])
    if stored.status != "success":
        return None
    output = FinalizedToolOutput(
        output=stored.output,
        storage_kind=stored.output_storage_kind,
        owner_kind=stored.output_owner_kind,
        search_text=None,
        stdout_text=None,
        stderr_text=None,
    )
    return _build_tool_history_entry(
        step_id=row["step_id"],
        step_number=row["step_number"],
        phase="executing",
        summary=call.step_note,
        tool_id=call.tool_id,
        started_at=row["started_at"],
        completed_at=row["completed_at"],
        result_line=build_outcome_line(call.tool_id, output, status="ok"),
        args=dict(call.call.args),
        output=stored.output,
        short_step_id=row["short_step_id"],
        origin=call.origin,
    )
