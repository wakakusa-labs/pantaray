from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

from tests.unit.local_runtime.todos.support import WEEK, WEEKLY_DUE, make_todo

from pantaray_agents.agents.core.mixins.llm_usage import CountingSink
from pantaray_agents.agents.insight_agent.agent import InsightAgent
from pantaray_agents.agents.insight_agent.record_verification import VerifiedRecord
from pantaray_agents.agents.insight_agent.todo_completion import (
    CompletionClaim,
    CompletionEvidence,
    JudgedTodo,
    build_todo_completion_request,
    judge_todo_completions,
    judged_todo,
    todos_to_judge,
    verify_completions,
)
from pantaray_agents.local_runtime.todos.model import (
    ActionConversation,
    ActiveRun,
    AiReport,
    ApprovalPendingRun,
    AutoCompletion,
    DeletionRequest,
    EndedRun,
    NoConversation,
    SuggestionConversation,
    SuggestionOrigin,
    TodoCheck,
)
from pantaray_agents.local_runtime.todos.reads import TodoEntry, TodoList
from pantaray_agents.local_runtime.tooling.suggestion_research.snapshot import (
    OPEN_TODOS_MAX,
)

SENT = "見積書を添付してお送りします。ご確認ください。"
RECORD = VerifiedRecord(
    event_id="event-1",
    observed_at="2026-11-02T02:00:00Z",
    app_name="Mail",
    bundle_id=None,
    window_title="Re: 見積の件",
    source="Re: 見積の件",
    speaker="user",
    shown_time="11:00",
    quote=SENT,
)
EVIDENCE = CompletionEvidence(
    activity="11:00 見積の件のスレッドを開いた。",
    records=(RECORD,),
    external_changes=None,
    user_message=None,
)


def _judged(todo_id: str = "todo-1", proposal: str | None = None) -> JudgedTodo:
    return JudgedTodo(
        todo_id=todo_id,
        text="見積書を送る",
        project_name=None,
        state="not_started",
        note=None,
        proposal=proposal,
        undone=(),
    )


def _claim(todo: str = "t1", *quotes: str) -> CompletionClaim:
    return CompletionClaim(
        todo=todo, reason="送信を確認しました。", quotes=list(quotes)
    )


def test_a_claim_stands_only_on_quotes_found_in_the_evidence() -> None:
    proposal = "見積書を送る文面を用意しました"
    todos = (_judged("todo-1", proposal=proposal), _judged("todo-2"))
    kept = verify_completions(
        [
            # Wrapped as the screen showed it, and one quote that is not there.
            _claim("t1", "見積書を添付して\n お送りします。", "送りました"),
            # Pantaray's own proposal is not evidence of the user's act.
            _claim("t2", proposal),
        ],
        todos=todos,
        evidence=EVIDENCE,
    )
    (completion,) = kept
    assert completion.todo_id == "todo-1"
    assert completion.quotes == ("見積書を添付して\n お送りします。",)


def test_unknown_and_repeated_keys_complete_nothing_extra() -> None:
    kept = verify_completions(
        [_claim("t9", SENT), _claim("t1", SENT), _claim("t1", SENT)],
        todos=(_judged(),),
        evidence=EVIDENCE,
    )
    assert [completion.todo_id for completion in kept] == ["todo-1"]


def _entry(todo_id: str, conversation: Any = None, **changes: Any) -> TodoEntry:
    return TodoEntry(
        todo=make_todo(todo_id=todo_id, **changes),
        conversation=conversation or NoConversation(),
        auto_completions=(),
        appended=(),
    )


def test_only_open_one_off_todos_free_of_pending_work_are_judged() -> None:
    report = AiReport(kind="partial", note="下書きまで", run_id="run-1", at="t")
    entries = (
        _entry("open"),
        _entry("checked", check=TodoCheck(by="user", at="t")),
        _entry("weekly", due=WEEKLY_DUE),
        _entry("too-long", text="送る。" * 200 + "承認が出るまで完了にしない"),
        _entry(
            "asked",
            deletion_request=DeletionRequest("r", "済み", "t", state="pending"),
        ),
        _entry(
            "declined",
            deletion_request=DeletionRequest("r", "済み", "t", state="declined"),
        ),
        _entry("running", ActionConversation("a1", ActiveRun("run-1"))),
        _entry("approving", ActionConversation("a2", ApprovalPendingRun("run-2"))),
        _entry(
            "ended",
            ActionConversation("a3", EndedRun("run-1", "success", None, None)),
            ai_report=report,
        ),
        _entry(
            "suggested",
            SuggestionConversation("s1", answered=False),
            origin=SuggestionOrigin("s1", "work"),
            author="ai",
        ),
    )
    judged = todos_to_judge(
        TodoList(today=WEEK, items=entries),
        project_names={"project-1": "営業"},
        proposals={"s1": "### Target\n" + "長い" * 400},
    )
    by_id = {todo.todo_id: todo for todo in judged}
    assert list(by_id) == ["open", "declined", "ended", "suggested"]
    assert (by_id["ended"].state, by_id["ended"].note) == ("partial", "下書きまで")
    assert by_id["open"].project_name == "営業"
    proposal = by_id["suggested"].proposal
    assert proposal is not None and proposal.startswith("### Target")
    assert proposal.endswith("[truncated]") and len(proposal) < 400


def test_the_newest_todos_are_kept_when_there_are_too_many() -> None:
    entries = tuple(_entry(f"todo-{index}") for index in range(OPEN_TODOS_MAX + 2))
    judged = todos_to_judge(
        TodoList(today=WEEK, items=entries), project_names={}, proposals={}
    )
    assert len(judged) == OPEN_TODOS_MAX
    assert judged[-1].todo_id == f"todo-{OPEN_TODOS_MAX + 1}"
    assert judged[0].todo_id == "todo-2"


class _Models:
    def __init__(self, answer: dict[str, Any]) -> None:
        self.answer = answer
        self.requests: list[dict[str, Any]] = []

    async def generate_content(self, **kwargs: Any) -> Any:
        self.requests.append(kwargs)
        return SimpleNamespace(
            text=json.dumps(self.answer, ensure_ascii=False),
            parsed=self.answer,
            usage_metadata={"prompt_tokens": 10, "completion_tokens": 5},
        )


async def test_the_judge_maps_its_answer_back_to_the_todos() -> None:
    models = _Models(
        {"done": [{"todo": "t2", "reason": "送信済みです。", "quotes": [SENT]}]}
    )
    client = SimpleNamespace(aio=SimpleNamespace(models=models))
    agent = InsightAgent(client=client, llm_config={})

    completions = await judge_todo_completions(
        agent,
        todos=(_judged("todo-1"), _judged("todo-2")),
        evidence=EVIDENCE,
        sink=CountingSink(),
    )

    assert [(item.todo_id, item.reason) for item in completions] == [
        ("todo-2", "送信済みです。")
    ]
    sent = json.loads(models.requests[0]["contents"][0])
    assert [todo["key"] for todo in sent["todos"]] == ["t1", "t2"]
    assert sent["evidence"]["records"][0]["quote"] == SENT


async def test_no_open_todo_sends_no_request() -> None:
    models = _Models({"done": []})
    client = SimpleNamespace(aio=SimpleNamespace(models=models))
    completions = await judge_todo_completions(
        InsightAgent(client=client, llm_config={}),
        todos=(),
        evidence=EVIDENCE,
        sink=CountingSink(),
    )
    assert completions == () and models.requests == []


def test_the_users_message_is_evidence_and_an_undo_goes_to_the_judge() -> None:
    undone = AutoCompletion(
        completion_id="c-1",
        run_id="insight-0",
        reason="送ったようです。",
        quotes=(SENT,),
        created_at="2026-11-04T01:00:00.000Z",
        undone_at="2026-11-04T02:00:00.000Z",
    )
    replied = ActionConversation("a1", ActiveRun("run-1"))
    entry = TodoEntry(
        todo=make_todo(todo_id="todo-1"),
        conversation=replied,
        auto_completions=(undone,),
        appended=(),
    )

    # The Action the user's message started does not hold that message's check back.
    assert (
        judged_todo(
            entry, today=WEEK, project_names={}, proposals={}, started_action_id="a2"
        )
        is None
    )
    judged = judged_todo(
        entry, today=WEEK, project_names={}, proposals={}, started_action_id="a1"
    )
    assert judged is not None and judged.undone == (undone,)
    request = json.loads(
        build_todo_completion_request(
            (judged,), replace(EVIDENCE, user_message="もう送りました")
        )
    )
    assert request["todos"][0]["undone"] == [
        {"reason": "送ったようです。", "quotes": [SENT]}
    ]
    kept = verify_completions(
        [_claim("t1", "もう送りました")],
        todos=(judged,),
        evidence=replace(EVIDENCE, user_message="もう送りました"),
    )
    assert [completion.quotes for completion in kept] == [("もう送りました",)]
