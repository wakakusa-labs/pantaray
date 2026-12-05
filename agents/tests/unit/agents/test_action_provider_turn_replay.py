"""思考の項目を戻すかどうかを、走りの側で決める規則（誰のものか、拒否されたら外す）。"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest

from pantaray_agents.agents.action_agent import ActionAgent
from pantaray_agents.agents.action_agent.runtime.handlers.nodes.llm.context_budget import (
    PreparedWindow,
)
from pantaray_agents.agents.action_agent.runtime.handlers.nodes.llm.provider_turns import (
    load_action_provider_turns,
)
from pantaray_agents.agents.action_agent.runtime.handlers.nodes.llm.send import (
    send_executing_turn,
)
from pantaray_agents.agents.action_agent.services.token_accounting_service import (
    StateTokenSink,
)
from pantaray_agents.agents.core.mixins.llm_tool_use_mixin import ActionTurnReply
from pantaray_agents.conversation import provider_turns
from pantaray_agents.conversation.provider_turns import ProviderTurnStore
from pantaray_agents.local_runtime.runtime.connection_store import (
    ApiKeyConnection,
    ChatGptConnection,
    ChatGptCredential,
    LlmConnection,
    request_llm_connection,
)
from pantaray_agents.repositories.runtime_ports import ActionRepositoryPort
from pantaray_agents.schema.agent.action import ActionProviderTurnRecord
from pantaray_agents.schema.repositories.repository import RepositoryResult
from pantaray_llm.contracts.action_turn import LlmActionTurnResponse, LlmCommentary
from pantaray_llm.contracts.conversation import (
    LlmProviderTurn,
    LlmTurnAssistantItem,
    OpenAiProviderTurn,
)
from pantaray_llm.errors import (
    PROXY_INVALID_INPUT,
    PROXY_UPSTREAM_RATE_LIMITED,
    LlmProxyExecutionError,
)
from pantaray_llm.profiles.llm import ACTION_EXECUTING_PROFILE_ID

_IDENTITY = "api_key:openai:gpt-5.6-sol:0123456789abcdef"
_STEP_ID = "think-step"
_TURN = OpenAiProviderTurn(
    provider="openai",
    items=[{"type": "reasoning", "id": "rs_1", "encrypted_content": "opaque"}],
)
_RECORD = ActionProviderTurnRecord(turn=_TURN, identity=_IDENTITY, fingerprint="fp")


def _refused_input() -> LlmProxyExecutionError:
    return LlmProxyExecutionError(
        error_code=PROXY_INVALID_INPUT,
        error_message="OpenAI rejected the input.",
        retryable=False,
        upstream_status_code=400,
        upstream_code="invalid_request_error",
    )


def _window(store: ProviderTurnStore) -> PreparedWindow:
    """One item, carrying this store's turn or not, as the real window would."""
    record = store.turns.get(_STEP_ID)
    return PreparedWindow(
        prompt="HEAD",
        recorded_prompt="HEAD",
        conversation=[
            LlmTurnAssistantItem(
                type="assistant",
                text=["調べます。"],
                provider_turn=None if record is None else record.turn,
            )
        ],
        fingerprint="with" if record is not None else "without",
        turn_context=None,
        world_state=None,
        file_inputs=(),
        history_bytes=0,
        rendered_bytes=0,
    )


def _reply(response: LlmActionTurnResponse) -> ActionTurnReply:
    return ActionTurnReply(response=response, provider_turn=None)


async def _send(
    store: ProviderTurnStore,
    *,
    responses: list[object],
    connection: LlmConnection | None = None,
) -> tuple[ActionTurnReply, PreparedWindow, Any]:
    agent = SimpleNamespace(_generate_llm_action_turn=AsyncMock(side_effect=responses))
    turn, sent = await send_executing_turn(
        cast(ActionAgent, agent),
        sink=cast(StateTokenSink, None),
        prepared=_window(store),
        prepare=lambda: _window(store),
        store=store,
        connection=connection,
        tools=(),
        max_parallel_tool_calls=1,
        system_instruction="SYS",
    )
    return turn, sent, agent._generate_llm_action_turn


def _store() -> ProviderTurnStore:
    return ProviderTurnStore(identity=_IDENTITY, turns={_STEP_ID: _RECORD})


def _replayed(mock: Any) -> list[LlmProviderTurn | None]:
    return [
        cast(LlmTurnAssistantItem, call.kwargs["conversation"][0]).provider_turn
        for call in mock.await_args_list
    ]


# --- 拒否されたときの 1 回だけの再送 -------------------------------------------


@pytest.mark.asyncio
async def test_a_refused_input_resends_the_same_turn_without_the_thinking() -> None:
    accepted = LlmActionTurnResponse(
        mode="action_turn",
        calls=[],
        messages=[
            LlmCommentary(phase="commentary", source_message_id="m1", text="了解")
        ],
    )
    store = _store()

    turn, sent, mock = await _send(
        store, responses=[_refused_input(), _reply(accepted)]
    )

    assert turn.response is accepted
    assert _replayed(mock) == [_TURN, None]
    # The response's own turn is recorded behind what was actually sent.
    assert sent.fingerprint == "without"
    assert store.turns == {}
    # A turn the run receives after that goes back as usual.
    store.accept(step_id="next-step", turn=_TURN, fingerprint=sent.fingerprint)
    assert list(store.turns) == ["next-step"]


@pytest.mark.asyncio
async def test_a_second_refusal_is_raised_as_the_fault_it_is() -> None:
    """再送しても 400 なら、思考ではない入力の誤りなので今までどおり失敗する。"""

    store = _store()

    with pytest.raises(LlmProxyExecutionError) as raised:
        await _send(store, responses=[_refused_input(), _refused_input()])

    assert raised.value.error_code == PROXY_INVALID_INPUT


@pytest.mark.asyncio
async def test_a_refusal_of_a_turn_that_carried_none_is_raised_where_it_was() -> None:
    """思考を載せていない要求の 400 は、ほかの入力の誤り。再送で隠さない。"""

    store = ProviderTurnStore(identity=_IDENTITY)

    with pytest.raises(LlmProxyExecutionError):
        await _send(store, responses=[_refused_input()])


@pytest.mark.asyncio
async def test_a_refusal_our_own_checks_made_keeps_the_thinking() -> None:
    """送る前に自分の検査で止めた要求は、提供元の拒否ではない。思考を捨てて再送しない。"""

    store = _store()
    local = LlmProxyExecutionError(
        error_code=PROXY_INVALID_INPUT,
        error_message="Image inputs exceed the aggregate decoded pixel limit.",
        retryable=False,
        media_failure_reason="invalid_image",
    )

    with pytest.raises(LlmProxyExecutionError) as raised:
        await _send(store, responses=[local])

    assert raised.value is local
    assert store.turns == {_STEP_ID: _RECORD}


@pytest.mark.asyncio
async def test_a_failure_that_is_not_a_refused_input_is_never_resent() -> None:
    store = _store()

    rate_limited = LlmProxyExecutionError(
        error_code=PROXY_UPSTREAM_RATE_LIMITED,
        error_message="Slow down.",
        retryable=True,
    )

    with pytest.raises(LlmProxyExecutionError):
        await _send(store, responses=[rate_limited])

    # The transport owns its own retries; nothing here touched the thinking.
    assert store.turns == {_STEP_ID: _RECORD}


# --- 誰のものかで決める --------------------------------------------------------


def test_a_turn_is_kept_only_under_the_account_that_issued_it() -> None:
    """どこにも届かない経路（未設定）では要求を送らないので記録も無い。"""

    assert (
        ProviderTurnStore(identity=None).accept(
            step_id=_STEP_ID, turn=_TURN, fingerprint="fp"
        )
        is None
    )

    store = ProviderTurnStore(identity=_IDENTITY)
    record = store.accept(step_id=_STEP_ID, turn=_TURN, fingerprint="fp")

    assert record == _RECORD
    assert store.turns == {_STEP_ID: _RECORD}


def test_a_turn_sent_as_one_string_is_not_kept() -> None:
    """文字列で送った要求には会話の接頭辞がなく、戻す場所もない。"""

    store = ProviderTurnStore(identity=_IDENTITY)

    assert store.accept(step_id=_STEP_ID, turn=_TURN, fingerprint=None) is None
    assert store.turns == {}


def test_model_switch_drops_the_old_models_opaque_turns() -> None:
    store = _store()
    new_identity = _IDENTITY.replace("gpt-5.6-sol", "gpt-6-luna")

    store.use_identity(new_identity)

    assert store.turns == {}
    record = store.accept(step_id="next-step", turn=_TURN, fingerprint="fp")
    assert record is not None and record.identity == new_identity


@pytest.mark.asyncio
async def test_model_switch_does_not_replay_the_old_turn_on_the_next_send() -> None:
    accepted = LlmActionTurnResponse(
        mode="action_turn",
        calls=[],
        messages=[
            LlmCommentary(phase="commentary", source_message_id="m1", text="了解")
        ],
    )
    store = _store()
    store.use_identity(_IDENTITY.replace("gpt-5.6-sol", "gpt-6-luna"))

    _, _, mock = await _send(store, responses=[_reply(accepted)])

    assert _replayed(mock) == [None]


@pytest.mark.asyncio
async def test_replay_and_send_keep_one_connection_snapshot() -> None:
    connection = ApiKeyConnection(
        provider="openai", model="gpt-6-luna", api_key="sk-not-a-real-key"
    )
    accepted = LlmActionTurnResponse(
        mode="action_turn",
        calls=[],
        messages=[
            LlmCommentary(phase="commentary", source_message_id="m1", text="了解")
        ],
    )
    store = _store()
    seen: list[LlmConnection | None] = []

    async def respond(**_kwargs: object) -> ActionTurnReply:
        seen.append(request_llm_connection())
        return _reply(accepted)

    agent = SimpleNamespace(_generate_llm_action_turn=AsyncMock(side_effect=respond))

    await send_executing_turn(
        cast(ActionAgent, agent),
        sink=cast(StateTokenSink, None),
        prepared=_window(store),
        prepare=lambda: _window(store),
        store=store,
        connection=connection,
        tools=(),
        max_parallel_tool_calls=1,
        system_instruction="SYS",
    )

    assert seen == [connection]
    assert _replayed(agent._generate_llm_action_turn) == [_TURN]


def _identity(
    monkeypatch: pytest.MonkeyPatch,
    *,
    route: str,
    connection: LlmConnection | None = None,
) -> str | None:
    monkeypatch.setattr(provider_turns, "read_llm_route", lambda: route)
    monkeypatch.setattr(provider_turns, "peek_llm_connection", lambda: connection)
    identity, _ = provider_turns.read_provider_turn_target(
        inference_profile=ACTION_EXECUTING_PROFILE_ID
    )
    return identity


def test_the_cloud_route_is_named_by_the_route_and_the_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cloud では思考を出したのは運用側の口座で、鍵もモデルもここからは見えない。

    分かるのは要求した profile までで、Cloud はそれを 1 つのモデルへ解決する。
    """

    connection = ApiKeyConnection(
        provider="openai", model="gpt-6-luna", api_key="sk-not-a-real-key"
    )
    cloud = _identity(monkeypatch, route="cloud", connection=connection)
    direct = _identity(monkeypatch, route="direct", connection=connection)

    assert cloud == f"cloud:{ACTION_EXECUTING_PROFILE_ID}"
    assert cloud is not None and "sk-not-a-real-key" not in cloud
    # 経路を変えて再開した Action は、もう一方の経路で得た思考を読み戻さない。
    assert direct is not None and cloud != direct
    assert _identity(monkeypatch, route="unconfigured") is None


def test_direct_replay_identity_is_built_from_the_connection_to_send(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = ApiKeyConnection(
        provider="openai", model="gpt-6-luna", api_key="sk-not-a-real-key"
    )
    monkeypatch.setattr(provider_turns, "read_llm_route", lambda: "direct")
    monkeypatch.setattr(provider_turns, "peek_llm_connection", lambda: connection)

    identity, snapshot = provider_turns.read_provider_turn_target(
        inference_profile=ACTION_EXECUTING_PROFILE_ID
    )

    assert snapshot is connection
    assert identity is not None and ":gpt-6-luna:" in identity


def test_a_named_model_is_sent_only_where_the_connection_offers_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A subagent whose instructions name a model runs on it, or fails saying so."""

    chatgpt = ChatGptConnection(
        model="gpt-6.1-sol",
        credential=ChatGptCredential(
            access_token="not-a-token",
            expires_at="2999-01-01T00:00:00+00:00",
            account_id="account-1",
        ),
    )
    monkeypatch.setattr(provider_turns, "read_llm_route", lambda: "direct")
    monkeypatch.setattr(provider_turns, "peek_llm_connection", lambda: chatgpt)

    def target(model: str | None) -> tuple[str | None, LlmConnection | None]:
        return provider_turns.read_provider_turn_target(
            inference_profile=ACTION_EXECUTING_PROFILE_ID, model=model
        )

    assert target(None) == (target(None)[0], chatgpt)
    identity, connection = target("gpt-6-luna")
    assert connection == replace(chatgpt, model="gpt-6-luna")
    assert identity is not None and ":gpt-6-luna:" in identity
    # Only the ChatGPT catalog counts on a ChatGPT connection.
    with pytest.raises(provider_turns.ModelNotAvailable, match="gpt-6-astra"):
        target("gpt-9")
    # A model outside the catalog is still the user's own when they set it.
    custom = ApiKeyConnection(provider="openai", model="ft:custom", api_key="sk-x")
    monkeypatch.setattr(provider_turns, "peek_llm_connection", lambda: custom)
    assert target("ft:custom")[1] == custom
    with pytest.raises(provider_turns.ModelNotAvailable):
        target("claude-opus-5-5")
    monkeypatch.setattr(provider_turns, "read_llm_route", lambda: "cloud")
    with pytest.raises(provider_turns.ModelNotAvailable, match="Pantaray Cloud"):
        target("gpt-6-luna")


@pytest.mark.asyncio
async def test_a_cloud_run_reads_back_what_the_same_route_and_profile_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(provider_turns, "read_llm_route", lambda: "cloud")
    repository = SimpleNamespace(
        get_action_provider_turns=AsyncMock(
            return_value=RepositoryResult(data={_STEP_ID: _RECORD})
        )
    )

    store = await load_action_provider_turns(
        cast(ActionRepositoryPort, repository),
        user_id="user-1",
        action_id="action-1",
        inference_profile=ACTION_EXECUTING_PROFILE_ID,
    )

    assert repository.get_action_provider_turns.await_args.kwargs["identity"] == (
        f"cloud:{ACTION_EXECUTING_PROFILE_ID}"
    )
    assert store.turns == {_STEP_ID: _RECORD}
