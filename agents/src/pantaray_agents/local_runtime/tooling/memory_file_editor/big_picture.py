"""An endeavor's big picture file and the size its edits are held to.

Memory consolidation never rewrites a big picture, whose parts a generic
rewrite could rename or drop, so the file editor's own responses bound it: a
write, patch, link or move that leaves one over the limit still succeeds and
says by how much.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Final

from pantaray_agents.agents.memory_file_editor.tools import (
    APPLY_PATCH_TOOL_NAME,
    LINK_MEMORY_TOOL_NAME,
    MOVE_MEMORY_FILE_TOOL_NAME,
    WRITE_FILE_TOOL_NAME,
)
from pantaray_agents.local_runtime.memory_catalog.models import MemoryDocument
from pantaray_agents.schema.agent.base import JSONValue
from pantaray_agents.tools.contract import (
    ReactToolCall,
    ReactToolDefinition,
    ReactToolResult,
)

from .logical_draft_io import draft_document_content
from .tool_support import args_object, required_string

# Named in memory_update.yaml, which defines the file's parts.
BIG_PICTURE_FILE_SUFFIX: Final[str] = ".big-picture.md"
# Characters as Python counts them (code points), the parts' "about 300 words":
# English prose runs about 6 characters a word with its space, plus the parts'
# headings, dates and evidence tags. Japanese packs a word into 2-3 characters,
# so a Japanese big picture fits more under the same count; the limit is one
# number for both because a file mixes the two, with quotes kept in the user's
# own language.
BIG_PICTURE_LIMIT_CHARS: Final[int] = 2_000
_LIMIT_DESCRIPTION: Final[str] = (
    f"A big picture file (path ending in {BIG_PICTURE_FILE_SUFFIX}) holds at most "
    f"{BIG_PICTURE_LIMIT_CHARS:,} characters; the response says when it is over."
)


# The tools that change a file's text or put a file at a path.
_SIZED_TOOL_NAMES: Final[frozenset[str]] = frozenset(
    {
        APPLY_PATCH_TOOL_NAME,
        LINK_MEMORY_TOOL_NAME,
        MOVE_MEMORY_FILE_TOOL_NAME,
        WRITE_FILE_TOOL_NAME,
    }
)


def with_big_picture_size(
    definition: ReactToolDefinition,
    documents: Callable[[], tuple[MemoryDocument, ...]],
) -> ReactToolDefinition:
    """`definition` stating the limit and, when it changes a file's text or
    path, answering a success that leaves a big picture over it with a
    `size_notice`; any other tool unchanged."""

    if definition.name not in _SIZED_TOOL_NAMES:
        return definition

    async def execute(call: ReactToolCall, step_number: int) -> ReactToolResult:
        result = await definition.execute(call, step_number)
        output = result.output
        if not isinstance(output, dict) or output.get("status") != "success":
            return result
        # link_memory answers with the ref; the file it wrote is its source_path.
        path = (
            required_string(output, "path")
            if "path" in output
            else required_string(args_object(call.tool_args), "source_path")
        )
        canonical, text = draft_document_content(documents=documents(), path=path)
        return replace(result, output={**output, **_size_notice(canonical, text)})

    return replace(
        definition,
        description=f"{definition.description} {_LIMIT_DESCRIPTION}",
        execute=execute,
    )


def _size_notice(path: str, text: str) -> dict[str, JSONValue]:
    over = len(text) - BIG_PICTURE_LIMIT_CHARS
    if not path.endswith(BIG_PICTURE_FILE_SUFFIX) or over <= 0:
        return {}
    return {
        "size_notice": (
            f"{path} is {len(text):,} characters, {over:,} over the "
            f"{BIG_PICTURE_LIMIT_CHARS:,}-character limit for a big picture. "
            "Rewrite it to the endeavor's current state within the limit."
        )
    }
