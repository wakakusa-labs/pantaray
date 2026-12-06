"""The thinking tool: one independent reading of the work per viewpoint.

Each viewpoint is one model call with a fresh context, so a reader sees only the
material and the question, never the Action's own reasoning. Files are read by
the read tool's own executor under the read tool's own access check, so a path
the Action may not read (a secret, a folder outside its scope) is refused here
exactly as there.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import cast

from pantaray_agents.agents.action_agent.runtime.handlers.tool_args import (
    ToolArgs,
    optional_string_arg,
    optional_string_list_arg,
    require_string_arg,
    require_string_list_arg,
)
from pantaray_agents.agents.action_agent.runtime.tool_attachments import (
    ToolAttachment,
    coerce_tool_attachments,
    collect_prompt_file_inputs,
)
from pantaray_agents.agents.action_agent.services.token_accounting_service import (
    StateTokenSink,
)
from pantaray_agents.agents.action_agent.tools import ToolDefinition
from pantaray_agents.local_runtime.runtime.bootstrap import read_local_runtime_db_config
from pantaray_agents.local_runtime.runtime.utc_timestamps import now_utc_iso
from pantaray_agents.local_runtime.tooling.brokering.broker import checked_read_scope
from pantaray_agents.local_runtime.tooling.brokering.broker_common import (
    READ_TOOL_ID,
    load_broker_context,
)
from pantaray_agents.local_runtime.tooling.brokering.broker_direct_read import (
    run_read_executor,
)
from pantaray_agents.schema.agent.base import JSONValue
from pantaray_agents.tools.files.read_contract import ReadToolArgs

from .broker_tools import broker_caller
from .shared import ThinkingFile, ThinkingPayload, UnprojectedToolExecutionResult

# The one place the readers' rules live. Each rule says why, so a reader can
# apply it to work no rule anticipated.
READER_SYSTEM_INSTRUCTION = """\
You read someone else's work through one assigned viewpoint and report what that \
reader would object to or find missing. The author decides what to change; your \
reading is one input to that decision.

- Stay in the viewpoint. Judge by what that reader knows, needs and cares about, \
not by what the author meant: the author can already see their own intent, and \
what they cannot see is how it lands on someone else.
- Work from the material. The files are the work itself and its sources. Point \
to the exact part each point concerns, quoting it in its own language, so the \
author can find and fix it. When something the reader needs is absent, say it is \
missing rather than assume it, because an assumed answer hides the gap.
- Report objections and oversights only, the most consequential first. Leave out \
praise and points the material already handles: the author already knows what \
works, and filler buries what matters.
- For each point, say why this reader would react that way and what would \
resolve it.
- If this reader would have no material objection, say so plainly. An invented \
objection costs the author a wasted revision.

Write plain text in English. Do not use special tags."""


async def run_thinking_tool(
    agent,
    step_id: str,
    tool_def: ToolDefinition,
    args: ToolArgs,
    state,
    *,
    sink: StateTokenSink,
) -> UnprojectedToolExecutionResult:
    started_at = now_utc_iso()
    viewpoints = require_string_list_arg(args, "viewpoints")
    question = require_string_arg(args, "question")
    paths = optional_string_list_arg(args, "files") or []
    context_text = optional_string_arg(args, "context") or ""

    material = await _read_material(state, paths)
    shared_prompt = _shared_prompt(
        sections=material.sections, context_text=context_text
    )
    file_inputs = collect_prompt_file_inputs(
        prompt=shared_prompt, owners=[{"attachments": material.attachments}]
    )

    async def read_through(viewpoint: str) -> str:
        # A runner per reading: a runner keeps the last call's thoughts.
        runner = agent.create_tool_llm_runner(tool_id=tool_def.tool_id)
        text = await runner.generate_text(
            prompt=(
                f"{shared_prompt}## Your viewpoint\n{viewpoint}\n\n"
                f"## Question\n{question}\n"
            ),
            sink=sink,
            system_instruction=READER_SYSTEM_INSTRUCTION,
            file_inputs=file_inputs,
            stage=f"tool::{tool_def.tool_id}",
        )
        return text.strip()

    usage_before = sink.delta
    readings = [asyncio.ensure_future(read_through(view)) for view in viewpoints]
    try:
        texts = await asyncio.gather(*readings)
    except BaseException:
        # A failed reading fails the call as itself (a budget stop stays a budget
        # stop) and ends the others: a partial set would pass for the whole.
        for reading in readings:
            reading.cancel()
        await asyncio.gather(*readings, return_exceptions=True)
        raise
    usage_after = sink.delta

    payload: ThinkingPayload = {
        "readings": [
            {"viewpoint": viewpoint, "text": text}
            for viewpoint, text in zip(viewpoints, texts, strict=True)
        ],
        "files": material.files,
    }
    output = cast(dict[str, JSONValue], payload)
    if material.output_entries:
        # The durable output names each kept image, so the conversation shows it
        # and deleting the conversation deletes it, as with a read call.
        output["attachments"] = material.output_entries
    return UnprojectedToolExecutionResult(
        step_id=step_id,
        tool_id=tool_def.tool_id,
        status="success",
        started_at=started_at,
        completed_at=now_utc_iso(),
        output=output,
        attachments=material.attachments or None,
        prompt_tokens=(usage_after.prompt_tokens or 0)
        - (usage_before.prompt_tokens or 0),
        completion_tokens=(usage_after.completion_tokens or 0)
        - (usage_before.completion_tokens or 0),
    )


@dataclass(frozen=True, slots=True)
class _Material:
    sections: list[str] = field(default_factory=list)
    files: list[ThinkingFile] = field(default_factory=list)
    # The images, as the model request reads them and as the output names them.
    attachments: list[ToolAttachment] = field(default_factory=list)
    output_entries: list[JSONValue] = field(default_factory=list)


async def _read_material(state, paths: list[str]) -> _Material:
    """Read each file as the read tool would, under the read tool's access check."""

    material = _Material()
    if not paths:
        return material
    manifest_id, execution_session_id, user_id, actor_process_id = broker_caller(state)
    db_path, busy_timeout_ms = read_local_runtime_db_config()
    scope = checked_read_scope(
        load_broker_context(
            db_path=db_path,
            busy_timeout_ms=busy_timeout_ms,
            tool_id=READ_TOOL_ID,
            path_access_kind="read",
            user_id=user_id,
            actor_process_id=actor_process_id,
            manifest_id=manifest_id,
            execution_session_id=execution_session_id,
        )
    )
    for path in paths:
        outcome = await asyncio.to_thread(
            run_read_executor,
            scope=scope,
            request=ReadToolArgs(path=path),
            user_id=user_id,
        )
        output = cast(dict[str, JSONValue], outcome.output)
        images = coerce_tool_attachments(list(outcome.attachments))
        material.attachments.extend(images)
        entries = output.get("attachments")
        if isinstance(entries, list):
            material.output_entries.extend(entries)
        shown_path = str(output.get("path", path))
        material.files.append(
            {"path": shown_path, "truncated": output.get("truncated") is True}
        )
        material.sections.append(_render_file(shown_path, output, images))
    return material


def _render_file(
    path: str, output: dict[str, JSONValue], images: list[ToolAttachment]
) -> str:
    """One file as the readers see it: the read result's text, with its limits."""

    details = {
        key: value
        for key, value in output.items()
        if key not in {"path", "content", "attachments"}
    }
    parts = [f"### {path}", json.dumps(details, ensure_ascii=False)]
    parts.extend(image["ref"] for image in images)
    content = output.get("content")
    if isinstance(content, str) and content:
        parts.append(content)
    return "\n".join(parts)


def _shared_prompt(*, sections: list[str], context_text: str) -> str:
    """What every reader is given before its own viewpoint and the question."""

    parts = []
    if sections:
        parts.append("## Material\n" + "\n\n".join(sections))
    if context_text.strip():
        parts.append(f"## Context from the author\n{context_text.strip()}")
    return "".join(f"{part}\n\n" for part in parts)
