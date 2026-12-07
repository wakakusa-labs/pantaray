"""Assemble what one Executing THINK sends to the provider.

The prompt template ends at its ``{action_history}`` seam, and everything before
it is the head: the request's own user message, with the history's items after
it. A template without the seam is sent as one string with the history last.

The head is rendered once, from the values the Action's first turn saw, and kept
in the run state; what a later turn reads differently reaches the model as an
update in its turn context (``support/world_state.py``), and a turn that reads
nothing new sends no turn context at all.

A subagent the Supervisor spawns is sent the same head and the same system
instruction but for its role's section, as a Codex child gets its parent's base
instructions and AGENTS.md (``codex-rs/core/src/agent/child_config.rs``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from string import Formatter
from typing import TYPE_CHECKING

from pantaray_agents.agents.action_agent.runtime.agents_md import (
    PANTARAY_DEFAULT_AGENTS_MD,
)
from pantaray_agents.agents.action_agent.runtime.state import HistoryEntry
from pantaray_agents.agents.action_agent.runtime.tool_attachments import (
    collect_state_prompt_file_inputs,
)
from pantaray_agents.agents.action_agent.support.conversation_projection import (
    project_action_conversation,
)
from pantaray_agents.agents.action_agent.support.world_state import (
    WorldState,
    WorldStateUpdate,
    world_state_fields,
)
from pantaray_agents.agents.action_agent.tools.todo_tools import fill_todo_tool_rule
from pantaray_agents.config_tunables import load_local_runtime_tunables
from pantaray_agents.conversation.budget import input_bytes
from pantaray_agents.conversation.prefix import (
    TURN_CONTEXT_HEADING,
    fingerprint_request,
)
from pantaray_agents.schema.agent.action import ActionProviderTurnRecord
from pantaray_agents.schema.agent.action_history import SUPERVISOR_SCOPE_HANDLE
from pantaray_agents.utils.local_time import local_now_for_model
from pantaray_llm.contracts.tool_use import LlmToolDefinition

from .context_budget import PreparedWindow, prepare_window
from .integrations_state import render_integrations_state

if TYPE_CHECKING:  # pragma: no cover
    from pantaray_agents.agents.action_agent import ActionAgent
    from pantaray_agents.agents.action_agent.runtime.graph import ActionGraphRuntime
    from pantaray_agents.agents.action_agent.runtime.state import ActionAgentState
    from pantaray_agents.agents.action_agent.services.prompt_rendering_service import (
        PromptRenderingService,
    )

HISTORY_PLACEHOLDER = "{action_history}"
ROLE_RULES_PLACEHOLDER = "{role_rules}"
MAX_PARALLEL_TOOL_CALLS_PLACEHOLDER = "{max_parallel_tool_calls}"
SUPERVISOR_ROLE = "supervisor"
SUBAGENT_ROLE = "subagent"
_FINAL_ANSWER_LANGUAGE_PLACEHOLDER = "{final_answer_language}"
# Head fields added after Actions had recorded heads, with the value those
# Actions showed: the integrations section was simply absent.
_FIELDS_ADDED_TO_RECORDED_HEADS: dict[str, str] = {"integrations_state": ""}


@dataclass(frozen=True, slots=True)
class ExecutingTurn:
    """The parts of one Executing THINK that are fixed across repair attempts.

    The frozen head is the cache prefix, and on Anthropic it is also what a
    replayed thinking signature is verified against. A rebuilt history window
    adds its retrieval notice to the head it sends and fingerprints.
    """

    head: str
    system_instruction: str
    tools: tuple[LlmToolDefinition, ...]
    scope_handles: tuple[str, ...]
    sends_conversation: bool
    # What the head shows that this run may have read differently; None when
    # the turn is sent as one string, which shows this run's values throughout.
    world_state: WorldState | None = None

    def prepare(
        self,
        state: ActionAgentState,
        *,
        rendering: PromptRenderingService,
        repair_notice: str,
        provider_turns: Mapping[str, ActionProviderTurnRecord],
    ) -> PreparedWindow:
        def assemble(
            visible: ActionAgentState, boundary: int, history_notice: str
        ) -> PreparedWindow:
            return self._assemble(
                visible,
                rendering=rendering,
                repair_notice=repair_notice,
                provider_turns=provider_turns,
                boundary=boundary,
                history_notice=history_notice,
            )

        return prepare_window(state, rendering=rendering, assemble=assemble)

    def _assemble(
        self,
        state: ActionAgentState,
        *,
        rendering: PromptRenderingService,
        repair_notice: str,
        provider_turns: Mapping[str, ActionProviderTurnRecord],
        boundary: int,
        history_notice: str,
    ) -> PreparedWindow:
        head = self.head + (f"\n\n{history_notice}\n\n" if history_notice else "")
        history = rendering.format_history(state, omit_before_step_number=boundary)
        entries = rendering.history_entries(state)
        update = self._world_state_update(entries, boundary=boundary)
        # The string rendering carries no recorded turn context, so it always
        # shows everything that differs from the head, whichever shape is sent.
        since_head = self._world_state_update((), boundary=boundary)
        recorded = (
            head
            + history
            + ("" if since_head is None else f"\n\n{since_head.text}")
            + repair_notice
        )
        projection = (
            project_action_conversation(
                entries,
                omit_before_step_number=boundary,
                request_fingerprint=fingerprint_request(
                    head=head,
                    system_instruction=self.system_instruction,
                    tools=self.tools,
                ),
                turn_context=(
                    None if update is None else TURN_CONTEXT_HEADING + update.text
                ),
                repair_notice=repair_notice,
                provider_turns=provider_turns,
            )
            if self.sends_conversation
            else None
        )
        # The omission boundary is resolved against the string rendering, so the
        # history's share is measured there whichever shape is sent; the input
        # estimate measures the shape that actually goes upstream, and the hard
        # 85% check after a rebuild is what keeps the two units safe together.
        history_bytes = input_bytes(history)
        tool_bytes = sum(
            len(tool.model_dump_json().encode("utf-8")) for tool in self.tools
        )
        if projection is None:
            return PreparedWindow(
                prompt=recorded,
                recorded_prompt=recorded,
                conversation=None,
                fingerprint=None,
                turn_context=None,
                world_state=None,
                file_inputs=tuple(
                    collect_state_prompt_file_inputs(
                        state=state,
                        prompt=recorded,
                        scope_handles=self.scope_handles,
                    )
                ),
                history_bytes=history_bytes,
                rendered_bytes=input_bytes(recorded, self.system_instruction)
                + tool_bytes,
            )
        return PreparedWindow(
            prompt=head,
            recorded_prompt=recorded,
            conversation=projection.conversation,
            fingerprint=projection.fingerprint,
            turn_context=projection.turn_context,
            world_state=None if update is None else update.values,
            file_inputs=projection.file_inputs,
            history_bytes=history_bytes,
            # Media rides on the same request but outside the serialized items,
            # as it did outside the prompt text, and stays in the measured
            # provider baseline rather than in this estimate.
            # A replayed turn's opaque payload stays out for the same reason:
            # 1,300 bytes of encrypted state cost about 20 input tokens, so
            # bytes / 4 would overstate it some fifteen times.
            rendered_bytes=input_bytes(head, self.system_instruction)
            + tool_bytes
            + sum(
                len(item.model_dump_json(exclude={"provider_turn"}).encode("utf-8"))
                for item in projection.conversation
            ),
        )

    def _world_state_update(
        self, entries: Sequence[HistoryEntry], *, boundary: int
    ) -> WorldStateUpdate | None:
        if self.world_state is None:
            return None
        return self.world_state.update_since(entries, omit_before_step_number=boundary)


async def build_executing_turn(
    agent: ActionAgent,
    state: ActionAgentState,
    runtime: ActionGraphRuntime,
    *,
    tools: tuple[LlmToolDefinition, ...],
) -> ExecutingTurn:
    """Render this turn's head and decide how to send it.

    The first turn sent as a conversation records the head's field values in
    the run state, so every later turn of the Action sends the same head.
    """

    rendering = runtime.services.rendering
    head_template, sends_conversation = _split_head(agent.executing_prompt)
    fields = {
        "request_summary": rendering.render_request_summary(state),
        "target_context": rendering.render_target_context(state),
        "memory_context_model": rendering.render_memory_context_model(),
        "memory_indexes": state["context"].get("memory_indexes", ""),
        "current_time": local_now_for_model(),
        "workspace_path_contract": rendering.render_workspace_path_contract(state),
        "workspace_context_rules": rendering.render_workspace_context_rules(),
        "workspace_context_prompt": rendering.render_workspace_context_prompt(state),
        "pantaray_default_agents_md": PANTARAY_DEFAULT_AGENTS_MD,
        "agents_md_instructions": _agents_md_section(state),
        "integrations_state": await render_integrations_state(state),
    }
    head: str | None = None
    world_state = None
    if sends_conversation:
        context = state["context"]
        recorded = context.get("executing_head_fields", {})
        # Recorded on the Action's first turn. A field the head gained since
        # (an Action that outlived a template change) is frozen once, now.
        unrecorded = {
            name: fields[name]
            for name in _field_names(head_template)
            if name not in recorded
        }
        if unrecorded:
            recorded = {**recorded, **unrecorded}
            context["executing_head_fields"] = recorded
        head = frozen_executing_head(agent, state)
        shown = world_state_fields(recorded)
        world_state = WorldState(
            head={name: recorded[name] for name in shown},
            current={name: fields[name] for name in shown},
            template=agent.executing_world_state_update,
        )
    return ExecutingTurn(
        head=head_template.format(**fields) if head is None else head,
        system_instruction=_system_instruction(
            agent, language=runtime.request.language
        ),
        tools=tools,
        scope_handles=supervisor_prompt_scope_handles(state),
        sends_conversation=sends_conversation,
        world_state=world_state,
    )


def frozen_executing_head(agent: ActionAgent, state: ActionAgentState) -> str:
    """The head this Action's first conversation turn froze, byte for byte.

    Every later Supervisor turn sends it, and so does every subagent the
    Supervisor spawns: the child works from the Action as the Supervisor's head
    shows it, and children of one Supervisor share it as their cache prefix.
    """

    head_template, _ = _split_head(agent.executing_prompt)
    # A head without fields records none; one with fields fails to format.
    recorded = state["context"].get("executing_head_fields", {})
    # A checkpoint resumed straight into ACT reaches here before any turn has
    # frozen a field the head gained since. Each such field is frozen at the
    # value the Action showed before it existed, and a later turn that reads
    # otherwise sends an update.
    added = {
        name: value
        for name, value in _FIELDS_ADDED_TO_RECORDED_HEADS.items()
        if recorded and name not in recorded and name in _field_names(head_template)
    }
    if added:
        recorded = {**recorded, **added}
        state["context"]["executing_head_fields"] = recorded
    return head_template.format(**recorded)


def _field_names(template: str) -> set[str]:
    return {name for _, name, _, _ in Formatter().parse(template) if name is not None}


def role_system_instruction(instruction: str, *, role_rule: str) -> str:
    """The shared Executing rules with one role's own section in place.

    The Supervisor and its subagents run under the same per-turn call limit,
    read from the one tunable that also cuts their turns.
    """

    max_parallel = load_local_runtime_tunables().action_agent.max_parallel_tool_calls
    return instruction.replace(ROLE_RULES_PLACEHOLDER, role_rule).replace(
        MAX_PARALLEL_TOOL_CALLS_PLACEHOLDER, str(max_parallel)
    )


def _split_head(prompt: str) -> tuple[str, bool]:
    """The head template, and whether the history is sent as items after it."""

    # Splitting on the placeholder rather than substituting into it is what
    # gives the history a place of its own. A template that omits the
    # placeholder puts the history last, which is where it already grows.
    head_template, seam, tail_template = prompt.partition(HISTORY_PLACEHOLDER)
    if tail_template.strip():
        # Whatever follows the history is sent on every turn whether or not it
        # changed; it belongs in the head or in a world-state section instead.
        raise ValueError("The executing prompt must end with {action_history}.")
    return head_template, bool(seam)


def _agents_md_section(state: ActionAgentState) -> str:
    # Its own paragraph after Workspace Context, and nothing at all when absent.
    instructions = state["context"].get("agents_md_instructions", "")
    return f"\n\n{instructions}" if instructions else ""


def supervisor_prompt_scope_handles(state: ActionAgentState) -> tuple[str, ...]:
    """Every scope whose rows can own media the Supervisor prompt references."""

    return (SUPERVISOR_SCOPE_HANDLE, *state["goal_conversations"].keys())


def _system_instruction(agent: ActionAgent, *, language: str) -> str:
    instruction = (
        agent.executing_system_instruction
        or f"{agent.DEFAULT_SYSTEM_INSTRUCTION} Answer in English."
    ).replace(
        _FINAL_ANSWER_LANGUAGE_PLACEHOLDER,
        "Japanese" if language == "ja" else "English",
    )
    if ROLE_RULES_PLACEHOLDER not in instruction:
        return instruction
    return fill_todo_tool_rule(
        role_system_instruction(
            instruction, role_rule=agent.executing_role_rule(SUPERVISOR_ROLE)
        )
    )


__all__ = [
    "ROLE_RULES_PLACEHOLDER",
    "SUBAGENT_ROLE",
    "SUPERVISOR_ROLE",
    "ExecutingTurn",
    "build_executing_turn",
    "frozen_executing_head",
    "role_system_instruction",
    "supervisor_prompt_scope_handles",
]
