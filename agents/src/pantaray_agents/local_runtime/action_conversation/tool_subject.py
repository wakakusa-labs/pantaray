"""Locale-neutral row material derived from one durable Tool step.

A conversation row says what the step acted on, so the projection publishes the one
salient argument (the subject) and, when the step has no such argument, the head of the
result it produced. A step that let data leave the machine also names the hosts it
reached. All are data only: the sentence around them belongs to the UI.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable

from pantaray_agents.schema.agent.base import JSONValue
from pantaray_agents.schema.tool_result import (
    ToolOutputStorageKind,
    serialize_json_tool_output,
)

SUBJECT_MAX_CHARACTERS = 120
OUTPUT_PREVIEW_MAX_CHARACTERS = 80

_ELLIPSIS = "…"
_WHITESPACE_RUN = re.compile(r"\s+")
# Encoded bytes are not a preview: a data URL or a long unbroken base64 run tells a
# reader nothing and would fill the row with noise.
_ENCODED_RUN_MIN_CHARACTERS = 48
_ENCODED_PAYLOAD = re.compile(
    rf"data:[^;\s\"]*;base64,|[A-Za-z0-9+/]{{{_ENCODED_RUN_MIN_CHARACTERS},}}={{0,2}}"
)
# Neither is a serialized object or list: a row that ends in `{ "status": "draft_updated" }`
# shows the result's shape instead of saying anything. Only prose is worth a preview.
_STRUCTURE_OPENERS = ("{", "[")
# The tools whose result reports the hosts they reached, as a top-level ``network`` list
# of ``{"host", "port", ...}`` the runtime itself writes. Only these are read: another
# tool's result can carry an outside service's data, whose ``network`` says nothing about
# where this call went.
_NETWORK_REPORTING_TOOLS = frozenset(
    {"render_html_page", "save_html_as_pdf", "browser", "bash", "run_python"}
)
# A host is named without the port its scheme reaches by default.
_DEFAULT_PORTS = frozenset({80, 443})
# `thinking` returns other readers' objections for the Action to weigh, not something said
# to the user, so its result is withheld here rather than left to depend on the shape its
# output happens to take.
_UNPREVIEWED_TOOLS = frozenset({"thinking"})

type _ArgsSubject = Callable[[dict[str, JSONValue]], str | None]


def _text(*fields: str) -> _ArgsSubject:
    """Read the first named argument that carries text."""

    def read(args: dict[str, JSONValue]) -> str | None:
        for field in fields:
            value = args.get(field)
            if isinstance(value, str) and value.strip():
                return value
        return None

    return read


def _joined(field: str) -> _ArgsSubject:
    """Read one list-of-strings argument as a single comma-separated subject."""

    def read(args: dict[str, JSONValue]) -> str | None:
        values = args.get(field)
        if not isinstance(values, list):
            return None
        items = [item for item in values if isinstance(item, str) and item.strip()]
        return ", ".join(items) or None

    return read


def _changed_paths(args: dict[str, JSONValue]) -> str | None:
    """Name the workspace files one patch touched."""

    changes = args.get("changes")
    if not isinstance(changes, list):
        return None
    paths = [
        change["path"]
        for change in changes
        if isinstance(change, dict)
        and isinstance(change.get("path"), str)
        and str(change["path"]).strip()
    ]
    return ", ".join(paths) or None


def _pattern_in_path(args: dict[str, JSONValue]) -> str | None:
    """Name what a text search looked for, and where when the caller said so."""

    pattern = _text("pattern")(args)
    if pattern is None:
        return None
    base_path = _text("base_path", "path")(args)
    return pattern if base_path is None else f"{pattern} ({base_path})"


# Only a tool whose call names what it acted on has a subject. A tool that always acts on
# the current plan or the answer being written has none, and its row falls back to the
# head of its result.
_TOOL_SUBJECTS: dict[str, _ArgsSubject] = {
    "read": _text("path"),
    "render_pdf_page": _text("path"),
    "render_html_page": _text("path"),
    "save_html_as_pdf": _text("pdf_path"),
    # navigate names the URL it opens and print the PDF it writes; every other
    # action acts on the page already open.
    "browser": _text("url", "pdf_path"),
    "list": _text("path"),
    "glob": _text("pattern"),
    "grep": _pattern_in_path,
    "bash": _text("command"),
    "run_python": _text("code"),
    "apply_patch": _changed_paths,
    "capture_screen": _text("app_name"),
    # A web_search recorded before it took several queries named one query.
    "web_search": lambda args: _joined("queries")(args) or _text("query")(args),
    "web_extract": _joined("urls"),
    "web_crawl": _text("url"),
    "memory_search": lambda args: _joined("keywords")(args) or _text("query")(args),
    "memory_sql": _text("sql"),
    "get_memory_reference": _text("local_ref_id"),
    "link_memory": _text("target_handle"),
    "unlink_memory": _text("local_ref_id"),
    "remember": _text("note"),
    "history_fetch": _joined("refs"),
    "zanei_query": _text("event_id"),
    "spawn_subagent": _text("task"),
    "send_message_to_subagent": _text("content"),
    "wait_subagents": _joined("child_process_ids"),
    "cancel_subagent": _text("child_process_id"),
    "integration_list_tools": _text("toolkit"),
    # A Composio slug names its toolkit and the action, as in GMAIL_SEND_EMAIL.
    "integration_run_tool": _text("slug"),
    "create_hook": _text("message"),
    "delete_hook": _text("hook_id"),
}


def project_tool_subject(tool_id: str, tool_args: str | None) -> str | None:
    """Name the one argument that says what this Tool step acted on."""

    read = _TOOL_SUBJECTS.get(tool_id)
    if read is None or tool_args is None:
        return None
    # agent_action_steps.tool_args carries a json_valid CHECK, so the column parses.
    payload = json.loads(tool_args)
    if not isinstance(payload, dict):
        return None
    args = payload.get("args")
    if not isinstance(args, dict):
        return None
    value = read(args)
    return None if value is None else _first_line(value, SUBJECT_MAX_CHARACTERS)


def project_tool_output_preview(
    tool_id: str, output: JSONValue, storage_kind: ToolOutputStorageKind
) -> str | None:
    """Preview the head of one prose Tool result the page can already read inline.

    A spilled action-file result stays unpreviewed: this projection reads the durable row
    only, and the reader can open the output panel for the whole body. A structured result
    stays unpreviewed too, because its serialization says nothing the row can use, and a
    tool whose result is hidden reasoning is never previewed at all.
    """

    if tool_id in _UNPREVIEWED_TOOLS or storage_kind != "inline_json" or output is None:
        return None
    text = output if isinstance(output, str) else serialize_json_tool_output(output)
    collapsed = _WHITESPACE_RUN.sub(" ", text).strip()
    if not collapsed or collapsed.startswith(_STRUCTURE_OPENERS):
        return None
    # Look for encoded bytes before cutting, and far enough past the cut that a run
    # beginning inside the preview is still whole enough to match: a run that starts late
    # keeps too few characters after truncation to reach the pattern's minimum length.
    lookahead = OUTPUT_PREVIEW_MAX_CHARACTERS + _ENCODED_RUN_MIN_CHARACTERS
    if _ENCODED_PAYLOAD.search(collapsed[:lookahead]):
        return None
    if len(collapsed) > OUTPUT_PREVIEW_MAX_CHARACTERS:
        return collapsed[:OUTPUT_PREVIEW_MAX_CHARACTERS] + _ELLIPSIS
    return collapsed


def project_tool_network_hosts(tool_id: str, output: JSONValue) -> tuple[str, ...]:
    """Name, once each and in the order reached, the hosts one Tool step reached.

    A result spilled whole keeps its ``network`` beside the reference.
    """

    if tool_id not in _NETWORK_REPORTING_TOOLS or not isinstance(output, dict):
        return ()
    network = output.get("network")
    if not isinstance(network, list):
        return ()
    # A dict keeps the first-reached order while dropping repeats.
    hosts: dict[str, None] = {}
    for contacted in network:
        if isinstance(contacted, dict) and isinstance(
            host := contacted.get("host"), str
        ):
            port = contacted.get("port")
            hosts.setdefault(host if port in _DEFAULT_PORTS else f"{host}:{port}", None)
    return tuple(hosts)


def project_tool_hook_id(tool_id: str, output: JSONValue) -> str | None:
    """The schedule one create_hook step saved, as its result names it; a step that
    saved none, a denied one included, names none."""

    if tool_id != "create_hook" or not isinstance(output, dict):
        return None
    hook_id = output.get("hook_id")
    return hook_id if isinstance(hook_id, str) else None


def _first_line(value: str, limit: int) -> str | None:
    """Keep the first line, and say with an ellipsis that the rest was cut."""

    head, _, rest = value.strip().partition("\n")
    collapsed = _WHITESPACE_RUN.sub(" ", head).strip()
    if not collapsed:
        return None
    if len(collapsed) > limit:
        return collapsed[:limit] + _ELLIPSIS
    return collapsed + _ELLIPSIS if rest.strip() else collapsed


__all__ = [
    "OUTPUT_PREVIEW_MAX_CHARACTERS",
    "SUBJECT_MAX_CHARACTERS",
    "project_tool_hook_id",
    "project_tool_network_hosts",
    "project_tool_output_preview",
    "project_tool_subject",
]
