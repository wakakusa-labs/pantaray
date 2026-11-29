from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pantaray_agents.agents.core.mixins.llm_tool_use_mixin import (
    ActionTurnReply,
    LlmToolUseMixin,
)
from pantaray_agents.agents.core.mixins.llm_usage import CountingSink
from pantaray_agents.agents.core.tool_llm_runner import ToolLlmRunner
from pantaray_agents.agents.memory_file_editor.runner import (
    MemoryEditorConversation,
    MemoryFileEditorRunInput,
    run_memory_file_editor,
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
from pantaray_agents.conversation.loop import ConversationRequest, SendTurn
from pantaray_agents.local_runtime.runtime.help_outcomes import DueOutcome
from pantaray_agents.local_runtime.tooling.agent_experience import (
    HISTORY_FETCH_TOOL_NAME,
    LIST_ACTION_STEPS_TOOL_NAME,
    SEARCH_ACTION_STEPS_TOOL_NAME,
)
from pantaray_agents.local_runtime.tooling.tool_result_storage import (
    store_run_tool_result,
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
from pantaray_agents.utils.local_time import describe_utc_timestamp
from pantaray_agents.utils.prompt_loader import PromptConfig, prompt_loader
from pantaray_llm.profiles import MEMORY_UPDATE_PROFILE_ID

# One run may touch three memory categories, and each edit costs a read of the
# target file first. The Agent Experience run needed 10 turns / 16 tool calls for
# a single category, so this starts at roughly three times that budget. No
# measurement exists yet; tighten it once real runs report their tool-call counts.
# Writing an endeavor's big picture searches its history first, which doubles it.
MEMORY_UPDATE_MAX_LLM_TURNS = 60
MEMORY_UPDATE_MAX_TOOL_CALLS = 96
# The look-back at due suggestions and Actions that continues an update has its
# own bound: a few reads per item, at most MAX_OUTCOMES_PER_RUN of them, and the
# edits that record what they changed, each finding in the endeavor's insights
# file and the big picture's summary beside it. Replays with two to five due
# items took 25-40 turns and several stopped at 40, which discards the
# look-back's edits; widen again when real runs stop at the limit.
OUTCOMES_PROMPT_NAME = "memory_update_outcomes"
OUTCOMES_MAX_LLM_TURNS = 60
OUTCOMES_MAX_TOOL_CALLS = 72
# A consolidation writes its one file whole, then may rewrite it after a refused
# ref or to shrink it further, and ends with `completed`. Replays of 24-145k
# character files took 1-6 rewrites and up to 7 turns; widen these if real runs
# stop at the limit with a rewrite still needed.
MEMORY_CONSOLIDATION_MAX_LLM_TURNS = 10
MEMORY_CONSOLIDATION_MAX_TOOL_CALLS = 8
MEMORY_CONSOLIDATION_PROMPT_NAME = "memory_consolidation"
MEMORY_CONSOLIDATION_PROMPT_VERSION = "1.1"
# The Memory update prompt owns the facts definition; a consolidation reads
# the same section in place of this placeholder so the two cannot drift apart.
WHAT_FACTS_HOLD_PLACEHOLDER = "{what_facts_hold}"
_WHAT_FACTS_HOLD_HEADING = "## What facts hold\n"


@dataclass(frozen=True, slots=True)
class MemoryUpdateAgentResult:
    applied_memory_request_ids: tuple[str, ...]
    conversation: MemoryEditorConversation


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


def what_facts_hold(memory_update_system_instruction: str) -> str:
    """The "What facts hold" section of the Memory update system instruction."""

    start = memory_update_system_instruction.index(_WHAT_FACTS_HOLD_HEADING)
    end = memory_update_system_instruction.index("\n\n## ", start)
    return memory_update_system_instruction[start:end]


class MemoryUpdateAgent(LlmToolUseMixin, ToolLlmRunner):
    """ReAct editor for one user's Fact, Insight and Agent Experience memory."""

    PROMPT_NAME = "memory_update"
    PROMPT_VERSION = "1.7"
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
        tool_results_path: Path,
        db_path: Path,
    ) -> MemoryUpdateAgentResult:
        selected_tools = resolve_react_tool_definitions(
            definitions=tool_definitions,
            tool_ids=self._selected_tool_ids(tool_definitions),
        )
        initial_prompt = self._prompt_config.prompt.format(
            short_term_insights=context.short_term_insights or "- none",
            activity_summaries=context.activity_summaries or "- none",
            action_turns=context.action_turns or "- none",
            memory_requests=context.memory_requests or "- none",
            session_memories=context.session_memories or "- none",
            chat_messages=context.chat_messages or "- none",
            dismissed_suggestions=context.dismissed_suggestions or "- none",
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
        conversation = await run_memory_file_editor(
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
                memory_request_ids=context.memory_request_ids,
            )
        )
        return MemoryUpdateAgentResult(
            applied_memory_request_ids=conversation.applied_memory_request_ids,
            conversation=conversation,
        )

    async def look_back_on_outcomes(
        self,
        conversation: MemoryEditorConversation,
        due: tuple[DueOutcome, ...],
        *,
        tool_definitions: tuple[ReactToolDefinition, ...],
        now: str,
    ) -> None:
        """Continue the accepted update into what the due items changed; its
        edits land in the same draft, which is published after it."""

        items = json.dumps(
            [_due_item(item) for item in due], ensure_ascii=False, indent=1
        )
        instruction = prompt_loader.load_config(OUTCOMES_PROMPT_NAME).prompt.strip()
        await conversation.continue_with(
            answer={"status": "accepted"},
            message=f"{instruction}\n\nNow: {now}\n\n<due>\n{items}\n</due>",
            tools=resolve_react_tool_definitions(
                definitions=tool_definitions,
                tool_ids=self._selected_tool_ids(tool_definitions),
            ),
            max_turns=OUTCOMES_MAX_LLM_TURNS,
            max_tool_calls=OUTCOMES_MAX_TOOL_CALLS,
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
                system_instruction=(config.system_instruction or "").replace(
                    WHAT_FACTS_HOLD_PLACEHOLDER,
                    what_facts_hold(self._prompt_config.system_instruction or ""),
                ),
                send=self._sender(sink, stage="memory_consolidation"),
                usage=lambda: sink.delta,
                max_turns=MEMORY_CONSOLIDATION_MAX_LLM_TURNS,
                max_tool_calls=MEMORY_CONSOLIDATION_MAX_TOOL_CALLS,
            )
        )

    def _sender(self, sink: CountingSink, *, stage: str) -> SendTurn:
        async def send(request: ConversationRequest) -> ActionTurnReply:
            return await self._generate_llm_action_turn(
                sink=sink,
                prompt=request.prompt,
                tools=request.tools,
                max_parallel_tool_calls=request.max_parallel_tool_calls,
                system_instruction=request.system_instruction,
                conversation=request.conversation,
                stage=stage,
            )

        return send

    def _selected_tool_ids(
        self, tool_definitions: tuple[ReactToolDefinition, ...]
    ) -> tuple[str, ...]:
        # A run without an Action terminal has no Action history to read, so its
        # history tools are absent rather than empty.
        available = {definition.name for definition in tool_definitions}
        return tuple(item for item in self.TOOL_IDS if item in available)


def _due_item(item: DueOutcome) -> JSONValue:
    shown: dict[str, JSONValue] = {
        "kind": item.kind,
        f"{item.kind}_id": item.item_id,
        "checkpoint_days": item.checkpoint_days,
        "delivered_at": describe_utc_timestamp(item.delivered_at),
        "expectation": item.expectation,
    }
    if item.source_suggestion_id is not None:
        shown["source_suggestion_id"] = item.source_suggestion_id
    return shown


def saved_results_for_run(
    *, tool_results_path: Path, db_path: Path
) -> tuple[Callable[[JSONValue], JSONValue], ReactToolDefinition]:
    """Save oversized results in the run's folder, which goes with its workspace,
    the way an Action saves its own, and read them back the same way."""

    # Saved results are named by the same path read checks them against.
    root = tool_results_path.resolve(strict=True)

    def save_result(output: JSONValue) -> JSONValue:
        return store_run_tool_result(spill_root=root, output=output)

    # read's db_path locates the Office converter, which no saved result needs.
    return save_result, build_saved_result_read_tool(db_path=db_path, spill_root=root)


__all__ = [
    "MEMORY_CONSOLIDATION_PROMPT_NAME",
    "MEMORY_CONSOLIDATION_PROMPT_VERSION",
    "MEMORY_UPDATE_MAX_LLM_TURNS",
    "MEMORY_UPDATE_MAX_TOOL_CALLS",
    "MemoryConsolidationRequest",
    "MemoryUpdateAgent",
    "MemoryUpdateAgentResult",
    "saved_results_for_run",
]
