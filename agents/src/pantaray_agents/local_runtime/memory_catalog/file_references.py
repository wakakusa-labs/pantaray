"""Links from one memory file to another that name a file the tree lacks.

Memory files link each other in two ways:
- a Markdown inline link, `[label](destination)`, whose destination is
  relative to the linking file's folder, such as `xer/sales.md` in
  `facts/index.md`;
- in a memory index, a code span holding a path from the memory root, such as
  `` `insights/xer/sales.md` ``. An index exists to name the files that hold the
  detail, so a memory path there is a link. Elsewhere the same form also names
  files that are not this memory's, such as a product's own file layout, so it
  is not read as a link.
A run that reads a link follows it into the same revision, so a link to a file
the revision does not hold leads nowhere.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Collection, Iterator
from dataclasses import dataclass
from typing import Final
from urllib.parse import unquote

from .memory_indexes import FACTS_INDEX_PATH, INSIGHTS_INDEX_PATH
from .models import MemoryDocument

# The destination of `[label](destination)`: `<...>`, which may hold spaces, or
# up to the first space or `)`.
_INLINE_LINK_DESTINATION: Final = re.compile(r"\]\((<[^>\n]*>|[^)\s]+)")
_CODE_SPAN: Final = re.compile(r"`([^`\s]+)`")
_URL_SCHEME: Final = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")
_INDEX_PATHS: Final = frozenset({FACTS_INDEX_PATH, INSIGHTS_INDEX_PATH})


@dataclass(frozen=True, slots=True)
class MissingFileLink:
    source_path: str
    # The link as the file writes it.
    written: str
    # The file it names, from the memory root.
    target_path: str


def missing_file_links(
    documents: tuple[MemoryDocument, ...], *, sources: Collection[str]
) -> tuple[MissingFileLink, ...]:
    """Each link in a file of ``sources`` to a file ``documents`` lacks.

    Only a link into a category the tree holds is judged; the tree cannot tell
    whether a file of another category exists.
    """

    present = frozenset(item.source_path for item in documents)
    roots = frozenset(path.split("/", 1)[0] for path in present)
    return tuple(
        MissingFileLink(document.source_path, written, target)
        for document in documents
        if document.source_path in sources
        for written, target in _file_links(document)
        if target.split("/", 1)[0] in roots and target not in present
    )


def _file_links(document: MemoryDocument) -> Iterator[tuple[str, str]]:
    folder = posixpath.dirname(document.source_path)
    for match in _INLINE_LINK_DESTINATION.finditer(document.content):
        destination = match.group(1)
        # Markdown writes a destination percent-encoded or in angle brackets.
        bare = destination.removeprefix("<").removesuffix(">")
        path = unquote(bare.partition("#")[0])
        if _URL_SCHEME.match(path) or path.startswith("/") or not path.endswith(".md"):
            continue
        yield destination, posixpath.normpath(posixpath.join(folder, path))
    if document.source_path in _INDEX_PATHS:
        for match in _CODE_SPAN.finditer(document.content):
            path = match.group(1)
            if path.endswith(".md"):
                yield path, path


__all__ = ["MissingFileLink", "missing_file_links"]
