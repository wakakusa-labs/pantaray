from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest
from tests.unit.agents.action_agent.fixtures import (
    base_state,
    create_state_token_sink,
    install_local_runtime_tool_context,
)
from tests.unit.local_runtime.action_seed import insert_agent_action

from pantaray_agents.agents.action_agent import ActionAgent
from pantaray_agents.agents.action_agent.runtime.handlers.tool_runtime import run_tool
from pantaray_agents.agents.action_agent.runtime.handlers.tool_runtime.outcome_line import (
    build_outcome_line,
)
from pantaray_agents.agents.action_agent.runtime.handlers.tools import (
    ToolValidationError,
    _run_history_fetch,
)
from pantaray_agents.agents.action_agent.tools import HISTORY_FETCH_TOOL, READ_TOOL
from pantaray_agents.local_runtime.agent_state import LocalActionRepository
from pantaray_agents.local_runtime.tooling.tool_result_storage import (
    ACTION_TOOL_RESULT_INLINE_CHARACTER_LIMIT,
    store_tool_result,
)
from pantaray_agents.schema.agent.action import StepType
from pantaray_agents.schema.agent.action_history import HISTORY_FETCH_MAX_REFS
from pantaray_agents.schema.agent.base import JSONValue, StepStatusType
from pantaray_agents.schema.repositories.repository import DBRow, RepositoryResult
from pantaray_agents.schema.tool_result import serialize_json_tool_output
from pantaray_agents.utils.trace_context import TraceContextManager


@pytest.mark.asyncio
@pytest.mark.usefixtures("tokyo_local_zone")
async def test_history_fetch_returns_mixed_steps_in_requested_order_without_uuid(
    action_agent: ActionAgent,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_get_action_steps_by_short_step_ids(
        *, user_id: str, action_id: str, short_step_ids: tuple[str, ...]
    ) -> RepositoryResult[list[DBRow]]:
        assert user_id
        assert action_id
        assert short_step_ids == ("S-1-USER", "S-2-THINK", "G1-3-TOOL")
        return RepositoryResult(
            data=[
                _row("G1-3-TOOL", 3, "tool_execution", tool_output={"ok": True}),
                _row("S-1-USER", 1, "user_request", user_request_text="request"),
                _row("S-2-THINK", 2, "llm_output", thinking="reasoning"),
            ]
        )

    monkeypatch.setattr(
        action_agent.repository,
        "get_action_steps_by_short_step_ids",
        fake_get_action_steps_by_short_step_ids,
    )
    result = await _run_history_fetch(
        action_agent,
        step_id="internal-fetch-step",
        tool_def=HISTORY_FETCH_TOOL,
        args={"refs": ["S-1-USER", "S-2-THINK", "G1-3-TOOL"]},
        state=base_state(action_agent),
    )

    assert result.output["next_cursor"] is None
    steps = json.loads(result.output["content"])["steps"]
    assert [step["short_step_id"] for step in steps] == [
        "S-1-USER",
        "S-2-THINK",
        "G1-3-TOOL",
    ]
    assert steps[0]["user_request_text"] == "request"
    assert steps[1]["thinking"] == "reasoning"
    assert steps[2]["tool_output"] == {"ok": True}
    assert all("step_id" not in step for step in steps)
    assert all("action_id" not in step for step in steps)
    assert all("runtime_state_checkpoint" not in step for step in steps)
    # Stored UTC; the model reads the user's wall clock.
    assert steps[0]["started_at"] == "2026-09-27T06:50+09:00"
    assert steps[0]["completed_at"] == "2026-09-27T06:51+09:00"


@pytest.mark.asyncio
async def test_history_fetch_fails_closed_when_any_ref_is_missing(
    action_agent: ActionAgent,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_get_action_steps_by_short_step_ids(
        *, user_id: str, action_id: str, short_step_ids: tuple[str, ...]
    ) -> RepositoryResult[list[DBRow]]:
        assert user_id
        assert action_id
        assert short_step_ids
        return RepositoryResult(data=[_row("S-1-USER", 1, "user_request")])

    monkeypatch.setattr(
        action_agent.repository,
        "get_action_steps_by_short_step_ids",
        fake_get_action_steps_by_short_step_ids,
    )

    with pytest.raises(ToolValidationError) as exc_info:
        await _run_history_fetch(
            action_agent,
            step_id="internal-fetch-step",
            tool_def=HISTORY_FETCH_TOOL,
            args={"refs": ["S-1-USER", "S-2-THINK", "S-3-TOOL"]},
            state=base_state(action_agent),
        )

    assert str(exc_info.value) == (
        "history_fetch: refs not found in this Action: S-2-THINK, S-3-TOOL"
    )
    assert exc_info.value.details is not None
    assert exc_info.value.details["metadata"] == {
        "missing_refs": ["S-2-THINK", "S-3-TOOL"]
    }


@pytest.mark.asyncio
async def test_history_fetch_range_returns_only_existing_steps_in_history_order(
    action_agent: ActionAgent,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = _row("S-1-USER", 1, "user_request", user_request_text="original request")
    assistant = _row("S-2-ASSISTANT", 2, "assistant_message")
    assistant["llm_response_text"] = "original commentary"
    think = _row("S-10-THINK", 12, "llm_output", thinking="internal trace")
    think["local_step_number"] = 10
    think["llm_prompt_text"] = "duplicated prompt"
    think["llm_response_text"] = "stored plan"
    output_ref = {"storage": "action_file", "path": "/persisted/tool-output.txt"}
    tool = _row("S-11-TOOL", 13, "tool_execution", tool_output={"output": output_ref})
    tool["local_step_number"] = 11
    tool["tool_args"] = {"path": "original.txt"}
    tool["status"] = "error"
    tool["error"] = {"error_code": "READ_FAILED"}

    async def fetch(
        *, user_id: str, action_id: str, short_step_ids: tuple[str, ...]
    ) -> RepositoryResult[list[DBRow]]:
        assert user_id == "user-123"
        assert action_id == "act-123"
        assert len(short_step_ids) <= HISTORY_FETCH_MAX_REFS
        return RepositoryResult(
            data=[
                row
                for row in (tool, think, user, assistant)
                if row["short_step_id"] in short_step_ids
            ]
        )

    monkeypatch.setattr(
        action_agent.repository, "get_action_steps_by_short_step_ids", fetch
    )
    result = await _run_history_fetch(
        action_agent,
        step_id="history-range",
        tool_def=HISTORY_FETCH_TOOL,
        args={"range": {"scope": "S", "start": 1, "end": 11}},
        state=base_state(action_agent),
    )

    assert result.output["refs"] == [
        "S-1-USER",
        "S-2-ASSISTANT",
        "S-10-THINK",
        "S-11-TOOL",
    ]
    assert result.output["offset"] == 0
    assert result.output["next_cursor"] is None
    steps = json.loads(result.output["content"])["steps"]
    assert [step["short_step_id"] for step in steps] == result.output["refs"]
    assert steps[0]["user_request_text"] == "original request"
    assert steps[1]["llm_response_text"] == "original commentary"
    assert steps[2]["llm_response_text"] == "stored plan"
    assert steps[2]["llm_prompt_text"] is None
    assert steps[2]["thinking"] is None
    assert steps[3]["tool_args"] == {"path": "original.txt"}
    assert steps[3]["tool_output"] == {"output": output_ref}
    assert steps[3]["status"] == "error"
    assert steps[3]["error"] == {"error_code": "READ_FAILED"}


@pytest.mark.asyncio
async def test_large_history_range_spills_and_can_be_read_in_the_same_action(
    action_agent: ActionAgent,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state = install_local_runtime_tool_context(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        state=base_state(action_agent),
        allowed_tool_ids=tuple(
            tool.tool_id for tool in (HISTORY_FETCH_TOOL, READ_TOOL)
        ),
    )
    db_path = tmp_path / "runtime.db"
    repo = LocalActionRepository(db_path=db_path, busy_timeout_ms=1_000)
    monkeypatch.setattr(action_agent, "repository", repo)
    process_id = "history-process"
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """INSERT INTO processes(process_id,user_id,kind,status,action_id,
               started_at,updated_at,heartbeat_at,next_event_seq)
               VALUES (?,?,'action','running',?,?,?,?,1)""",
            (
                process_id,
                state["user_id"],
                state["action_id"],
                *([state["started_at"]] * 3),
            ),
        )
    other_action = "other-action"
    insert_agent_action(
        db_path=db_path,
        user_id=state["user_id"],
        suggestion_id="other-suggestion",
        action_id=other_action,
    )

    for position, scope, action_id in (
        *((number, "G4", state["action_id"]) for number in range(1, 22)),
        (22, "G5", state["action_id"]),
        (22, "G4", other_action),
    ):
        ref = f"{scope}-{position}-TOOL"
        saved = await repo.save_action_step(
            step_id=f"{action_id}-{ref}",
            action_id=action_id,
            user_id=state["user_id"],
            step_number=position,
            local_step_number=position,
            step_name="tool::read",
            step_type=StepType.TOOL_EXECUTION,
            short_step_id=ref,
            goal_handle=scope,
            status=StepStatusType.SUCCESS,
            tool_output={
                "schema_version": 1,
                "status": "success",
                "output": f"original result {position} " * 80,
                "output_storage_kind": "inline_json",
                "output_owner_kind": "tool_invocation",
            },
        )
        assert saved.error is None, (action_id, ref, saved.error)

    runtime = SimpleNamespace(emit_action_step=AsyncMock())
    sink = create_state_token_sink(state)
    fetched = await run_tool(
        action_agent,
        HISTORY_FETCH_TOOL,
        args={"range": {"scope": "G4", "start": 1, "end": 22}},
        state=state,
        sink=sink,
        runtime=runtime,
        step_number=23,
        actor="supervisor",
    )
    assert fetched.status == "success"
    assert fetched.finalized_output.storage_kind == "action_file"
    output = fetched.finalized_output.output
    assert isinstance(output, dict)
    assert output["refs"] == [f"G4-{position}-TOOL" for position in range(1, 22)]
    assert output["next_cursor"] is None
    content = output["content"]
    assert isinstance(content, dict)
    assert content["media_type"] == "text/plain"
    path = Path(cast(str, content["path"]))
    assert path.parent.name == fetched.tool_invocation_id
    assert str(path) in build_outcome_line(
        "history_fetch", fetched.finalized_output, status="ok"
    )
    text = path.read_text(encoding="utf-8")
    assert len(text) == output["total_characters"]
    steps = json.loads(text)["steps"]
    assert [step["short_step_id"] for step in steps] == output["refs"]
    assert steps[-1]["tool_output"]["output"] == "original result 21 " * 80

    with TraceContextManager(extra={"process_id": process_id}):
        read = await run_tool(
            action_agent,
            READ_TOOL,
            args={"path": str(path)},
            state=state,
            sink=sink,
            runtime=runtime,
            step_number=24,
            actor="supervisor",
        )
    assert read.status == "success", read.finalized_output.output
    assert isinstance(read.finalized_output.output, dict)
    assert "original result 1 " in cast(str, read.finalized_output.output["content"])


def _row(
    short_step_id: str,
    step_number: int,
    step_type: str,
    *,
    user_request_text: str | None = None,
    thinking: str | None = None,
    tool_output: dict[str, JSONValue] | None = None,
) -> DBRow:
    return {
        "step_id": "d41363fb-9dd2-46bb-b9ba-5ac7c9f581df",
        "action_id": "act-123",
        "short_step_id": short_step_id,
        "step_number": step_number,
        "local_step_number": step_number,
        "step_name": "user_request" if step_type == "user_request" else "step",
        "step_type": step_type,
        "status": "success",
        "user_request_text": user_request_text,
        "thinking": thinking,
        "llm_prompt_text": None,
        "llm_response_text": None,
        "tool_args": None,
        "tool_output": tool_output,
        "error": None,
        "goal_handle": "S",
        "started_at": "2026-09-26T21:50:00.000000Z",
        "completed_at": "2026-09-26T21:51:30.000000Z",
        "runtime_state_checkpoint": {"secret": "not exposed"},
    }


@pytest.mark.asyncio
@pytest.mark.usefixtures("tokyo_local_zone")
@pytest.mark.parametrize("source_kind", ["many_tools", "large_think"])
async def test_history_fetch_pages_survive_storage_and_reassemble_exact_content(
    action_agent: ActionAgent,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    source_kind: str,
) -> None:
    if source_kind == "many_tools":
        rows = [
            _row(
                f"S-{index}-TOOL",
                index,
                "tool_execution",
                tool_output={
                    "schema_version": 1,
                    "status": "success",
                    "output": {"content": ('日本語😀\t"\\line\n' * 1_100)},
                    "output_storage_kind": "inline_json",
                    "output_owner_kind": "tool_invocation",
                },
            )
            for index in (1, 2, 3)
        ]
    else:
        rows = [_row("S-1-THINK", 1, "llm_output")]
        rows[0]["llm_prompt_text"] = "Prompt evidence\n" * 5_000
    refs = [str(row["short_step_id"]) for row in rows]

    async def fetch(**_kwargs) -> RepositoryResult[list[DBRow]]:
        return RepositoryResult(data=list(reversed(rows)))

    monkeypatch.setattr(
        action_agent.repository, "get_action_steps_by_short_step_ids", fetch
    )
    state = base_state(action_agent)
    cursor = None
    parts: list[str] = []
    offset = 0
    while True:
        result = await _run_history_fetch(
            action_agent,
            step_id="fetch-page",
            tool_def=HISTORY_FETCH_TOOL,
            args={"refs": refs, "cursor": cursor},
            state=state,
        )
        output = result.output
        assert (
            len(serialize_json_tool_output(output))
            <= ACTION_TOOL_RESULT_INLINE_CHARACTER_LIMIT
        )
        stored = store_tool_result(
            action_tool_results_path=tmp_path,
            invocation_id=f"page-{len(parts)}",
            output=output,
        )
        assert stored.storage_kind == "inline_json"
        page = cast(dict[str, JSONValue], stored.output_json)
        assert page["refs"] == refs
        assert page["offset"] == offset
        text = cast(str, page["content"])
        assert text
        parts.append(text)
        offset += len(text)
        cursor = page["next_cursor"]
        if cursor is None:
            assert offset == page["total_characters"]
            break
    expected = [
        {
            **{
                key: value
                for key, value in row.items()
                if key not in {"step_id", "action_id", "runtime_state_checkpoint"}
            },
            "started_at": "2026-09-27T06:50+09:00",
            "completed_at": "2026-09-27T06:51+09:00",
        }
        for row in rows
    ]
    assert len(parts) > 1
    assert json.loads("".join(parts)) == {"steps": expected}


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["content", "action", "offset"])
async def test_history_fetch_rejects_a_cursor_for_different_content_or_position(
    action_agent: ActionAgent,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    row = _row("S-1-THINK", 1, "llm_output", thinking="evidence " * 4_000)

    async def fetch(**_kwargs) -> RepositoryResult[list[DBRow]]:
        return RepositoryResult(data=[row])

    monkeypatch.setattr(
        action_agent.repository, "get_action_steps_by_short_step_ids", fetch
    )
    state = base_state(action_agent)
    result = await _run_history_fetch(
        action_agent,
        step_id="first-page",
        tool_def=HISTORY_FETCH_TOOL,
        args={"refs": ["S-1-THINK"]},
        state=state,
    )
    cursor = result.output["next_cursor"]
    assert cursor is not None
    if change == "content":
        row["thinking"] = "Repaired content " * 4_000
    elif change == "action":
        state["action_id"] = "another-owned-action"
    else:
        cursor = cursor.split(":")[0] + ":9999999999"
    with pytest.raises(ToolValidationError, match="cursor does not match"):
        await _run_history_fetch(
            action_agent,
            step_id="next-page",
            tool_def=HISTORY_FETCH_TOOL,
            args={"refs": ["S-1-THINK"], "cursor": cursor},
            state=state,
        )
