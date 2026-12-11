"""suggestion agent"""

import logging
import random
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from typing import TYPE_CHECKING, TypedDict, cast

from pantaray_agents import todo_ux_feature
from pantaray_agents.agents.action_feedback.verification import QualityReviewSender
from pantaray_agents.agents.artifact_react import ReactLoopStep
from pantaray_agents.agents.capability_envelopes import (
    ACTION_AGENT_CAPABILITY_ENVELOPE,
)
from pantaray_agents.agents.core import BaseAgent, CountingSink
from pantaray_agents.agents.core.llm_file_inputs import tool_image_file_input
from pantaray_agents.agents.core.mixins.llm_tool_use_mixin import (
    ActionTurnReply,
    LlmToolCallTurn,
)
from pantaray_agents.agents.suggestion_agent.context_density import (
    build_context_density_signal,
    build_context_density_slot_status,
    classify_context_density,
)
from pantaray_agents.agents.suggestion_agent.context_formatters import (
    RECENT_SUGGESTIONS_SHOWN,
    SUGGESTION_HISTORY_DAYS,
    format_activity_descriptions,
    format_open_todos,
    format_recent_suggestions,
    normalize_recent_suggestion_entry,
)
from pantaray_agents.agents.suggestion_agent.context_types import (
    ActivityDescriptionRow,
    SuggestionFetchedContext,
    SuggestionStableMemoryContext,
    normalize_activity_description_rows,
)
from pantaray_agents.agents.suggestion_agent.lenses import (
    SUGGESTION_LENS_PROMPT_NAME,
    SUGGESTION_SELECTOR_PROMPT_NAME,
    decide_with_lenses,
    sample_lenses,
)
from pantaray_agents.agents.suggestion_agent.make import SUGGESTION_MAKE_PROMPT_NAME
from pantaray_agents.agents.suggestion_agent.nudges import (
    SUGGESTION_NUDGES_PROMPT_NAME,
    Embed,
    PastSuggestions,
    load_past_suggestions,
)
from pantaray_agents.agents.suggestion_agent.output import suggestion_goal
from pantaray_agents.agents.suggestion_agent.react import SuggestionToolCallGenerator
from pantaray_agents.agents.suggestion_agent.research import SuggestionResearchTools
from pantaray_agents.agents.suggestion_agent.writer import (
    SUGGESTION_WRITER_PROMPT_NAME,
    write_suggestion_answer,
)
from pantaray_agents.conversation.loop import ConversationRequest
from pantaray_agents.local_runtime.embedding_local import (
    LocalEmbeddingUnavailableError,
    load_local_embedding_model,
)
from pantaray_agents.local_runtime.runtime.utc_timestamps import now_utc_iso
from pantaray_agents.local_runtime.tooling.approval_review import review_approval
from pantaray_agents.repositories.runtime_ports import (
    SuggestionRepositoryPort,
)
from pantaray_agents.schema.agent.base import (
    AgentError,
    AgentRequest,
    JSONValue,
    StatusType,
)
from pantaray_agents.schema.agent.suggestion import (
    SuggestionAgentRequest,
    SuggestionAgentResponse,
    SuggestionExtraction,
    SuggestionHistoryEntry,
)
from pantaray_agents.schema.repository_errors import repository_data_or_raise
from pantaray_agents.utils.local_time import describe_local_time, local_zone_name
from pantaray_agents.utils.prompt_loader import PromptConfig
from pantaray_llm.contracts.tool_use import (
    LlmToolDefinition,
)
from pantaray_llm.profiles import SUGGESTION_PROFILE_ID

if TYPE_CHECKING:
    from pantaray_agents.dependencies import LLMClientProtocol

logger = logging.getLogger(__name__)

type SuggestionAgentConfig = dict[str, JSONValue]
type SuggestionLlmPayload = dict[str, JSONValue]

# Design limit: the open TODOs (about 30k characters at most) take what the other
# sections leave under this bound; revisit when a production prompt fails it.
SUGGESTION_INITIAL_PROMPT_MAX_CHARS = 124_000
# The TODO list's parts of `suggestion/suggestion.yaml`, kept as its `role_rules`
# and left out while the TODO list is off.
OPEN_TODOS_RULE = "open_todos_rule"
OPEN_TODOS_SECTION = "open_todos_section"
# Design limit: the 123 Suggestions shown in four weeks of production use, with
# their Actions, took 0.7 s to read; revisit when the history's read nears 2 s.
SUGGESTION_HISTORY_MAX_ROWS = 1_000


def _bundled_embedding() -> Embed | None:
    """The bundled embedding model, or None when it is not installed.

    The loader logs the reason once; semantic memory search is off then too.
    """
    try:
        return load_local_embedding_model().embed_documents
    except LocalEmbeddingUnavailableError:
        return None


@dataclass(frozen=True, slots=True)
class OtherGoal:
    """A goal the run chose after its first, ready to save as its own Suggestion."""

    response: SuggestionAgentResponse
    lens: str


class SuggestionPersistencePayload(TypedDict):
    prompt_name: str
    prompt_version: str
    prompt_text: str
    response_text: str
    request_images_count: int
    used_images_count: int


class SuggestionAgent(BaseAgent[SuggestionAgentResponse]):
    """ユーザーの行動分析に基づいて次のアクションを提案するエージェント"""

    llm_config: dict[str, object]
    LLM_INFERENCE_PROFILE_ID = SUGGESTION_PROFILE_ID
    ANSWER_LANGUAGE_LABELS = {
        "en": "English",
        "ja": "Japanese",
    }

    def __init__(
        self,
        config: SuggestionAgentConfig,
        repository: SuggestionRepositoryPort | None = None,
        research_tools: SuggestionResearchTools | None = None,
        stable_memory: SuggestionStableMemoryContext | None = None,
    ) -> None:
        super().__init__(config=config)
        if repository is None:
            raise ValueError("SuggestionAgent には repository が必須です")
        if research_tools is None:
            raise ValueError("SuggestionAgent には research_tools が必須です")
        if stable_memory is None:
            raise ValueError("SuggestionAgent には stable_memory が必須です")
        self.repository = repository
        self.research_tools = research_tools
        self.stable_memory = stable_memory
        # プロンプト設定のロード（system_instruction と prompt を分離）
        # プロンプトファイルは `prompts/suggestion/suggestion.yaml` に配置する。
        self._prompt_config: PromptConfig = self._load_prompt_config(
            "suggestion/suggestion"
        )
        self._writer_prompt_config = self._load_prompt_config(
            SUGGESTION_WRITER_PROMPT_NAME
        )
        self._lens_prompt_config = self._load_prompt_config(SUGGESTION_LENS_PROMPT_NAME)
        self._selector_prompt_config = self._load_prompt_config(
            SUGGESTION_SELECTOR_PROMPT_NAME
        )
        self._nudge_prompt_config = self._load_prompt_config(
            SUGGESTION_NUDGES_PROMPT_NAME
        )
        self._make_prompt_config = self._load_prompt_config(SUGGESTION_MAKE_PROMPT_NAME)
        self._lens_rng = random.Random()
        self._last_step_number = 0  # the run's latest recorded step
        self._action_agent_capabilities_prompt_text = ACTION_AGENT_CAPABILITY_ENVELOPE
        self._current_user_id = ""
        self._ready_only = False
        self._current_suggestion_id = ""
        self._last_prompt_text = ""
        # The decision run's text for each Suggestion this run made, by id.
        self._response_texts: dict[str, str] = {}
        self._other_goals: tuple[OtherGoal, ...] = ()
        self._recent_suggestions_text = ""
        self._past_suggestions = PastSuggestions((), datetime.now(UTC))

    @property
    def task_suggestion_prompt(self) -> str:
        """後方互換性のためのプロパティ（prompt部分のみ返す）"""
        return self._prompt_config.prompt

    @property
    def system_instruction(self) -> str | None:
        """system_instruction を返す"""
        return self._prompt_config.system_instruction

    def get_response_class(self) -> type[SuggestionAgentResponse]:
        """レスポンスクラスを返す"""
        return SuggestionAgentResponse

    def get_error_code_prefix(self) -> str:
        """エラーコードの接頭辞を返す"""
        return "SUGGESTION"

    def _answer_language_label(self) -> str:
        """Return the prompt-ready language label for `answer` output."""

        lang = self._normalize_language(getattr(self, "_current_language", None))
        return self.ANSWER_LANGUAGE_LABELS[lang]

    def _system_instruction_for_request(self) -> str:
        """Render request-scoped placeholders in the YAML system instruction."""

        base_instruction = self.system_instruction or self.DEFAULT_SYSTEM_INSTRUCTION
        instruction = base_instruction.replace(
            "{answer_language}",
            self._answer_language_label(),
        )
        placeholder = f"{{{OPEN_TODOS_RULE}}}\n"
        if placeholder not in instruction:
            return instruction
        rule = (
            self._prompt_config.require_role_rule(OPEN_TODOS_RULE) + "\n"
            if todo_ux_feature.TODO_UX_ENABLED
            else ""
        )
        return instruction.replace(placeholder, rule)

    def _format_activity_descriptions(
        self, rows: list[ActivityDescriptionRow] | None
    ) -> str:
        """直近のActivity Descriptionログをプロンプト用に整形（新しい順）。"""
        return format_activity_descriptions(rows)

    def _get_reference_time(self) -> datetime:
        """コンテキスト構築の基準時刻（UTC）を返す。

        Note:
            テストで固定時刻を注入できるようにメソッド化している。
        """

        return datetime.now(UTC)

    # BaseAgentの抽象メソッドを実装

    async def _validate_request(self, request: AgentRequest) -> AgentRequest:
        """リクエストの検証と型変換を行う"""
        if not isinstance(request, SuggestionAgentRequest):
            if hasattr(request, "model_dump"):
                # Pydanticモデルの場合は変換を試みる
                validated = SuggestionAgentRequest(**request.model_dump())
                request = validated
            else:
                raise TypeError("Request must be of type SuggestionAgentRequest")
        self._current_user_id = request.user_id
        self._ready_only = request.ready_only
        self._current_suggestion_id = request.suggestion_id
        return request

    async def _fetch_context_data(
        self, request: AgentRequest
    ) -> SuggestionFetchedContext:
        """コンテキストデータを取得する"""
        if not isinstance(request, SuggestionAgentRequest):
            raise TypeError("Request must be of type SuggestionAgentRequest")
        suggestion_request = request

        # The shown Suggestions of the history's period, newest first; the
        # prompt lists the latest of them and the nudges check against all.
        recent_suggestion_rows = repository_data_or_raise(
            await self.repository.get_recent_suggestions(
                suggestion_request.user_id,
                days=SUGGESTION_HISTORY_DAYS,
                limit=SUGGESTION_HISTORY_MAX_ROWS,
            ),
            safe_message="failed to fetch recent suggestions",
        )
        recent_entries: list[SuggestionHistoryEntry] = []
        for row in recent_suggestion_rows or []:
            normalized = normalize_recent_suggestion_entry(row)
            if normalized is not None:
                recent_entries.append(normalized)
        reference_time = self._get_reference_time()
        recent_suggestions_text = format_recent_suggestions(
            recent_entries[:RECENT_SUGGESTIONS_SHOWN], reference_time
        )
        self._past_suggestions = await load_past_suggestions(
            recent_entries, reference_time, _bundled_embedding()
        )

        # 直近のActivity Descriptionを3件取得し、実際の対象期間を表示する。
        recent_activity_description_rows = repository_data_or_raise(
            await self.repository.get_recent_activity_descriptions(
                suggestion_request.user_id, limit=3
            ),
            safe_message="failed to fetch recent activity descriptions",
        )
        activity_desc_rows = normalize_activity_description_rows(
            recent_activity_description_rows
        )
        activity_desc_text = self._format_activity_descriptions(activity_desc_rows)

        slot_status = build_context_density_slot_status(
            has_long_term_insight=self.stable_memory.has_insights,
            has_long_term_facts=self.stable_memory.has_facts,
            activity_desc_rows=activity_desc_rows,
        )
        present_count = sum(1 for is_present in slot_status.values() if is_present)
        density = classify_context_density(present_count)
        context_density_signal = build_context_density_signal(
            density=density,
            present_count=present_count,
            slot_status=slot_status,
        )

        return {
            "short_term_insight": suggestion_request.short_term_insight,
            "reconsideration_reason": suggestion_request.reconsideration_reason,
            "stable_memory_context": self.stable_memory.prompt,
            "action_agent_capabilities": (self._action_agent_capabilities_prompt_text),
            "recent_suggestions": recent_suggestions_text,
            "recent_activity_descriptions": activity_desc_text,
            "context_density_signal": context_density_signal,
            "workspace_context_prompt": suggestion_request.workspace_context_prompt
            or "",
        }

    def _build_prompt(self, context_data: SuggestionFetchedContext) -> str:
        """プロンプトを構築する"""
        reference_time = self._get_reference_time()
        values: dict[str, str] = {
            "current_time": describe_local_time(reference_time, local_zone_name()),
            "short_term_insight": context_data["short_term_insight"],
            "reconsideration_reason": context_data["reconsideration_reason"],
            "stable_memory_context": context_data["stable_memory_context"],
            "open_todos_section": "",
            "action_agent_capabilities": context_data["action_agent_capabilities"],
            "recent_suggestions": context_data["recent_suggestions"],
            "recent_activity_descriptions": context_data[
                "recent_activity_descriptions"
            ],
            "context_density_signal": context_data["context_density_signal"],
            "workspace_context_prompt": context_data["workspace_context_prompt"],
            "answer_language": self._answer_language_label(),
        }
        self._recent_suggestions_text = context_data["recent_suggestions"]
        rendered = self.task_suggestion_prompt.format(**values)
        if (
            todo_ux_feature.TODO_UX_ENABLED
            and f"{{{OPEN_TODOS_SECTION}}}" in self.task_suggestion_prompt
        ):
            section = self._prompt_config.require_role_rule(OPEN_TODOS_SECTION)
            # The other sections have no fixed worst case, so the TODO list takes
            # what they leave under the limit, dropping its oldest TODOs first.
            others = len(rendered) + len(section.format(open_todos_context="")) + 2
            todos = format_open_todos(
                self.stable_memory.open_todos,
                max_chars=SUGGESTION_INITIAL_PROMPT_MAX_CHARS - others,
            )
            values["open_todos_section"] = (
                section.format(open_todos_context=todos) + "\n\n"
            )
            rendered = self.task_suggestion_prompt.format(**values)
        if len(rendered) > SUGGESTION_INITIAL_PROMPT_MAX_CHARS:
            raise ValueError(
                f"Suggestion initial prompt has {len(rendered)} characters, exceeding "
                f"the {SUGGESTION_INITIAL_PROMPT_MAX_CHARS}-character budget"
            )
        return rendered

    async def _process_llm_response(self, prompt: str) -> SuggestionExtraction:
        """根拠探索を含むbounded ReActで提案を生成する。"""
        if not self._current_user_id or not self._current_suggestion_id:
            raise RuntimeError("Suggestion request scope is not initialized")
        sink = CountingSink()
        self._last_step_number = 0
        self._other_goals = ()
        self._response_texts = {}

        async def generate_tool_call(
            *,
            prompt: str,
            tools: tuple[LlmToolDefinition, ...],
            system_instruction: str,
            stage: str,
        ) -> LlmToolCallTurn:
            return await self._generate_llm_tool_call(
                sink=sink,
                prompt=prompt,
                tools=tools,
                system_instruction=system_instruction,
                stage=stage,
            )

        decision = await decide_with_lenses(
            user_id=self._current_user_id,
            suggestion_id=self._current_suggestion_id,
            initial_prompt=prompt,
            system_instruction=self._system_instruction_for_request(),
            current_time=describe_local_time(
                self._get_reference_time(), local_zone_name()
            ),
            stable_memory_context=self.stable_memory.prompt,
            recent_suggestions=self._recent_suggestions_text,
            past=self._past_suggestions,
            lenses=sample_lenses(self._lens_rng),
            lens_config=self._lens_prompt_config,
            selector_config=self._selector_prompt_config,
            nudge_config=self._nudge_prompt_config,
            make_config=self._make_prompt_config,
            research_tools=self.research_tools,
            send_turn=self._send_research_turn,
            record_step=self._record_react_step,
            project_names=self.stable_memory.project_names,
            open_todo_ids=frozenset(
                todo.todo_id for todo in self.stable_memory.open_todos.items
            ),
            # On the user's model, as an Action's reviews run.
            ready_only=self._ready_only,
            review=lambda request: review_approval(
                cast("LLMClientProtocol", self.client), request, sink=sink
            ),
        )
        extracted = decision.extraction
        if not self._ready_only:
            await self._write(extracted, generate_tool_call)
        others = []
        for goal in decision.others:
            if not self._ready_only:
                await self._write(goal.extraction, generate_tool_call)
            self._response_texts[goal.suggestion_id] = goal.extraction["response_text"]
            others.append(
                OtherGoal(
                    self._response(goal.suggestion_id, goal.extraction), goal.lens
                )
            )
        self._other_goals = tuple(others)
        self._last_prompt_text = prompt
        self._response_texts[self._current_suggestion_id] = extracted["response_text"]
        return extracted

    async def _write(
        self,
        extracted: SuggestionExtraction,
        generate_tool_call: SuggestionToolCallGenerator,
    ) -> None:
        """Write the message and TODO line of a made Suggestion into it."""
        decided = extracted["decided"]
        if decided is None:
            return
        summary = extracted["suggestion_summary"]
        assert summary is not None  # A decided Suggestion has its summary.
        written = await write_suggestion_answer(
            run_id=self._current_suggestion_id,
            step_number=self._last_step_number + 1,
            decided=decided,
            goal=suggestion_goal(summary),
            answer_language=self._answer_language_label(),
            todo_due=extracted["todo_due"],
            followups=extracted["followups"],
            config=self._writer_prompt_config,
            generate_tool_call=generate_tool_call,
            record_step=self._record_react_step,
        )
        extracted["answer"] = written.answer
        # A Suggestion added to an open TODO has no TODO line to write.
        extracted["todo"] = (
            extracted["todo_append"] if written.todo is None else written.todo
        )

    def ready_review_sender(self) -> QualityReviewSender:
        return partial(self._generate_llm_tool_call, sink=CountingSink())

    def other_goals(self) -> tuple[OtherGoal, ...]:
        """The goals the last successful run chose after its first."""
        return self._other_goals

    async def _send_research_turn(
        self, request: ConversationRequest, sink: CountingSink
    ) -> ActionTurnReply:
        return await self._generate_llm_action_turn(
            sink=sink,
            prompt=request.prompt,
            tools=request.tools,
            max_parallel_tool_calls=request.max_parallel_tool_calls,
            system_instruction=request.system_instruction,
            # The images the items show, read from their files when sent.
            file_inputs=[tool_image_file_input(image) for image in request.images],
            conversation=request.conversation,
            stage="suggestion",
        )

    async def _record_react_step(self, step: ReactLoopStep) -> None:
        self._last_step_number = max(self._last_step_number, step.step_number)
        result = await self.repository.save_suggestion_run_step(
            suggestion_id=self._current_suggestion_id,
            step_number=step.step_number,
            step_kind=step.step_kind,
            status=step.status,
            llm_prompt_text=step.prompt_text,
            llm_response_text=step.response_text,
            tool_name=step.tool_name,
            tool_call_envelope=step.tool_call_envelope,
            tool_output=step.tool_output,
            error_code="SUGGESTION_REACT_STEP_ERROR"
            if step.status == "error"
            else None,
            error_message=step.error_message,
        )
        if result.error:
            raise RuntimeError(result.error)

    def _create_success_response(
        self, request: AgentRequest, extracted_data: SuggestionExtraction
    ) -> SuggestionAgentResponse:
        """成功レスポンスを作成する"""
        if not isinstance(request, SuggestionAgentRequest):
            raise TypeError("Request must be of type SuggestionAgentRequest")
        return self._response(request.suggestion_id, extracted_data)

    def _response(
        self, suggestion_id: str, extracted_data: SuggestionExtraction
    ) -> SuggestionAgentResponse:
        return SuggestionAgentResponse(
            suggestion_id=suggestion_id,
            answer=extracted_data["answer"],
            thinking=extracted_data["thinking"],
            suggestion_summary=extracted_data["suggestion_summary"],
            target_context=extracted_data["target_context"],
            created_at=now_utc_iso(),
            has_suggestion=extracted_data["has_suggestion"],
            interaction_contract=extracted_data["interaction_contract"],
            artifacts=extracted_data["artifacts"],
            todo=extracted_data["todo"],
            user_id=self._current_user_id,
            status=StatusType.SUCCESS,
            error=None,
        )

    def build_persistence_payload(
        self, response: SuggestionAgentResponse
    ) -> SuggestionPersistencePayload:
        """Runtime/service 側での terminal persistence に必要な監査値を返す。"""
        return {
            "prompt_name": "suggestion",
            "prompt_version": "react_v4",
            "prompt_text": self._last_prompt_text,
            "response_text": self._response_texts.get(response.suggestion_id)
            or response.answer,
            "request_images_count": 0,
            "used_images_count": 0,
        }

    async def _save_response(self, response: SuggestionAgentResponse) -> None:
        del response
        return None

    def _get_id_attrs(self) -> dict[str, str]:
        """ID属性名とレスポンスパラメータ名の辞書を返す"""
        return {
            "suggestion_id": "suggestion_id",
            "user_id": "user_id",
        }

    async def _handle_agent_error(
        self, error: AgentError, response_params: dict[str, object]
    ) -> SuggestionAgentResponse:
        """エラーを処理し、terminal persistence は runtime/service 側へ委譲する。"""
        # 基本的なレスポンスパラメータを設定
        user_id = response_params.get("user_id")
        if not isinstance(user_id, str) or not user_id:
            raise ValueError("user_id はエラー処理に必須です")
        return self._create_error_response(
            error,
            {
                "suggestion_id": response_params.get("suggestion_id", "error_id"),
                "answer": "",
                "thinking": None,
                "suggestion_summary": None,
                "target_context": None,
                "created_at": now_utc_iso(),
                "has_suggestion": False,
                "interaction_contract": None,
                "user_id": user_id,
            },
        )
