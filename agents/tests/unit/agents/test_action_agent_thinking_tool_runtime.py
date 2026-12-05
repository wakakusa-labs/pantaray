from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, cast

import pytest
from tests.unit.local_runtime.broker_test_support import BROKER_ACTOR_PROCESS_ID
from tests.unit.local_runtime.path_access_policy_support import (
    ACTION_ID,
    USER_ID,
    bootstrap_path_policy_runtime_db,
)

from pantaray_agents.agents.action_agent.runtime.handlers import tools as tools_handler
from pantaray_agents.agents.action_agent.runtime.state import create_initial_state
from pantaray_agents.agents.action_agent.tools.thinking_tool import THINKING_TOOL
from pantaray_agents.agents.core import CountingSink, LlmUsage
from pantaray_agents.tools.contract import BrokerPolicyError
from pantaray_agents.tools.files.secret_paths import SECRET_PATH_WITHHELD
from pantaray_agents.utils.trace_context import TraceContextManager

_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


class _ReaderFailed(Exception):
    pass


class _Readers:
    """The model behind each viewpoint: records every request, answers per viewpoint."""

    def __init__(self, fail_on: str | None = None) -> None:
        self.requests: list[dict[str, Any]] = []
        self.fail_on = fail_on

    def runner(self, *, tool_id: str) -> Any:
        assert tool_id == "thinking"
        return self

    async def generate_text(self, *, prompt: str, sink, **kwargs: Any) -> str:
        self.requests.append({"prompt": prompt, **kwargs})
        viewpoint = prompt.split("## Your viewpoint\n", 1)[1].split("\n", 1)[0]
        if viewpoint == self.fail_on:
            raise _ReaderFailed(viewpoint)
        await asyncio.sleep(0)
        sink.record(LlmUsage(10, 5), stage=kwargs["stage"], may_raise=True)
        return f"objections from {viewpoint}\n"


def _action(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, dict]:
    db_path, context = bootstrap_path_policy_runtime_db(
        tmp_path, allowed_tool_ids=("read", "thinking")
    )
    monkeypatch.setenv("LOCAL_DB_PATH", str(db_path))
    monkeypatch.setenv("LOCAL_DB_BUSY_TIMEOUT_MS", "1000")
    monkeypatch.setenv("LOCAL_ARTIFACT_ROOT", str(tmp_path / "app-data" / "art"))
    execution = cast(Any, context)
    state = create_initial_state(
        user_id=USER_ID,
        suggestion_id=None,
        action_id=ACTION_ID,
        started_at="2026-10-01T00:00:00Z",
        max_steps=10,
        max_tool_steps=10,
        token_budget=None,
        manifest_id=execution.manifest_id,
        execution_session_id=execution.execution_session_id,
        execution_network_policy=execution.network_policy,
        action_temp_dir=str(execution.action_temp_dir),
        app_runtime_python=str(execution.app_runtime_python),
        read_access_scope="workspace",
    )
    return execution.workspace_path, cast(dict, state)


async def _think(readers: _Readers, state: dict, **args: Any):
    agent = type(
        "Agent", (), {"create_tool_llm_runner": staticmethod(readers.runner)}
    )()
    with TraceContextManager(extra={"process_id": BROKER_ACTOR_PROCESS_ID}):
        return await tools_handler._run_thinking_tool(  # type: ignore[attr-defined]
            agent=agent,
            step_id="step",
            tool_def=THINKING_TOOL,
            args=args,
            state=state,
            sink=CountingSink(),
        )


@pytest.mark.asyncio
async def test_each_viewpoint_reads_the_files_themselves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, state = _action(tmp_path, monkeypatch)
    (workspace / "proposal.md").write_text("# Plan\nShip on Friday.\n", "utf-8")
    readers = _Readers()

    result = await _think(
        readers,
        state,
        viewpoints=["the client's buyer", "a skeptical engineer"],
        question="What would stop this plan?",
        files=["proposal.md"],
        context="Due next week.",
    )

    output = cast(dict, result.output)
    [file] = output.pop("files")
    assert file["path"].endswith("/proposal.md")
    assert file["truncated"] is False
    assert output == {
        "readings": [
            {
                "viewpoint": "the client's buyer",
                "text": "objections from the client's buyer",
            },
            {
                "viewpoint": "a skeptical engineer",
                "text": "objections from a skeptical engineer",
            },
        ],
    }
    assert len(readers.requests) == 2
    for request in readers.requests:
        assert "Ship on Friday." in request["prompt"]
        assert "Due next week." in request["prompt"]
        assert request["prompt"].endswith("## Question\nWhat would stop this plan?\n")
    assert result.prompt_tokens == 20
    assert result.completion_tokens == 10


@pytest.mark.asyncio
async def test_a_secret_file_is_refused_before_any_reader_sees_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, state = _action(tmp_path, monkeypatch)
    (workspace / ".env").write_text("API_KEY=secret\n", "utf-8")
    (workspace / "linked-config").symlink_to(workspace / ".env")
    readers = _Readers()

    for path in (".env", "linked-config"):
        with pytest.raises(BrokerPolicyError) as caught:
            await _think(
                readers, state, viewpoints=["a reviewer"], question="Q", files=[path]
            )
        assert caught.value.code == SECRET_PATH_WITHHELD

    assert readers.requests == []


@pytest.mark.asyncio
async def test_an_image_reaches_the_readers_as_itself_and_is_kept_with_the_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, state = _action(tmp_path, monkeypatch)
    (workspace / "mock.png").write_bytes(_PNG)
    readers = _Readers()

    result = await _think(
        readers,
        state,
        viewpoints=["a first-time user"],
        question="Q",
        files=["mock.png"],
    )

    [image] = cast(list, result.attachments)
    [file_input] = readers.requests[0]["file_inputs"]
    assert file_input["ref"] == image["ref"]
    assert image["ref"] in readers.requests[0]["prompt"]
    # The output names the kept image, which is how deleting the conversation
    # finds it.
    [entry] = cast(dict, result.output)["attachments"]
    assert entry["storage_path"] == image["storage_path"]


@pytest.mark.asyncio
async def test_a_failed_reading_fails_the_call_as_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, state = _action(tmp_path, monkeypatch)
    readers = _Readers(fail_on="b")

    # Unwrapped, so the Action's own handling (a budget stop) sees the error itself.
    with pytest.raises(_ReaderFailed):
        await _think(readers, state, viewpoints=["a", "b"], question="Q")
