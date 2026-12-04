"""Judging which TODOs are done after a short Insight and on a reply, with a fake model."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pantaray_agents import dependencies_memory
from pantaray_agents.agents.insight_agent.agent import InsightAgent
from pantaray_agents.agents.insight_agent.todo_completion import CompletionEvidence
from pantaray_agents.local_runtime.runtime.action_message_models import (
    StartedActionMessageResult,
)
from pantaray_agents.local_runtime.runtime.todo_completion_check import (
    complete_todos_after_insight,
)
from pantaray_agents.local_runtime.todos.model import Todo
from pantaray_agents.local_runtime.todos.reads import read_todo
from pantaray_agents.local_runtime.todos.writes import (
    create_todo_item,
    suggestion_todo_id,
)
from pantaray_agents.tasks import todo_completion_check

from .store_support import NOW, USER, T, execute, seed_action, seed_suggestion

SENT = "見積書を添付してお送りします。"


class _Models:
    """Names as done the TODOs whose text is in `done`, quoting `quote`."""

    def __init__(self, done: dict[str, str] | Exception) -> None:
        self.done = done
        self.requests: list[dict[str, Any]] = []

    async def generate_content(self, **kwargs: Any) -> Any:
        request = json.loads(kwargs["contents"][0])
        self.requests.append(request)
        if isinstance(self.done, Exception):
            raise self.done
        answer = {
            "done": [
                {"todo": todo["key"], "reason": "送っています。", "quotes": [quote]}
                for todo in request["todos"]
                for text, quote in self.done.items()
                if todo["text"] == text
            ]
        }
        return SimpleNamespace(
            text=json.dumps(answer, ensure_ascii=False),
            parsed=answer,
            usage_metadata={"prompt_tokens": 10, "completion_tokens": 5},
        )


def _agent(models: _Models) -> InsightAgent:
    return InsightAgent(
        client=SimpleNamespace(aio=SimpleNamespace(models=models)), llm_config={}
    )


def _todo(client_todo_id: str, text: str) -> str:
    created = create_todo_item(
        user_id=USER,
        client_todo_id=client_todo_id,
        project_id=None,
        organization_id=None,
        text=text,
        starts_on=None,
        due=None,
        clock=NOW,
    )
    assert isinstance(created, Todo)
    return created.todo_id


def _checked(todo_id: str) -> tuple[bool, str | None]:
    entry = read_todo(user_id=USER, todo_id=todo_id)
    assert entry is not None
    shown = entry.auto_completions[-1].reason if entry.auto_completions else None
    return entry.todo.check is not None, shown


EVIDENCE = CompletionEvidence(
    activity=f"11:00 メールで「{SENT}」と送信した。",
    records=(),
    external_changes=None,
    user_message=None,
)


async def test_after_an_insight_the_done_todo_is_checked_and_the_other_stays(
    db: Path,
) -> None:
    sent = _todo("c-1", "見積書を送る")
    open_ = _todo("c-2", "請求書を送る")

    await complete_todos_after_insight(
        runner=_agent(_Models({"見積書を送る": SENT, "請求書を送る": "請求書"})),
        user_id=USER,
        run_id="insight-1",
        evidence=EVIDENCE,
    )

    # 請求書 appears nowhere in the evidence, so its claim is dropped.
    assert _checked(sent) == (True, "送っています。")
    assert _checked(open_) == (False, None)


async def test_a_failed_judge_checks_nothing_and_raises_nothing(db: Path) -> None:
    sent = _todo("c-1", "見積書を送る")
    models = _Models(RuntimeError("upstream down"))

    await complete_todos_after_insight(
        runner=_agent(models), user_id=USER, run_id="insight-1", evidence=EVIDENCE
    )

    assert len(models.requests) == 1
    assert _checked(sent) == (False, None)


async def test_without_eligible_todos_the_model_is_not_asked(db: Path) -> None:
    models = _Models({})

    await complete_todos_after_insight(
        runner=_agent(models), user_id=USER, run_id="insight-1", evidence=EVIDENCE
    )

    assert models.requests == []


@pytest.mark.parametrize("inserted", [True, False])
async def test_a_reply_judges_its_suggestions_todo_on_the_users_words(
    db: Path, monkeypatch: pytest.MonkeyPatch, inserted: bool
) -> None:
    seed_suggestion(db, "s-1", "message_only")
    todo_id = suggestion_todo_id("s-1")
    execute(
        db,
        f"""INSERT INTO todo_items(todo_id, user_id, text, author, origin_kind,
          suggestion_id, starts_on, created_at) VALUES ('{todo_id}', '{USER}',
          '見積書を送る', 'ai', 'suggestion', 's-1', '2026-11-04', '{T}')""",
    )
    # The reply's own Action is running while the check runs.
    seed_action(
        db,
        "replied",
        message_id="m-1",
        status="processing",
        run="running",
        reply_to="s-1",
    )
    models = _Models({"見積書を送る": "もう送りました"})

    async def agent() -> InsightAgent:
        return _agent(models)

    monkeypatch.setattr(dependencies_memory, "get_insight_agent", agent)

    todo_completion_check.request_todo_check_on_reply(
        user_id=USER,
        suggestion_id="s-1",
        message="もう送りました",
        result=StartedActionMessageResult(
            disposition="started",
            action_id="replied",
            message_id="m-1",
            user_step_id="user-replied",
            action_status="processing",
            process_id="run-replied",
            job_id="job-replied",
            inserted=inserted,
        ),
    )
    for task in list(todo_completion_check._CHECKS):
        await task

    if inserted:
        assert models.requests[0]["evidence"]["user_message"] == "もう送りました"
        assert _checked(todo_id) == (True, "送っています。")
    else:
        # A replayed send was judged when it was first sent.
        assert models.requests == []
        assert _checked(todo_id) == (False, None)


async def test_good_on_a_suggestion_added_to_a_todo_judges_that_todo(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The added suggestion has no TODO of its own to judge.
    todo_id = _todo("c-added", "見積書を送る")
    seed_suggestion(db, "s-added", "message_only")
    execute(
        db,
        f"""INSERT INTO todo_suggestion_appends(suggestion_id, user_id, todo_id,
          notify, created_at) VALUES ('s-added', '{USER}', '{todo_id}', 0, '{T}')""",
    )
    models = _Models({})

    async def agent() -> InsightAgent:
        return _agent(models)

    monkeypatch.setattr(dependencies_memory, "get_insight_agent", agent)

    todo_completion_check.request_todo_check_on_good(
        user_id=USER, suggestion_id="s-added"
    )
    for task in list(todo_completion_check._CHECKS):
        await task

    assert [todo["text"] for todo in models.requests[0]["todos"]] == ["見積書を送る"]
