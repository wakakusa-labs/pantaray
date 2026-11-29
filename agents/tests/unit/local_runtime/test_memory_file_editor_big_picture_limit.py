from __future__ import annotations

import pytest

from pantaray_agents.local_runtime.memory_catalog.draft import create_memory_draft
from pantaray_agents.local_runtime.memory_catalog.epoch import (
    append_memory_context_item,
)
from pantaray_agents.local_runtime.memory_catalog.models import (
    MemoryContextEpoch,
    MemoryDocument,
)
from pantaray_agents.local_runtime.tooling.fs_sandbox import EditablePathPolicy
from pantaray_agents.local_runtime.tooling.memory_file_editor import (
    MemoryDraftToolSession,
    build_local_memory_file_tools,
)
from pantaray_agents.local_runtime.tooling.memory_file_editor.big_picture import (
    BIG_PICTURE_FILE_SUFFIX,
    BIG_PICTURE_LIMIT_CHARS,
)
from pantaray_agents.tools.contract import (
    ReactToolCall,
    ReactToolDefinition,
    ToolCallEnvelope,
)
from pantaray_agents.tools.memory.retrieval import MemoryContextSession

_BIG_PICTURE = f"insights/acme/launch{BIG_PICTURE_FILE_SUFFIX}"
_INSIGHTS = "insights/acme/launch.md"


def _tools(
    documents: tuple[MemoryDocument, ...] = (
        MemoryDocument("insights/index.md", "# Insights\n"),
    ),
    *,
    epoch: MemoryContextEpoch | None = None,
) -> tuple[MemoryDraftToolSession, dict[str, ReactToolDefinition]]:
    policy = EditablePathPolicy(("insights/*",))
    session = MemoryDraftToolSession(
        editable_policy=policy,
        draft=create_memory_draft(
            user_id="user-1",
            owner_node_id="insight-1",
            base_revision_id=None,
            documents=documents,
            carried_links=(),
        ),
        memory_context=MemoryContextSession(
            user_id="user-1", run_id="run-1", epoch=epoch
        ),
    )
    tools = build_local_memory_file_tools(
        editable_policy=policy, memory_session=session
    )
    return session, {tool.name: tool for tool in tools}


def _call(tool_name: str, args: dict[str, object]) -> ReactToolCall:
    return ReactToolCall(
        tool_name=tool_name,
        tool_args=args,  # type: ignore[arg-type]
        tool_call_envelope=ToolCallEnvelope(
            tool_id=tool_name,
            reason=None,
            args=args,  # type: ignore[arg-type]
        ),
    )


def _content(session: MemoryDraftToolSession, path: str) -> str:
    return next(
        document.content
        for document in session.draft.documents
        if document.source_path == path
    )


@pytest.mark.asyncio
async def test_writing_a_big_picture_over_the_limit_succeeds_and_reports_the_excess() -> (
    None
):
    session, tools = _tools()
    text = "x" * (BIG_PICTURE_LIMIT_CHARS + 1_234)

    result = await tools["write_file"].execute(
        _call("write_file", {"path": _BIG_PICTURE, "text": text}), 1
    )

    assert result.status == "success"
    assert _content(session, _BIG_PICTURE) == text
    assert "1,234 over" in str(result.output["size_notice"])


@pytest.mark.asyncio
async def test_patching_a_big_picture_over_the_limit_reports_the_excess() -> None:
    session, tools = _tools((MemoryDocument(_BIG_PICTURE, "- aim\n"),))
    await tools["read_file"].execute(
        _call("read_file", {"root": "memory_draft", "path": _BIG_PICTURE}), 1
    )
    added = "y" * BIG_PICTURE_LIMIT_CHARS

    result = await tools["apply_patch"].execute(
        _call(
            "apply_patch",
            {
                "path": _BIG_PICTURE,
                "chunks": [
                    {
                        "lines": [
                            {"op": "context", "text": "- aim"},
                            {"op": "add", "text": added},
                        ]
                    }
                ],
            },
        ),
        2,
    )

    assert result.status == "success"
    excess = len(_content(session, _BIG_PICTURE)) - BIG_PICTURE_LIMIT_CHARS
    assert f"{excess:,} over" in str(result.output["size_notice"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "length"),
    (
        (_INSIGHTS, BIG_PICTURE_LIMIT_CHARS * 3),
        (_BIG_PICTURE, BIG_PICTURE_LIMIT_CHARS),
    ),
)
async def test_other_files_and_big_pictures_within_the_limit_get_no_notice(
    path: str, length: int
) -> None:
    _, tools = _tools()

    result = await tools["write_file"].execute(
        _call("write_file", {"path": path, "text": "z" * length}), 1
    )

    assert result.status == "success"
    assert "size_notice" not in result.output


@pytest.mark.asyncio
async def test_a_ref_that_takes_a_big_picture_over_the_limit_reports_the_excess() -> (
    None
):
    epoch, target = append_memory_context_item(
        epoch=MemoryContextEpoch("epoch-1", "run-1", "user-1", ()),
        source="activity_log",
        label="source activity",
        source_path="body.md",
        heading_path=None,
        content="Persisted evidence.",
        fragment_id="fragment-1",
        revision_id="revision-1",
        node_id="activity-1",
        reference_depth=0,
    )
    text = "- aim\n" + "x" * (BIG_PICTURE_LIMIT_CHARS - 10)
    session, tools = _tools((MemoryDocument(_BIG_PICTURE, text),), epoch=epoch)

    result = await tools["link_memory"].execute(
        _call(
            "link_memory",
            {
                "target_handle": target.item.context_handle,
                "source_path": _BIG_PICTURE,
                "exact_text": "- aim",
                "occurrence": 1,
                "note": "The activity states this aim.",
                "expected_draft_revision": session.draft.draft_revision,
            },
        ),
        1,
    )

    assert result.status == "success"
    excess = len(_content(session, _BIG_PICTURE)) - BIG_PICTURE_LIMIT_CHARS
    assert excess > 0
    assert f"{excess:,} over" in str(result.output["size_notice"])


@pytest.mark.asyncio
async def test_renaming_a_file_into_an_oversized_big_picture_reports_the_excess() -> (
    None
):
    session, tools = _tools(
        (MemoryDocument(_INSIGHTS, "x" * (BIG_PICTURE_LIMIT_CHARS + 1_000)),)
    )

    result = await tools["move_memory_file"].execute(
        _call(
            "move_memory_file",
            {
                "source_path": _INSIGHTS,
                "destination_path": _BIG_PICTURE,
                "expected_draft_revision": session.draft.draft_revision,
            },
        ),
        1,
    )

    assert result.status == "success"
    assert "1,000 over" in str(result.output["size_notice"])
