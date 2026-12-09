from __future__ import annotations

from typing import Final

LOCAL_ACTION_JOB_TYPE: Final[str] = "execute_action"
LOCAL_ACTION_FEEDBACK_JOB_TYPE: Final[str] = "review_action_feedback"
LOCAL_ACTION_SUBAGENT_JOB_TYPE: Final[str] = "execute_action_subagent"
LOCAL_SUGGESTION_JOB_TYPE: Final[str] = "generate_suggestion"
LOCAL_INSIGHT_JOB_TYPE: Final[str] = "generate_insight"
LOCAL_MEMORY_UPDATE_JOB_TYPE: Final[str] = "memory_update"
# Not a worker job: the chat's turns run on threads of their own and name their
# work this way in the trace, where a job names its job type.
CHAT_TURN_TRACE_TYPE: Final[str] = "chat_turn"

ACTION_PROCESS_KIND: Final[str] = "action"
ACTION_FEEDBACK_PROCESS_KIND: Final[str] = "post_action_pipeline"
ACTION_SUBAGENT_PROCESS_KIND: Final[str] = "action_subagent"
SUGGESTION_PROCESS_KIND: Final[str] = "suggestion"
INSIGHT_PROCESS_KIND: Final[str] = "insight"
MEMORY_PROCESS_KIND: Final[str] = "memory"

PROCESS_KIND_BY_JOB_TYPE: Final[dict[str, str]] = {
    LOCAL_ACTION_JOB_TYPE: ACTION_PROCESS_KIND,
    LOCAL_ACTION_FEEDBACK_JOB_TYPE: ACTION_FEEDBACK_PROCESS_KIND,
    LOCAL_ACTION_SUBAGENT_JOB_TYPE: ACTION_SUBAGENT_PROCESS_KIND,
    LOCAL_SUGGESTION_JOB_TYPE: SUGGESTION_PROCESS_KIND,
    LOCAL_INSIGHT_JOB_TYPE: INSIGHT_PROCESS_KIND,
    LOCAL_MEMORY_UPDATE_JOB_TYPE: MEMORY_PROCESS_KIND,
}
