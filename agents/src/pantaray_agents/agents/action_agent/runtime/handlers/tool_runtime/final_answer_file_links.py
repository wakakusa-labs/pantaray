"""Turn explicit local Action output links into the app's file links."""

from __future__ import annotations

import logging
import os
import re
import sqlite3
from collections.abc import Iterator
from urllib.parse import unquote

from pantaray_agents.local_runtime.runtime.action_feedback_artifacts import (
    action_output_read_scope,
)
from pantaray_agents.local_runtime.runtime.action_terminal_feedback_artifacts import (
    load_terminal_artifact_scope,
)
from pantaray_agents.local_runtime.runtime.bootstrap import read_local_runtime_db_config
from pantaray_agents.local_runtime.storage.migrations import MigrationError
from pantaray_agents.local_runtime.tooling.action_session_temp_paths import (
    ActionSessionTempPathError,
)
from pantaray_agents.tools.contract import BrokerPolicyError
from pantaray_agents.tools.files.read_scope import ReadScope
from pantaray_agents.tools.files.read_target import resolve_read_target
from pantaray_agents.tools.files.workspace_descriptor_access import (
    open_workspace_file_descriptor,
)

logger = logging.getLogger(__name__)

# Single-line Markdown links with a plain label and a bare or angle-delimited
# destination. The lexer also consumes escaped characters, images, and ordinary
# links before looking inside their contents.
_TOKENS = re.compile(
    r"\\[^\r\n]|(?P<code>\x60+)"
    r"|(?P<image>!)?\[(?:[^\[\]\\\r\n]|\\.)+\]"
    r"\((?P<destination><[^<>\r\n]+>|(?:[^\s()<>\\]|\\[()])+)"
    r"""(?:[ \t]+(?:"[^"\r\n]*"|'[^'\r\n]*'|\([^()\r\n]*\)))?[ \t]*\)"""
    r"|(?P<html_code></?(?i:code|pre)\b[^<>]*>)"
    r"|(?P<ambiguous>\[)"
)
_FENCE = re.compile(
    r" {0,3}(?P<list_marker>(?:[-+*]|\d{1,9}[.)])[ \t]+)?"
    r"(?P<delimiter>\x60{3,}|~{3,})(?P<rest>.*)"
)
_ESCAPED_PATH = re.compile(r"\\([()])")


def link_action_output_files(answer: str, *, user_id: str, action_id: str) -> str:
    if "](/" not in answer and "](</" not in answer:
        return answer
    destinations = tuple(_absolute_destinations(answer))
    if not destinations:
        return answer
    db_path, busy_timeout_ms = read_local_runtime_db_config()
    try:
        authority = load_terminal_artifact_scope(
            db_path=db_path,
            busy_timeout_ms=busy_timeout_ms,
            user_id=user_id,
            action_id=action_id,
        )
    except (
        ActionSessionTempPathError,
        MigrationError,
        OSError,
        sqlite3.Error,
    ) as error:
        logger.warning(
            "Could not resolve final answer file links (%s)", type(error).__name__
        )
        return answer
    if authority is None:
        return answer
    _, manifest_scope = authority
    scope = action_output_read_scope(manifest_scope)
    chunks: list[str] = []
    cursor = 0
    for start, end, raw in destinations:
        replacement = _authorized_file_link(scope, raw)
        if replacement is not None:
            chunks.extend((answer[cursor:start], replacement))
            cursor = end
    chunks.append(answer[cursor:])
    return "".join(chunks)


def _absolute_destinations(answer: str) -> Iterator[tuple[int, int, str]]:
    fence = ""
    inline_code = 0
    html_code: str | None = None
    offset = 0
    for line in answer.splitlines(keepends=True):
        start = offset
        offset += len(line)
        # Blockquote and indented-code syntax are outside this link subset.
        if line.startswith(("    ", "\t")) or line.lstrip().startswith(">"):
            continue
        match = _FENCE.match(line) if html_code is None else None
        if fence:
            if (
                match
                and match["list_marker"] is None
                and match["delimiter"].startswith(fence)
                and not match["rest"].strip()
            ):
                fence = ""
            continue
        if match and (match["delimiter"][0] == "~" or "\x60" not in match["rest"]):
            fence = match["delimiter"]
            inline_code = 0
            continue
        if not line.strip():
            inline_code = 0
            continue
        position = 0
        while token := _TOKENS.search(line, position):
            position = token.end()
            if html_code is not None:
                tag = token["html_code"]
                if tag and tag.lower() == html_code:
                    html_code = None
                continue
            if code := token["code"]:
                if not inline_code:
                    inline_code = len(code)
                elif len(code) == inline_code:
                    inline_code = 0
                continue
            if inline_code:
                # Backticks inside link-shaped text also end an inline code span.
                position = token.start() + 1
                continue
            if tag := token["html_code"]:
                if not tag.startswith("</"):
                    name = re.match(r"\w+", tag[1:])
                    if name is not None:
                        html_code = f"</{name[0].lower()}>"
                continue
            if token["ambiguous"]:
                break
            destination = token["destination"]
            if destination is None or token["image"]:
                continue
            raw = destination.removeprefix("<").removesuffix(">")
            if raw.startswith("/") and not raw.startswith("//"):
                left, right = token.span("destination")
                angle = int(destination.startswith("<"))
                yield start + left + angle, start + right - angle, raw


def _authorized_file_link(scope: ReadScope, raw: str) -> str | None:
    # Fragment and query syntax do not name file bytes. Encoded characters can be
    # part of a filename; the resulting URI escapes them again for consumers.
    if "?" in raw or "#" in raw:
        return None
    try:
        path = unquote(_ESCAPED_PATH.sub(r"\1", raw), errors="strict")
        if path != path.rstrip() or path.startswith("//") or "\0" in path:
            return None
        target = resolve_read_target(scope=scope, raw_path=path)
        os.close(
            open_workspace_file_descriptor(
                root_path=target.canonical_root_path,
                relative_path=target.root_relative_path,
            )
        )
    except (BrokerPolicyError, OSError, UnicodeError):
        return None
    return f"pantaray-{target.real_path.as_uri()}"
