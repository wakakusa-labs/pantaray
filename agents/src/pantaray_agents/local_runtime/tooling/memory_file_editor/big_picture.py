"""An endeavor's big picture file and the size its writes are held to.

Memory consolidation never rewrites a big picture, whose parts a generic
rewrite could rename or drop, so the file editor's own responses bound it: a
write that leaves one over the limit still succeeds and says by how much.
"""

from __future__ import annotations

from typing import Final

from pantaray_agents.schema.agent.base import JSONValue

# Named in memory_update.yaml, which defines the file's parts.
BIG_PICTURE_FILE_SUFFIX: Final[str] = ".big-picture.md"
# Characters as Python counts them (code points), the parts' "about 300 words":
# English prose runs about 6 characters a word with its space, plus the parts'
# headings, dates and evidence tags. Japanese packs a word into 2-3 characters,
# so a Japanese big picture fits more under the same count; the limit is one
# number for both because a file mixes the two, with quotes kept in the user's
# own language.
BIG_PICTURE_LIMIT_CHARS: Final[int] = 2_000
BIG_PICTURE_LIMIT_DESCRIPTION: Final[str] = (
    f"A big picture file (path ending in {BIG_PICTURE_FILE_SUFFIX}) holds at most "
    f"{BIG_PICTURE_LIMIT_CHARS:,} characters; the response says when it is over."
)


def size_notice_fields(path: str, text: str) -> dict[str, JSONValue]:
    """The success response's `size_notice` when `text` leaves a big picture
    over the limit, or nothing."""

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
