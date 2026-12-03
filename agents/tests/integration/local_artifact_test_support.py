from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from pantaray_agents.mock.mock_llm_client import MockLLMClient


def build_test_llm_client() -> MockLLMClient:
    client = MockLLMClient()
    client.files = SimpleNamespace(
        upload=MagicMock(
            return_value=SimpleNamespace(
                uri="gemini://capture-1",
                name="files/capture-1",
            )
        ),
        delete=MagicMock(),
    )
    return client
