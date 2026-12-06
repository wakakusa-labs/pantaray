from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

from pantaray_agents.agents.artifact_react import COMPLETED_TOOL_NAME
from pantaray_agents.agents.core.llm_file_inputs import tool_image_file_input
from pantaray_agents.agents.core.mixins.llm_tool_use_mixin import (
    ActionTurnReply,
    LlmToolUseMixin,
)
from pantaray_agents.agents.core.mixins.llm_usage import CountingSink
from pantaray_agents.agents.core.tool_llm_runner import ToolLlmRunner
from pantaray_agents.agents.memory_file_editor.runner import (
    MemoryFileEditorRunInput,
    run_memory_file_editor,
    run_memory_file_editor_until,
)
from pantaray_agents.agents.memory_file_editor.tools import (
    APPLY_PATCH_TOOL_NAME,
    DELETE_MEMORY_FILE_TOOL_NAME,
    LINK_MEMORY_TOOL_NAME,
    MOVE_MEMORY_FILE_TOOL_NAME,
    READ_FILE_TOOL_NAME,
    SEARCH_FILES_TOOL_NAME,
    UNLINK_MEMORY_TOOL_NAME,
    WRITE_FILE_TOOL_NAME,
)
from pantaray_agents.agents.suggestion_agent.react import SUGGESTION_TOOL_IDS
from pantaray_agents.conversation.loop import (
    Continue,
    ConversationRequest,
    Finish,
    SendTurn,
)
from pantaray_agents.local_runtime.runtime.help_outcomes import (
    ContinuableWork,
    DueOutcome,
    LookBackResult,
    NextStepHandOff,
    OutcomeStatus,
)
from pantaray_agents.local_runtime.runtime.utc_timestamps import (
    format_utc_iso,
    parse_utc_iso,
)
from pantaray_agents.local_runtime.tooling.agent_experience import (
    HISTORY_FETCH_TOOL_NAME,
    LIST_ACTION_STEPS_TOOL_NAME,
    SEARCH_ACTION_STEPS_TOOL_NAME,
)
from pantaray_agents.local_runtime.tooling.tool_result_storage import (
    store_run_tool_result,
)
from pantaray_agents.schema.agent.action_message import (
    ACTION_MESSAGE_CONTENT_MAX_CODEPOINTS,
)
from pantaray_agents.schema.agent.base import JSONValue
from pantaray_agents.schema.agent.memory_update import MemoryUpdateContext
from pantaray_agents.tools.contract import (
    ReactToolDefinition,
    resolve_react_tool_definitions,
)
from pantaray_agents.tools.files.read_only_tools import build_saved_result_read_tool
from pantaray_agents.tools.memory.retrieval import (
    GET_MEMORY_REFERENCE_TOOL_NAME,
    MEMORY_SEARCH_TOOL_NAME,
)
from pantaray_agents.tools.memory.sql_tool import MEMORY_SQL_TOOL_NAME
from pantaray_agents.utils.local_time import (
    describe_local_time,
    describe_utc_timestamp,
    local_time_note,
    local_zone_name,
)
from pantaray_agents.utils.prompt_loader import PromptConfig, prompt_loader
from pantaray_llm.contracts.tool_use import LlmToolDefinition
from pantaray_llm.profiles import MEMORY_UPDATE_PROFILE_ID

# One run may touch three memory categories, and each edit costs a read of the
# target file first. The Agent Experience run needed 10 turns / 16 tool calls for
# a single category, so this starts at roughly three times that budget. No
# measurement exists yet; tighten it once real runs report their tool-call counts.
# Writing an endeavor's big picture searches its history first, which doubles it.
MEMORY_UPDATE_MAX_LLM_TURNS = 60
MEMORY_UPDATE_MAX_TOOL_CALLS = 96
# The look-back at due suggestions and Actions that follows an update has its
# own bound: a few reads per item, at most MAX_OUTCOMES_PER_RUN of them, and the
# edits that record what they changed, each finding in the endeavor's insights
# file and the big picture's summary beside it. As a run of its own it first
# reads the memory it edits: replays with five due items took 44-52 turns and
# 44-52 tool calls before it read the sources outside memory, which add about
# six reads per item (mail, meeting notes, files, the web). The limits set for
# five items are doubled for ten. Stopping at the limit discards the
# look-back's edits; widen again when real runs stop at it.
OUTCOMES_PROMPT_NAME = "memory_update_outcomes"
OUTCOMES_PROMPT_VERSION = "1.5"
OUTCOMES_MAX_LLM_TURNS = 240
OUTCOMES_MAX_TOOL_CALLS = 288
# The research tools' file read, which the look-back reads its saved results by.
_RESEARCH_READ_TOOL_NAME = "read"
# The look-back's `completed` arguments: where it left each due item, and the
# next step it hands to one item's conversation, if any.
OUTCOMES_ARG = "outcomes"
HAND_OFF_ARG = "hand_off"
_HAND_OFF_TEXT_FIELDS = ("goal", "criteria", "facts", "not_to_use", "deliverable")
# A consolidation writes its one file whole, then may rewrite it after a refused
# ref or to shrink it further, and ends with `completed`. Replays of 24-145k
# character files took 1-6 rewrites and up to 7 turns; widen these if real runs
# stop at the limit with a rewrite still needed.
MEMORY_CONSOLIDATION_MAX_LLM_TURNS = 10
MEMORY_CONSOLIDATION_MAX_TOOL_CALLS = 8
MEMORY_CONSOLIDATION_PROMPT_NAME = "memory_consolidation"
MEMORY_CONSOLIDATION_PROMPT_VERSION = "1.1"


@dataclass(frozen=True, slots=True)
class MemoryUpdateAgentResult:
    applied_memory_request_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MemoryConsolidationRequest:
    """One oversized memory file, or Agent Experience, consolidated on its own."""

    run_id: str
    prompt_name: str
    path: str
    content: str
    limit_chars: int
    # The user's local date, which tells a passed deadline from a coming one.
    today: str


@dataclass(frozen=True, slots=True)
class OutcomesLookBackRequest:
    """The due items one look-back judges, on the memory it opens."""

    run_id: str
    due: tuple[DueOutcome, ...]
    # The conversation each due item's next step can be handed to, by item id.
    continuable: Mapping[str, ContinuableWork]
    now: datetime
    memory_file_manifest: str
    new_experience_ids: tuple[str, ...]
    draft_revision: str


def memory_update_sections(memory_update_system_instruction: str) -> dict[str, str]:
    """Each section of the Memory update system instruction by its placeholder:
    `{what_facts_hold}` for "## What facts hold".

    Another memory prompt reads a section in place of its placeholder, so a
    rule the two share has one place and cannot drift apart.
    """

    sections: dict[str, str] = {}
    for chunk in ("\n\n" + memory_update_system_instruction).split("\n\n## ")[1:]:
        heading = chunk.split("\n", 1)[0]
        sections["{" + heading.lower().replace(" ", "_") + "}"] = f"## {chunk}".rstrip()
    return sections


class MemoryUpdateAgent(LlmToolUseMixin, ToolLlmRunner):
    """ReAct editor for one user's Fact, Insight and Agent Experience memory."""

    PROMPT_NAME = "memory_update"
    PROMPT_VERSION = "1.10"
    TOOL_IDS = (
        READ_FILE_TOOL_NAME,
        SEARCH_FILES_TOOL_NAME,
        APPLY_PATCH_TOOL_NAME,
        WRITE_FILE_TOOL_NAME,
        LINK_MEMORY_TOOL_NAME,
        UNLINK_MEMORY_TOOL_NAME,
        MOVE_MEMORY_FILE_TOOL_NAME,
        DELETE_MEMORY_FILE_TOOL_NAME,
        MEMORY_SEARCH_TOOL_NAME,
        GET_MEMORY_REFERENCE_TOOL_NAME,
        MEMORY_SQL_TOOL_NAME,
        LIST_ACTION_STEPS_TOOL_NAME,
        SEARCH_ACTION_STEPS_TOOL_NAME,
        HISTORY_FETCH_TOOL_NAME,
    )

    def __init__(
        self,
        *,
        client: object,
        llm_config: dict[str, object],
    ) -> None:
        self._prompt_config: PromptConfig = prompt_loader.load_config(self.PROMPT_NAME)
        super().__init__(
            client=client,
            llm_config=llm_config,
            default_system_instruction=self._prompt_config.system_instruction or "",
            error_code_prefix="MEMORY_UPDATE",
            llm_inference_profile_id=MEMORY_UPDATE_PROFILE_ID,
        )

    async def update(
        self,
        context: MemoryUpdateContext,
        *,
        tool_definitions: tuple[ReactToolDefinition, ...],
        required_fixes: Callable[[], str],
        tool_results_path: Path,
        db_path: Path,
    ) -> MemoryUpdateAgentResult:
        selected_tools = resolve_react_tool_definitions(
            definitions=tool_definitions,
            tool_ids=_offered(tool_definitions, self.TOOL_IDS),
        )
        initial_prompt = self._prompt_config.prompt.format(
            short_term_insights=context.short_term_insights or "- none",
            action_turns=context.action_turns or "- none",
            memory_requests=context.memory_requests or "- none",
            session_memories=context.session_memories or "- none",
            chat_messages=context.chat_messages or "- none",
            suggestion_feedback=context.suggestion_feedback or "- none",
            local_time_note=context.local_time_note,
            memory_file_manifest=context.memory_file_manifest,
            facts_index=context.facts_index or "- none",
            insights_index=context.insights_index or "- none",
            overview_request=context.overview_request,
            workspace_context_prompt=context.workspace_context_prompt or "- none",
            new_experience_ids="\n".join(
                f"- {item}" for item in context.new_experience_ids
            )
            or "- none",
            draft_revision=context.draft_revision,
        )
        # The prompt's last paragraph leads the conversation, which a request
        # needs at least one item of; the rest is the request's own message.
        head, _, task = initial_prompt.rstrip().rpartition("\n\n")
        sink = CountingSink()
        save_result, read_saved_results = saved_results_for_run(
            tool_results_path=tool_results_path, db_path=db_path
        )
        applied = await run_memory_file_editor(
            MemoryFileEditorRunInput(
                run_id=context.run_id,
                save_result=save_result,
                read_saved_results=read_saved_results,
                tool_definitions=selected_tools,
                prompt=head,
                task=task,
                system_instruction=self._prompt_config.system_instruction or "",
                send=self._sender(sink, stage="memory_update"),
                usage=lambda: sink.delta,
                max_turns=MEMORY_UPDATE_MAX_LLM_TURNS,
                max_tool_calls=MEMORY_UPDATE_MAX_TOOL_CALLS,
                required_fixes=required_fixes,
                memory_request_ids=context.memory_request_ids,
            )
        )
        return MemoryUpdateAgentResult(applied_memory_request_ids=applied)

    async def look_back_on_outcomes(
        self,
        request: OutcomesLookBackRequest,
        *,
        tool_definitions: tuple[ReactToolDefinition, ...],
        required_fixes: Callable[[], str],
        tool_results_path: Path,
        db_path: Path,
    ) -> LookBackResult:
        """Write what the due items changed into the memory the tools edit, in
        a conversation of its own; returns where it left each item and the next
        step it hands on, if any."""

        config = prompt_loader.load_config(OUTCOMES_PROMPT_NAME)
        initial_prompt = config.prompt.format(
            local_time_note=local_time_note(local_zone_name()),
            now=describe_local_time(request.now, None),
            due=json.dumps(
                [
                    _due_item(item, request.continuable.get(item.item_id))
                    for item in request.due
                ],
                ensure_ascii=False,
                indent=1,
            ),
            memory_file_manifest=request.memory_file_manifest,
            new_experience_ids="\n".join(
                f"- {item}" for item in request.new_experience_ids
            )
            or "- none",
            draft_revision=request.draft_revision,
        )
        head, _, task = initial_prompt.rstrip().rpartition("\n\n")
        sink = CountingSink()
        today = request.now.astimezone().date()
        return await run_memory_file_editor_until(
            MemoryFileEditorRunInput(
                run_id=request.run_id,
                save_result=_saver(tool_results_path),
                # The research `read`, which reads the saved results too.
                read_saved_results=resolve_react_tool_definitions(
                    definitions=tool_definitions, tool_ids=(_RESEARCH_READ_TOOL_NAME,)
                )[0],
                tool_definitions=resolve_react_tool_definitions(
                    definitions=tool_definitions,
                    tool_ids=_offered(tool_definitions, OUTCOMES_TOOL_IDS),
                ),
                prompt=head,
                task=task,
                system_instruction=self._with_shared_sections(
                    config.system_instruction or ""
                ),
                send=self._sender(sink, stage="memory_outcomes_look_back"),
                usage=lambda: sink.delta,
                max_turns=OUTCOMES_MAX_LLM_TURNS,
                max_tool_calls=OUTCOMES_MAX_TOOL_CALLS,
                required_fixes=required_fixes,
            ),
            ending_tool=_look_back_completed_tool(
                request.due, continuable=tuple(request.continuable)
            ),
            judge=lambda arguments: judge_look_back(
                arguments,
                due=request.due,
                continuable=frozenset(request.continuable),
                today=today,
            ),
        )

    async def consolidate(
        self,
        request: MemoryConsolidationRequest,
        *,
        tool_definitions: tuple[ReactToolDefinition, ...],
        tool_results_path: Path,
        db_path: Path,
    ) -> None:
        """Rewrite one file through the given tools; the caller judges the result."""

        config = prompt_loader.load_config(request.prompt_name)
        initial_prompt = config.prompt.format(
            today=request.today,
            path=request.path,
            characters=len(request.content),
            limit_chars=request.limit_chars,
            content=request.content,
        )
        head, _, task = initial_prompt.rstrip().rpartition("\n\n")
        sink = CountingSink()
        save_result, read_saved_results = saved_results_for_run(
            tool_results_path=tool_results_path, db_path=db_path
        )
        await run_memory_file_editor(
            MemoryFileEditorRunInput(
                run_id=request.run_id,
                save_result=save_result,
                read_saved_results=read_saved_results,
                tool_definitions=tool_definitions,
                prompt=head,
                task=task,
                system_instruction=self._with_shared_sections(
                    config.system_instruction or ""
                ),
                send=self._sender(sink, stage="memory_consolidation"),
                usage=lambda: sink.delta,
                max_turns=MEMORY_CONSOLIDATION_MAX_LLM_TURNS,
                max_tool_calls=MEMORY_CONSOLIDATION_MAX_TOOL_CALLS,
                # It rewrites one file and can neither remove nor move one; the
                # caller judges the rewrite.
                required_fixes=lambda: "",
            )
        )

    def _with_shared_sections(self, system_instruction: str) -> str:
        for placeholder, section in memory_update_sections(
            self._prompt_config.system_instruction or ""
        ).items():
            system_instruction = system_instruction.replace(placeholder, section)
        return system_instruction

    def _sender(self, sink: CountingSink, *, stage: str) -> SendTurn:
        async def send(request: ConversationRequest) -> ActionTurnReply:
            return await self._generate_llm_action_turn(
                sink=sink,
                prompt=request.prompt,
                tools=request.tools,
                max_parallel_tool_calls=request.max_parallel_tool_calls,
                system_instruction=request.system_instruction,
                # The images the look-back's reads show, read from their files
                # when sent, as a Suggestion's research sends them.
                file_inputs=[tool_image_file_input(image) for image in request.images],
                conversation=request.conversation,
                stage=stage,
            )

        return send


# The look-back also reads what the records point to outside memory with a
# Suggestion's research tools; `read` among them is the run's read of its saved
# results. Its own memory search and SQL stay the editor's.
OUTCOMES_TOOL_IDS: tuple[str, ...] = (
    *MemoryUpdateAgent.TOOL_IDS,
    *(
        tool_id
        for tool_id in SUGGESTION_TOOL_IDS
        if tool_id not in MemoryUpdateAgent.TOOL_IDS
        and tool_id != _RESEARCH_READ_TOOL_NAME
    ),
)


def _offered(
    tool_definitions: tuple[ReactToolDefinition, ...], tool_ids: tuple[str, ...]
) -> tuple[str, ...]:
    # A run without an Action terminal has no Action history to read, and one
    # without a connected app no integration tools, so those are absent rather
    # than empty.
    available = {definition.name for definition in tool_definitions}
    return tuple(item for item in tool_ids if item in available)


def _due_item(item: DueOutcome, work: ContinuableWork | None) -> JSONValue:
    shown: dict[str, JSONValue] = {
        "kind": item.kind,
        f"{item.kind}_id": item.item_id,
        "delivered_at": describe_utc_timestamp(item.delivered_at),
        "expectation": item.expectation,
    }
    if item.source_suggestion_id is not None:
        shown["source_suggestion_id"] = item.source_suggestion_id
    if item.expected_by is not None:
        # Stored as the end of the local day it was given as.
        ends = parse_utc_iso(item.expected_by).astimezone() - timedelta(seconds=1)
        shown["expected_by"] = ends.date().isoformat()
    if work is not None:
        shown["can_hand_off"] = True
        if work.last_hand_off is not None:
            shown["last_hand_off"] = {
                "sent_at": describe_utc_timestamp(work.last_hand_off.at),
                "message": work.last_hand_off.message,
            }
    return shown


def _look_back_completed_tool(
    due: tuple[DueOutcome, ...], *, continuable: tuple[str, ...]
) -> LlmToolDefinition:
    # Offered only when an item has a conversation to take a step.
    hand_off: dict[str, JSONValue] = (
        {HAND_OFF_ARG: _hand_off_schema(continuable)} if continuable else {}
    )
    return LlmToolDefinition(
        name=COMPLETED_TOOL_NAME,
        description=(
            "Finish once every due item's finding is written, with where each "
            "item stands."
        ),
        parameters={
            "type": "object",
            "additionalProperties": False,
            "required": [OUTCOMES_ARG],
            "properties": {
                **hand_off,
                OUTCOMES_ARG: {
                    "type": "array",
                    "description": "One entry for every item in `due`.",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["item_id", "status", "expected_by"],
                        "properties": {
                            "item_id": {
                                "type": "string",
                                "enum": [item.item_id for item in due],
                                "description": "Its suggestion_id or action_id.",
                            },
                            "status": {"type": "string", "enum": ["settled", "open"]},
                            "expected_by": {
                                "type": ["string", "null"],
                                "format": "date",
                                "description": (
                                    "For an open item, the local date "
                                    "(YYYY-MM-DD), today or later, by which its "
                                    "outcome should be known; null when settled."
                                ),
                            },
                        },
                    },
                },
            },
        },
    )


def _hand_off_schema(continuable: tuple[str, ...]) -> JSONValue:
    text: dict[str, JSONValue] = {"type": "string", "minLength": 1}
    return {
        "type": "object",
        "additionalProperties": False,
        "description": (
            "The one next step to hand to the conversation of an item with "
            "`can_hand_off`; leave it out when no step should be handed on."
        ),
        "required": ["item_id", *_HAND_OFF_TEXT_FIELDS, "due"],
        "properties": {
            "item_id": {"type": "string", "enum": list(continuable)},
            "goal": {**text, "description": "What the step achieves for the aim."},
            "criteria": {
                **text,
                "description": (
                    "What whoever receives the result judges it by, each with "
                    "its source."
                ),
            },
            "facts": {
                **text,
                "description": "The facts the work can rely on, each with its source.",
            },
            "not_to_use": {
                **text,
                "description": (
                    "Facts that are unconfirmed, outdated or must not be used, "
                    "and why; 'none' when there are none."
                ),
            },
            "deliverable": {
                **text,
                "description": "What to make, and when it is complete.",
            },
            "due": {
                "type": "string",
                "format": "date",
                "description": "The local date (YYYY-MM-DD), today or later, it is due.",
            },
        },
    }


def judge_look_back(
    arguments: Mapping[str, JSONValue],
    *,
    due: tuple[DueOutcome, ...],
    continuable: frozenset[str],
    today: date,
) -> Finish[LookBackResult] | Continue:
    """The look-back's `completed`: each due item's status, and the next step
    it hands on, if any."""

    statuses = judge_outcome_statuses(arguments, due=due, today=today)
    if isinstance(statuses, Continue):
        return statuses
    value = arguments.get(HAND_OFF_ARG)
    if value is None:
        return Finish(LookBackResult(statuses=statuses.value, hand_off=None))
    fields: dict[str, JSONValue] = value if isinstance(value, dict) else {}
    item_id = fields.get("item_id")
    if not isinstance(item_id, str) or item_id not in continuable:
        return Continue(
            f"`{HAND_OFF_ARG}` goes to an item with `can_hand_off`; {item_id!r} "
            "is not one."
        )
    texts = {
        name: text.strip() if isinstance(text := fields.get(name), str) else ""
        for name in _HAND_OFF_TEXT_FIELDS
    }
    day = _local_date(fields.get("due"))
    if not all(texts.values()) or day is None or day < today:
        return Continue(
            f"`{HAND_OFF_ARG}` needs {', '.join(_HAND_OFF_TEXT_FIELDS)} written "
            f"out and `due`, a date (YYYY-MM-DD) from today, {today.isoformat()}, on."
        )
    hand_off = NextStepHandOff(
        item_id=item_id,
        goal=texts["goal"],
        criteria=texts["criteria"],
        facts=texts["facts"],
        not_to_use=texts["not_to_use"],
        deliverable=texts["deliverable"],
        due=day,
    )
    if len(hand_off.message()) > ACTION_MESSAGE_CONTENT_MAX_CODEPOINTS:
        return Continue(f"`{HAND_OFF_ARG}` is too long for one message; shorten it.")
    return Finish(LookBackResult(statuses=statuses.value, hand_off=hand_off))


def judge_outcome_statuses(
    arguments: Mapping[str, JSONValue],
    *,
    due: tuple[DueOutcome, ...],
    today: date,
) -> Finish[tuple[OutcomeStatus, ...]] | Continue:
    """Where the look-back's `completed` leaves each due item, in `due` order.

    An entry given twice takes the later. An open item's date may be today: it
    is kept as the end of that local day, still after this run's range, so a
    later run's range holds it; an earlier date would fall in none.
    """

    entries = arguments.get(OUTCOMES_ARG)
    if not isinstance(entries, list):
        return Continue(f"`{OUTCOMES_ARG}` must list one entry per item in `due`.")
    by_id = {item.item_id: item for item in due}
    recorded: dict[str, OutcomeStatus] = {}
    for entry in entries:
        fields: dict[str, JSONValue] = entry if isinstance(entry, dict) else {}
        item_id = fields.get("item_id")
        item = by_id.get(item_id) if isinstance(item_id, str) else None
        if item is None:
            return Continue(f"{item_id!r} is not the id of an item in `due`.")
        status, expected_by = fields.get("status"), fields.get("expected_by")
        if status == "settled" and expected_by is None:
            recorded[item.item_id] = OutcomeStatus(
                kind=item.kind, item_id=item.item_id, expected_by=None
            )
            continue
        day = _local_date(expected_by) if status == "open" else None
        if day is None or day < today:
            return Continue(
                f"{item.item_id}: a settled item has `expected_by` null; an open "
                f"one has a date (YYYY-MM-DD) from today, {today.isoformat()}, on."
            )
        recorded[item.item_id] = OutcomeStatus(
            kind=item.kind,
            item_id=item.item_id,
            expected_by=format_utc_iso(
                datetime.combine(day + timedelta(days=1), time()).astimezone()
            ),
        )
    missing = [item_id for item_id in by_id if item_id not in recorded]
    if missing:
        return Continue(f"Record every item in `due`; missing: {', '.join(missing)}.")
    return Finish(tuple(recorded[item_id] for item_id in by_id))


def _local_date(value: JSONValue) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def saved_results_for_run(
    *, tool_results_path: Path, db_path: Path
) -> tuple[Callable[[JSONValue], JSONValue], ReactToolDefinition]:
    """Save oversized results in the run's folder, which goes with its workspace,
    the way an Action saves its own, and read them back the same way."""

    # read's db_path locates the Office converter, which no saved result needs.
    return _saver(tool_results_path), build_saved_result_read_tool(
        db_path=db_path, spill_root=tool_results_path.resolve(strict=True)
    )


def _saver(tool_results_path: Path) -> Callable[[JSONValue], JSONValue]:
    # Saved results are named by the same path read checks them against.
    root = tool_results_path.resolve(strict=True)

    def save_result(output: JSONValue) -> JSONValue:
        return store_run_tool_result(spill_root=root, output=output)

    return save_result


__all__ = [
    "MEMORY_CONSOLIDATION_PROMPT_NAME",
    "MEMORY_CONSOLIDATION_PROMPT_VERSION",
    "MEMORY_UPDATE_MAX_LLM_TURNS",
    "MEMORY_UPDATE_MAX_TOOL_CALLS",
    "OUTCOMES_PROMPT_NAME",
    "OUTCOMES_PROMPT_VERSION",
    "MemoryConsolidationRequest",
    "MemoryUpdateAgent",
    "MemoryUpdateAgentResult",
    "OutcomesLookBackRequest",
    "judge_look_back",
    "judge_outcome_statuses",
    "memory_update_sections",
    "saved_results_for_run",
]
