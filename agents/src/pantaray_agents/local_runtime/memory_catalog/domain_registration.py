from __future__ import annotations

import sqlite3

from .draft import create_memory_draft
from .models import MemoryDocument, MemoryRevision, MemorySource
from .publication import MemoryPublicationRequest, publish_inline_revision
from .repository import ensure_preparing_node


def register_inline_domain_memory(
    *,
    connection: sqlite3.Connection,
    user_id: str,
    source: MemorySource,
    source_record_id: str,
    content: str,
) -> MemoryRevision:
    return register_inline_memory_document(
        connection=connection,
        user_id=user_id,
        source=source,
        source_record_id=source_record_id,
        document=MemoryDocument("body.md", content),
    )


def register_inline_memory_document(
    *,
    connection: sqlite3.Connection,
    user_id: str,
    source: MemorySource,
    source_record_id: str,
    document: MemoryDocument,
) -> MemoryRevision:
    connection.row_factory = sqlite3.Row
    node = ensure_preparing_node(
        connection=connection,
        user_id=user_id,
        source=source,
        source_record_id=source_record_id,
    )
    draft = create_memory_draft(
        user_id=user_id,
        owner_node_id=node.node_id,
        base_revision_id=node.current_revision_id,
        documents=(document,),
    )
    return publish_inline_revision(
        connection=connection,
        request=MemoryPublicationRequest(
            source=source,
            source_record_id=source_record_id,
            draft=draft,
            body_kind="inline",
        ),
    )
