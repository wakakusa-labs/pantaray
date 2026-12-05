"""The thinking tool: other readers' objections to the work, each through one viewpoint."""

from __future__ import annotations

from pantaray_agents.tools.contract import ToolConcurrency

from .base import (
    InputSpec,
    ToolDefinition,
    ToolGuideSpec,
    ToolSpec,
    field_spec,
    tool_execution_policy,
)

THINKING_TOOL_ID = "thinking"
# Each viewpoint is its own high-effort model call, and they all run at once.
THINKING_MAX_VIEWPOINTS = 4
# Every reader is sent every file whole. One file is at most one `read` page
# (50 KB of text, up to about 20,000 tokens of Japanese), so six keep the
# material near 120,000 tokens, under the 200,000-272,000 input tokens of the
# models an Action runs on, with room left for the reader's own reasoning.
THINKING_MAX_FILES = 6

THINKING_TOOL = ToolDefinition.from_spec(
    ToolSpec(
        tool_id=THINKING_TOOL_ID,
        name="Deep Thought",
        description=(
            "Have the work read through other people's eyes and get back what each "
            "reader would object to or find missing."
        ),
        guide=ToolGuideSpec(
            what=(
                "Each viewpoint is a separate reader with a fresh context: it sees "
                "only the files, context and question you pass, never this "
                "conversation or your reasoning. That is what lets it catch what you "
                "have stopped seeing. It returns objections and oversights, not a "
                "verdict; you decide what to change. Use spawn_subagent instead when "
                "the other eyes must also investigate (search, run, browse)."
            ),
            when=(
                "Before you settle a direction or finish work that someone will "
                "receive (a proposal, a message, a plan, a design, a document, "
                "code), when how its recipient will react matters, and when you are "
                "stuck going around the same ideas. Pick the readers whose reaction "
                "decides whether the work succeeds: the person who receives it, "
                "someone who would argue against it, an expert from another field, "
                "a first-time reader. Skip it for lookups, routine steps, and work "
                "whose result you can check directly."
            ),
            pitfalls=(
                "Pass the work and its source material as files so the readers judge "
                "the real thing; a summary carries your framing and hides what you "
                "missed. Do not put your conclusion, preferred option, or "
                "self-assessment in the question or context: a reader who is told "
                "the answer tends to agree with it. Files are read as `read` reads "
                "them, with the same access, one call of it per file: a longer file "
                "is cut, and the result marks it truncated. Images are seen as "
                "images; a PDF or Office file as its extracted text. At most "
                f"{THINKING_MAX_FILES} files per call, since every reader is sent "
                "every file: pass the work and the sources that bear on the "
                "question, and put a separate question with its own files in a "
                "separate call."
            ),
        ),
        concurrency=ToolConcurrency("sequential"),
        execution_policy=tool_execution_policy(
            intent_class="read_only",
            # A high-effort reading of whole files can take minutes; a sequential
            # call runs until it finishes or the Action is stopped.
            default_timeout_ms=None,
        ),
        input_spec=InputSpec(
            fields=(
                field_spec(
                    name="viewpoints",
                    schema={
                        "type": "array",
                        "items": {"type": "string", "minLength": 1},
                        "minItems": 1,
                        "maxItems": THINKING_MAX_VIEWPOINTS,
                    },
                    required=True,
                    description=(
                        "Whose eyes to read through, one reader per entry: who they "
                        "are, what they know, and what they care about. Each reads "
                        "independently, at the same time."
                    ),
                ),
                field_spec(
                    name="question",
                    schema={"type": "string", "minLength": 1},
                    required=True,
                    description=(
                        "What the readers should examine, stated neutrally, without "
                        "your conclusion."
                    ),
                ),
                field_spec(
                    name="files",
                    schema={
                        "type": "array",
                        "items": {"type": "string", "minLength": 1},
                        "maxItems": THINKING_MAX_FILES,
                    },
                    description=(
                        "Paths of the work and its source material, as `read` takes "
                        f"them; at most {THINKING_MAX_FILES}."
                    ),
                ),
                field_spec(
                    name="context",
                    schema={"type": "string"},
                    description=(
                        "Facts the readers need that the files do not hold: who the "
                        "work is for, the situation, the constraints."
                    ),
                ),
            )
        ),
        output_schema={
            "type": "object",
            "properties": {
                "readings": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "viewpoint": {"type": "string"},
                            "text": {"type": "string"},
                        },
                        "required": ["viewpoint", "text"],
                        "additionalProperties": False,
                    },
                },
                "files": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "truncated": {
                                "type": "boolean",
                                "description": (
                                    "True when the readers saw only the first part."
                                ),
                            },
                        },
                        "required": ["path", "truncated"],
                        "additionalProperties": False,
                    },
                },
                # The images the readers saw, kept as `read` keeps one.
                "attachments": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "type": {"type": "string", "enum": ["file"]},
                            "source_kind": {
                                "type": "string",
                                "enum": ["local_image_blob"],
                            },
                            "mime_type": {"type": "string"},
                            "path": {"type": "string"},
                            "storage_path": {"type": "string"},
                            "ref": {"type": "string"},
                            "byte_size": {"type": "integer"},
                        },
                        "required": [
                            "type",
                            "source_kind",
                            "mime_type",
                            "path",
                            "storage_path",
                            "ref",
                            "byte_size",
                        ],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["readings", "files"],
            "additionalProperties": False,
        },
    )
)
