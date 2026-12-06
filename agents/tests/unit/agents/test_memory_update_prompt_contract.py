"""The unified Memory prompt must describe the entry shape the host parses."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from tests.unit.pantaray_llm.llm_profiles import get_llm_profile

from pantaray_agents.agents.core.mixins.llm_tool_use_mixin import ActionTurnReply
from pantaray_agents.agents.memory_agent import (
    MEMORY_CONSOLIDATION_PROMPT_NAME,
    MemoryConsolidationRequest,
    MemoryUpdateAgent,
    OutcomesLookBackRequest,
)
from pantaray_agents.agents.memory_agent import agent as memory_agent_module
from pantaray_agents.agents.memory_file_editor.runner import (
    MemoryFileEditorRunInput,
)
from pantaray_agents.conversation import provider_turns
from pantaray_agents.local_runtime.llm_proxy.request_builder import build_llm_request
from pantaray_agents.local_runtime.memory_catalog.agent_experience_content import (
    parse_agent_experience_markdown,
)
from pantaray_agents.local_runtime.runtime.help_outcomes import (
    DueOutcome,
    OutcomeStatus,
)
from pantaray_agents.local_runtime.tooling.memory_file_editor.big_picture import (
    BIG_PICTURE_FILE_SUFFIX,
)
from pantaray_agents.schema.agent.base import JSONValue
from pantaray_agents.tools.files.read_only_tools import read_only_file_tools
from pantaray_agents.tools.memory.sql_tool import MemorySqlSession
from pantaray_agents.utils.prompt_loader import PromptLoader, load_config, prompt_loader
from pantaray_llm.contracts.conversation import (
    LlmTurnUserItem,
)
from pantaray_llm.contracts.input_block import LlmInputTextBlock
from pantaray_llm.contracts.uploaded_blob import UploadedBlob
from pantaray_llm.profiles import MEMORY_UPDATE_PROFILE_ID
from pantaray_llm.providers.openai_responses.input_items import (
    build_openai_conversation_items,
)

from ..local_runtime.test_read_document_broker import PIXEL_PNG
from .test_memory_file_editor_runner import _reply, _scripted

_ENTRY_HEADER = "# Agent Experience"
_EXPERIENCE_ID = "11111111-2222-3333-4444-555555555555"
# One JSON value per canonical field line, in the order the prompt lists them.
_FIELD_VALUES = (
    f'"{_EXPERIENCE_ID}"',
    '{"kind":"user","key":null}',
    '"the repository pins its toolchain with uv"',
    '"ran pytest through the venv instead of uv run"',
    '"ineffective"',
    '"run uv run pytest so the pinned interpreter is used"',
    '"the suite failed on a missing dependency until uv run was used"',
    "[]",
)


def _system_instruction() -> str:
    return load_config(MemoryUpdateAgent.PROMPT_NAME).system_instruction or ""


def _canonical_field_lines() -> tuple[str, ...]:
    lines = _system_instruction().splitlines()
    start = lines.index(_ENTRY_HEADER) + 1
    return tuple(lines[start : start + len(_FIELD_VALUES)])


def test_prompt_entry_shape_is_the_shape_the_parser_accepts() -> None:
    field_lines = _canonical_field_lines()
    assert all(line.startswith("- ") for line in field_lines)

    entry = (
        "\n".join(
            (
                _ENTRY_HEADER,
                *(
                    f"{line.split(': ', 1)[0]}: {value}"
                    for line, value in zip(field_lines, _FIELD_VALUES, strict=True)
                ),
            )
        )
        + "\n"
    )

    content = parse_agent_experience_markdown(
        entry, expected_experience_id=_EXPERIENCE_ID
    )

    assert content.outcome == "ineffective"
    assert content.supersedes_experience_ids == ()


def test_prompt_names_the_big_picture_file_consolidation_skips() -> None:
    assert BIG_PICTURE_FILE_SUFFIX in _system_instruction()


def test_prompt_names_the_zone_of_its_local_times() -> None:
    assert "{local_time_note}" in load_config(MemoryUpdateAgent.PROMPT_NAME).prompt


async def _consolidation_system_instruction(
    monkeypatch: pytest.MonkeyPatch, loader: PromptLoader, tool_results_path: Path
) -> str:
    sent: list[str] = []

    async def capture(run_input: MemoryFileEditorRunInput) -> tuple[str, ...]:
        sent.append(run_input.system_instruction)
        return ()

    monkeypatch.setattr(memory_agent_module, "prompt_loader", loader)
    monkeypatch.setattr(memory_agent_module, "run_memory_file_editor", capture)
    await MemoryUpdateAgent(client=object(), llm_config={}).consolidate(
        MemoryConsolidationRequest(
            run_id="run",
            prompt_name=MEMORY_CONSOLIDATION_PROMPT_NAME,
            path="facts/project.md",
            content="# Project",
            limit_chars=10_000,
            today="2026-10-12",
        ),
        tool_definitions=(),
        tool_results_path=tool_results_path,
        db_path=tool_results_path / "runtime.sqlite3",
    )
    return sent[0]


async def test_consolidation_uses_the_memory_update_facts_definition(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    section = memory_agent_module.memory_update_sections(_system_instruction())[
        "{what_facts_hold}"
    ]
    sent = await _consolidation_system_instruction(monkeypatch, prompt_loader, tmp_path)

    assert section.startswith("## What facts hold\n")
    assert "Details that have a home of their own" in section
    assert section in sent
    assert "{what_facts_hold}" not in sent


async def test_editing_the_facts_definition_changes_the_consolidation_too(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in (MemoryUpdateAgent.PROMPT_NAME, MEMORY_CONSOLIDATION_PROMPT_NAME):
        shutil.copy(prompt_loader.get_full_path(name), tmp_path / f"{name}.yaml")
    update_file = tmp_path / f"{MemoryUpdateAgent.PROMPT_NAME}.yaml"
    update_file.write_text(
        update_file.read_text("utf-8").replace(
            "## What facts hold\n", "## What facts hold\n  Edited definition.\n"
        ),
        "utf-8",
    )

    sent = await _consolidation_system_instruction(
        monkeypatch, PromptLoader(tmp_path), tmp_path
    )

    assert "## What facts hold\nEdited definition.\n" in sent


@pytest.mark.usefixtures("tokyo_local_zone")
async def test_the_look_back_is_a_conversation_of_its_own_ending_on_its_statuses(
    tmp_path: Path,
) -> None:
    settled: JSONValue = {"item_id": "action-1", "status": "settled"}
    send, requests = _scripted(
        _reply(("memory_sql", {"sql": "SELECT 1"})),
        # A status the tool refuses is answered, and the look-back goes on.
        _reply(("completed", {"outcomes": [{**settled, "expected_by": "2026-04-01"}]})),
        _reply(("completed", {"outcomes": [{**settled, "expected_by": None}]})),
    )
    agent = MemoryUpdateAgent(client=object(), llm_config={})
    agent._sender = lambda _sink, *, stage: send  # type: ignore[method-assign]
    tool_results_path = tmp_path / "tool-results"
    tool_results_path.mkdir()
    due = DueOutcome(
        kind="action",
        item_id="action-1",
        delivered_at="2026-02-20T09:00:00.000Z",
        expectation="Draft the review checklist.",
        source_suggestion_id="s-1",
        # The end of 2026-03-01 in Tokyo.
        expected_by="2026-03-01T15:00:00.000Z",
        due_at="2026-02-27T09:00:00.000Z",
    )

    result = await agent.look_back_on_outcomes(
        OutcomesLookBackRequest(
            run_id="run-1",
            due=(due,),
            continuable={},
            now=datetime(2026, 3, 1, 12, 0, tzinfo=UTC),
            memory_file_manifest="- insights/acme/checkout.md (120 chars)",
            new_experience_ids=("experience-1",),
            draft_revision="sha256:" + "0" * 64,
        ),
        tool_definitions=(
            MemorySqlSession(
                db_path=tmp_path / "runtime.sqlite3",
                busy_timeout_ms=1_000,
                user_id="user-1",
            ).definition(),
            *read_only_file_tools(
                db_path=tmp_path / "runtime.sqlite3",
                folders=(),
                read_access_scope="workspace",
                app_storage_roots=(),
                spill_root=tool_results_path,
            ).definitions(),
        ),
        required_fixes=lambda: "",
        tool_results_path=tool_results_path,
        db_path=tmp_path / "runtime.sqlite3",
    )

    first = requests[0]
    # Nothing of an update's conversation: the history opens on its own task.
    (task,) = first.conversation
    assert isinstance(task, LlmTurnUserItem)
    (block,) = task.content
    assert isinstance(block, LlmInputTextBlock)
    assert "Look back on each item in `due`" in block.text
    prompt = " ".join(first.prompt.split())
    assert '"action_id": "action-1"' in prompt
    assert '"source_suggestion_id": "s-1"' in prompt
    assert '"expected_by": "2026-03-01"' in prompt
    assert "insights/acme/checkout.md" in prompt
    assert "- experience-1" in prompt
    # The rules it edits memory by are the Memory update's own sections.
    sections = memory_agent_module.memory_update_sections(_system_instruction())
    for placeholder in (
        "{big_picture_per_endeavor}",
        "{agent_experience_entry_shape}",
        "{tool_protocol}",
    ):
        assert sections[placeholder] in first.system_instruction
    assert "{" not in first.system_instruction.replace(
        sections["{agent_experience_entry_shape}"], ""
    )
    assert "## Memory requests" not in first.system_instruction
    # One `read`: the research tools' own, which reads the saved results too.
    names = [tool.name for tool in first.tools]
    assert set(names) >= {"memory_sql", "read", "grep", "completed"}
    assert names.count("read") == 1
    # It ended on the accepted `completed`, with no turn left unsent.
    assert len(requests) == 3
    assert result.statuses == (
        OutcomeStatus(kind="action", item_id="action-1", expected_by=None),
    )
    # With no conversation to take a step, none is offered.
    (completed,) = (tool for tool in first.tools if tool.name == "completed")
    assert "hand_off" not in completed.parameters["properties"]


class _RecordingModels:
    """The LLM client's generate_content: what each send carried, and a script."""

    def __init__(self, *replies: ActionTurnReply) -> None:
        self.replies = list(replies)
        self.sent: list[tuple[object, object]] = []

    async def generate_content(self, *, contents: object, config: object) -> object:
        self.sent.append((contents, config))
        return SimpleNamespace(
            action_turn=self.replies.pop(0).response,
            provider_turn=None,
            usage_metadata=None,
        )


@pytest.mark.usefixtures("tokyo_local_zone")
async def test_a_page_the_look_back_reads_as_an_image_reaches_the_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(provider_turns, "read_llm_route", lambda: "cloud")
    folder = (tmp_path / "workspace").resolve()
    folder.mkdir()
    (folder / "minutes.png").write_bytes(PIXEL_PNG)
    tool_results_path = tmp_path / "tool-results"
    tool_results_path.mkdir()
    models = _RecordingModels(
        _reply(("read", {"path": str(folder / "minutes.png")})),
        _reply(
            (
                "completed",
                {
                    "outcomes": [
                        {"item_id": "s-1", "status": "settled", "expected_by": None}
                    ]
                },
            )
        ),
    )
    agent = MemoryUpdateAgent(
        client=SimpleNamespace(aio=SimpleNamespace(models=models)), llm_config={}
    )

    await agent.look_back_on_outcomes(
        OutcomesLookBackRequest(
            run_id="run-1",
            due=(
                DueOutcome(
                    kind="suggestion",
                    item_id="s-1",
                    delivered_at="2026-02-20T09:00:00.000Z",
                    expectation="Prepare the meeting notes.",
                    source_suggestion_id=None,
                    expected_by=None,
                    due_at="2026-02-21T09:00:00.000Z",
                ),
            ),
            continuable={},
            now=datetime(2026, 3, 1, 12, 0, tzinfo=UTC),
            memory_file_manifest="- insights/acme/checkout.md (120 chars)",
            new_experience_ids=(),
            draft_revision="sha256:" + "0" * 64,
        ),
        tool_definitions=read_only_file_tools(
            db_path=tmp_path / "runtime.sqlite3",
            folders=(folder,),
            read_access_scope="workspace",
            app_storage_roots=(),
            spill_root=tool_results_path,
        ).definitions(),
        required_fixes=lambda: "",
        tool_results_path=tool_results_path,
        db_path=tmp_path / "runtime.sqlite3",
    )

    # The send after the read uploads the page and the memory purpose renders
    # it for the provider, instead of refusing the request.
    contents, config = models.sent[1]
    built = build_llm_request(
        contents=contents, config=config, user_id="user-1", local_job_id="run-1"
    )
    ((blob_ref, (_name, payload, mime_type)),) = built.multipart_files
    assert payload == PIXEL_PNG
    assert built.request.tool_use is not None
    items, _slots = build_openai_conversation_items(
        conversation=built.request.tool_use.conversation or [],
        profile=get_llm_profile(MEMORY_UPDATE_PROFILE_ID),
        uploaded_blobs={
            blob_ref: UploadedBlob(
                field_name=blob_ref, payload=payload, mime_type=mime_type
            )
        },
        first_item_index=0,
    )
    assert any(
        isinstance(part, dict) and part.get("type") == "input_image"
        for item in items
        for part in item.get("content", [])  # type: ignore[union-attr]
        if isinstance(item, dict)
    )
