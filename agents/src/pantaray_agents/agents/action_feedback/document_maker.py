"""Make private candidates for a separate Action feedback quality review."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from pantaray_agents.agents.core.llm_file_inputs import LlmFileInput
from pantaray_agents.config_tunables import load_local_runtime_tunables
from pantaray_agents.conversation.budget import ContextBudget, UsageTotals
from pantaray_agents.conversation.loop import (
    Continue,
    ConversationRequest,
    ConversationRun,
    Finish,
    IdleTurn,
    RecordedTurn,
    TurnReply,
    run_conversation,
)
from pantaray_agents.conversation.provider_turns import ProviderTurnStore
from pantaray_agents.conversation.window import ConversationEntry, WindowState
from pantaray_agents.local_runtime.tooling.action_feedback_document_tools import (
    DocumentFeedbackWorkspace,
    DocumentFeedbackWorkspaceError,
    StagedFeedbackDocument,
    build_feedback_document_tools,
)
from pantaray_agents.schema.agent.suggestion import (
    SUGGESTION_ARTIFACT_PATH_MAX_LENGTH,
    SUGGESTION_ARTIFACTS_MAX_COUNT,
    SuggestionArtifacts,
)
from pantaray_agents.tools.contract import ReactToolResult
from pantaray_agents.utils.prompt_loader import load_config
from pantaray_llm.contracts.conversation import (
    LlmTurnItem,
    LlmTurnToolResultItem,
    LlmTurnUserItem,
)
from pantaray_llm.contracts.input_block import (
    LlmImageDescriptor,
    LlmInputBlock,
    LlmInputImageBlock,
    LlmInputTextBlock,
)
from pantaray_llm.contracts.tool_use import LlmToolCall, LlmToolDefinition
from pantaray_llm.profiles import ACTION_EXECUTING_PROFILE_ID

from .verification import CriterionFinding, ReviewCriterion, ReviewEvidence

_PROMPT_NAME = "action/feedback_document_maker"
_TOOL_NAME = "stage_feedback_documents"

type DocumentFeedbackSend = Callable[
    [ConversationRequest, tuple[LlmFileInput, ...]], Awaitable[TurnReply]
]


@dataclass(frozen=True, slots=True)
class DocumentFeedbackRequest:
    original_request: str
    feedback: str
    criteria: tuple[ReviewCriterion, ...]
    previous_unmet: tuple[CriterionFinding, ...]
    input_paths: tuple[str, ...]
    visual_reference: tuple[ReviewEvidence, ...] = ()


class _StagedFiles(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    paths: SuggestionArtifacts = Field(min_length=1)


async def make_action_feedback_documents(
    request: DocumentFeedbackRequest,
    *,
    workspace: DocumentFeedbackWorkspace,
    send: DocumentFeedbackSend,
    usage: Callable[[], UsageTotals],
) -> tuple[StagedFeedbackDocument, ...]:
    """Return private file identities; let the caller freeze and review them."""

    tools = await asyncio.to_thread(
        build_feedback_document_tools, workspace, input_paths=request.input_paths
    )
    config = load_config(_PROMPT_NAME)
    if not config.system_instruction:
        raise ValueError("Feedback document maker system instruction is missing")
    context = json.dumps(
        {
            "original_request": request.original_request,
            "user_feedback": request.feedback,
            "acceptance_criteria": [
                asdict(criterion) for criterion in request.criteria
            ],
            "previous_unmet_findings": [
                {
                    "criterion_id": finding.criterion_id,
                    "status": finding.status,
                    "reason": finding.reason,
                }
                for finding in request.previous_unmet
            ],
            "fixed_inputs": [
                str(tools.input_folder / path) for path in request.input_paths
            ],
            "candidate_folder": str(tools.candidate_folder.path),
        },
        ensure_ascii=False,
    )

    def decide(turn: IdleTurn) -> Finish[tuple[StagedFeedbackDocument, ...]] | Continue:
        if (
            turn.ending_call is None
            or len(turn.response.calls) != 1
            or turn.response.dropped_call_names
        ):
            return Continue(f"Once the candidate files exist, call {_TOOL_NAME} alone.")
        try:
            declared = _StagedFiles.model_validate(turn.ending_call.arguments)
        except ValidationError:
            return Continue(
                "Declare a nonempty list of distinct normalized relative file paths."
            )
        try:
            return Finish(tools.stage(declared.paths))
        except DocumentFeedbackWorkspaceError as exc:
            return Continue(str(exc))

    async def nothing_arrived() -> tuple[LlmTurnItem, ...]:
        return ()

    async def keep_private(_entry: RecordedTurn | LlmTurnItem) -> None:
        """The shared loop keeps the conversation in memory for this attempt."""

    async def result_item(
        call: LlmToolCall, result: ReactToolResult
    ) -> LlmTurnToolResultItem:
        return LlmTurnToolResultItem(
            type="tool_result",
            call_id=call.call_id,
            name=call.name,
            output=result.output,
        )

    blocks: list[LlmInputBlock] = []
    reference_images = []
    for page in request.visual_reference:
        if page.image is None:
            raise ValueError("Visual reference requires an image")
        image = page.image
        reference_images.append(image)
        blocks.extend(
            (
                LlmInputTextBlock(type="input_text", text=page.locator),
                LlmInputImageBlock(
                    type="input_image",
                    image=LlmImageDescriptor(
                        application_ref=image["ref"],
                        blob_ref=image["blob_ref"],
                        mime_type=image["mime_type"],
                        sha256=image["sha256"],
                        byte_size=image["byte_size"],
                    ),
                ),
            )
        )

    async def send_with_reference(turn: ConversationRequest) -> TurnReply:
        return await send(turn, tuple(reference_images))

    tunables = load_local_runtime_tunables().action_agent
    return await run_conversation(
        ConversationRun(
            prompt=config.prompt.format(context=context),
            system_instruction=config.system_instruction,
            tools=tools.definitions,
            ending_tools=(
                LlmToolDefinition(
                    name=_TOOL_NAME,
                    description="Declare the candidate files you created, relative to the candidate folder.",
                    parameters={
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["paths"],
                        "properties": {
                            "paths": {
                                "type": "array",
                                "minItems": 1,
                                "maxItems": SUGGESTION_ARTIFACTS_MAX_COUNT,
                                "items": {
                                    "type": "string",
                                    "minLength": 1,
                                    "maxLength": SUGGESTION_ARTIFACT_PATH_MAX_LENGTH,
                                },
                            }
                        },
                    },
                ),
            ),
            history=(ConversationEntry(LlmTurnUserItem(type="user", content=blocks)),)
            if blocks
            else (),
            provider_turns=ProviderTurnStore(identity=None),
            inference_profile=ACTION_EXECUTING_PROFILE_ID,
            max_turns=tunables.max_steps,
            max_tool_calls=tunables.max_tool_steps,
            # File-making calls can change the files another call wants to open.
            max_parallel_tool_calls=1,
            window=WindowState(
                budget=ContextBudget(
                    window_tokens=tunables.context_window_tokens,
                    baseline=None,
                    reset_pending=False,
                ),
                omit_before=0,
            ),
            usage=usage,
            send=send_with_reference,
            before_send=nothing_arrived,
            on_turn=keep_private,
            on_result=result_item,
            on_notice=keep_private,
            decide=decide,
        )
    )


__all__ = [
    "DocumentFeedbackRequest",
    "DocumentFeedbackWorkspace",
    "DocumentFeedbackWorkspaceError",
    "StagedFeedbackDocument",
    "make_action_feedback_documents",
]
