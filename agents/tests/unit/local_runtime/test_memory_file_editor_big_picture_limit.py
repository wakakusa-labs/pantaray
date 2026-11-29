from __future__ import annotations

import pytest

from pantaray_agents.local_runtime.memory_catalog.draft import create_memory_draft
from pantaray_agents.local_runtime.memory_catalog.models import MemoryDocument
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
            user_id="user-1", run_id="run-1", epoch=None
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
