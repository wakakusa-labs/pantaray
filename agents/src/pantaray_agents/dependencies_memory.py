"""Memory agent composition; shared runtime dependencies remain upstream."""

import pantaray_agents.dependencies as deps
from pantaray_agents.agents import InsightAgent


async def get_insight_agent() -> InsightAgent:
    """Compose the short Insight agent; it persists through the runtime, not a repo."""
    return InsightAgent(
        client=deps.get_llm_client(),
        llm_config={},
    )
