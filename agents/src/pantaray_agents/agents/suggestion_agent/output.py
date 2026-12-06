"""Validate and normalize the Suggestion decision run's submitted output."""

import json
import re

from pantaray_agents.schema.agent.suggestion import (
    SUGGESTION_GOAL_MAX_CHARS,
    SuggestionDecidedContent,
    SuggestionExtraction,
    SuggestionInteractionContract,
    SuggestionStructuredOutput,
    SuggestionTargetContext,
)


def normalize_target_context(
    target_context: SuggestionTargetContext | None,
) -> SuggestionTargetContext | None:
    if target_context is None:
        return None
    organization_name = target_context.organization_name
    project_name = target_context.project_name
    return SuggestionTargetContext(
        organization_name=organization_name.strip() or None
        if isinstance(organization_name, str)
        else None,
        project_name=project_name.strip() or None
        if isinstance(project_name, str)
        else None,
    )


# The summary opens with this section, which states the goal the Suggestion
# serves: the TODO line is written from it and the completion judge reads it.
_GOAL_SECTION = re.compile(
    r"\A### Target[ \t]*\n(?P<goal>.*?)(?=^### |\Z)", re.S | re.M
)


def suggestion_goal(suggestion_summary: str) -> str:
    """The goal the summary's opening Target section states."""

    match = _GOAL_SECTION.match(suggestion_summary.strip())
    goal = "" if match is None else match["goal"].strip()
    if not goal:
        raise ValueError(
            "suggestion_summary must open with `### Target` stating the goal "
            "and what shows it is reached"
        )
    if len(goal) > SUGGESTION_GOAL_MAX_CHARS:
        raise ValueError(
            f"the goal under `### Target` has {len(goal)} characters; state it "
            f"and what shows it is reached in at most {SUGGESTION_GOAL_MAX_CHARS}, "
            "since later checks read no further"
        )
    return goal


def checked_next_step(
    contract: SuggestionInteractionContract, next_step: str | None
) -> str | None:
    """The offer's next step, which an offer must have and a notice must not."""

    step = (next_step or "").strip()
    if contract == "action_offer" and not step:
        raise ValueError(
            "next_step is required for action_offer: what Pantaray does right "
            "after the user says yes. With no such step there is no suggestion: "
            "submit has_suggestion=false"
        )
    if contract == "message_only" and step:
        raise ValueError("next_step must be null for message_only")
    return step or None


def parse_suggestion_output(
    *,
    raw_text: str,
    parsed_output: SuggestionStructuredOutput | None,
) -> SuggestionExtraction:
    """SuggestionAgent 用の JSON-only LLM 出力を検証・正規化する。"""
    parsed = parsed_output
    if parsed is None:
        raw = (raw_text or "").strip()
        if not raw:
            raise ValueError("Empty structured suggestion response")
        loaded = json.loads(raw)
        parsed = SuggestionStructuredOutput.model_validate(loaded)

    key_point = parsed.key_point.strip()
    suggestion_summary = (
        parsed.suggestion_summary.strip()
        if isinstance(parsed.suggestion_summary, str)
        else None
    )
    target_context = normalize_target_context(parsed.target_context)

    if parsed.has_suggestion:
        if not key_point:
            raise ValueError("key_point must be non-empty when has_suggestion=true")
        if parsed.interaction_contract is None:
            raise ValueError(
                "interaction_contract is required when has_suggestion=true"
            )
        if not suggestion_summary:
            raise ValueError(
                "suggestion_summary must be non-empty when has_suggestion=true"
            )
        suggestion_goal(suggestion_summary)
        if target_context is None:
            raise ValueError(
                "target_context must be an object when has_suggestion=true"
            )
        decided: SuggestionDecidedContent = {
            "interaction_contract": parsed.interaction_contract,
            "key_point": key_point,
            "next_step": checked_next_step(
                parsed.interaction_contract, parsed.next_step
            ),
        }
        return {
            "thinking": None,
            "answer": "",
            "decided": decided,
            "suggestion_summary": suggestion_summary,
            "target_context": target_context,
            "prompt_text": "",
            "response_text": raw_text,
            "has_suggestion": True,
            "interaction_contract": parsed.interaction_contract,
            "artifacts": [],
            "todo_due": None,
            "todo_append": None,
            "followups": (),
            "todo": None,
        }

    if key_point or parsed.next_step:
        raise ValueError(
            "key_point and next_step must be empty when has_suggestion=false"
        )
    if parsed.interaction_contract is not None:
        raise ValueError("interaction_contract must be null when has_suggestion=false")
    if suggestion_summary:
        raise ValueError("suggestion_summary must be empty when has_suggestion=false")
    if target_context is not None:
        raise ValueError("target_context must be null when has_suggestion=false")
    return {
        "thinking": None,
        "answer": "",
        "decided": None,
        "suggestion_summary": None,
        "target_context": None,
        "prompt_text": "",
        "response_text": raw_text,
        "has_suggestion": False,
        "interaction_contract": None,
        "artifacts": [],
        "todo_due": None,
        "todo_append": None,
        "followups": (),
        "todo": None,
    }
