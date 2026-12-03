"""Replay the TODO completion judge over past short Insights of a local database.

For each successful short Insight since `--since`, it rebuilds the TODO list as
it stood when that Insight was saved (the rows added and not deleted by then,
without the check, report or deletion request each got later), keeps the TODOs
`todos_to_judge` keeps, and runs the judge on that Insight's activity log and
verified records. Two inputs are today's, not that time's: each TODO's
conversation, and no change block, since the connected services' block is not
stored. The database is opened read-only and nothing is written to it.

The model is reached over the direct OpenAI route with OPENAI_API_KEY, or with
`--provider chatgpt` over the ChatGPT route the app uses, signed in with the
Codex CLI's `~/.codex/auth.json` (read in-process, never printed). Each Insight
writes one JSON line to `--out`: the TODOs judged, the raw answer, the verified
completions and token usage. The output holds private data: keep it outside
the repository.

    PYTHONPATH=src:packages/pantaray-llm/src .venv/bin/python \\
      scripts/live/todo_completion_replay.py --db <app data>/local-backend.sqlite3 \\
      --provider chatgpt --out /tmp/todo-judge.jsonl
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import random
import sqlite3
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from pantaray_agents.agents.core.mixins.llm_usage import CountingSink
from pantaray_agents.agents.insight_agent.agent import InsightAgent
from pantaray_agents.agents.insight_agent.record_verification import VerifiedRecord
from pantaray_agents.agents.insight_agent.todo_completion import (
    CompletionEvidence,
    judge_todo_completions,
    todos_to_judge,
)
from pantaray_agents.local_runtime.llm_proxy.client import LocalLlmProxyClient
from pantaray_agents.local_runtime.runtime.connection_store import (
    ApiKeyConnection,
    ChatGptConnection,
    ChatGptCredential,
    set_llm_connection,
)
from pantaray_agents.local_runtime.runtime.identity import register_logged_out_owner
from pantaray_agents.local_runtime.runtime.session_store import mark_configured
from pantaray_agents.local_runtime.todos.conversation import (
    resolve_todo_conversations,
)
from pantaray_agents.local_runtime.todos.db import TODO_SELECT, todo_from_row
from pantaray_agents.local_runtime.todos.model import Todo
from pantaray_agents.local_runtime.todos.reads import TodoEntry, TodoList
from pantaray_agents.local_runtime.todos.week import local_date_at
from pantaray_agents.utils.local_time import local_zone_name
from pantaray_agents.utils.trace_context import TraceContextManager

DEFAULT_MODEL = "gpt-6.2-sol"


class _Recorder:
    """Keeps the model's raw answer and usage per request."""

    def __init__(self, models: Any) -> None:
        self.models = models
        self.answers: list[str] = []
        self.usage: list[dict[str, int | None]] = []

    async def generate_content(self, **kwargs: Any) -> Any:
        response = await self.models.generate_content(**kwargs)
        self.answers.append(str(response.text))
        self.usage.append(dict(response.usage_metadata or {}))
        return response


def _insights(
    connection: sqlite3.Connection, *, since: str, ids: list[str]
) -> list[sqlite3.Row]:
    where = "insights.status = 'success' AND insights.created_at >= ?"
    params: list[str] = [since]
    if ids:
        where += f" AND insights.insight_id IN ({','.join('?' * len(ids))})"
        params += ids
    return connection.execute(
        "SELECT insights.insight_id, insights.user_id, insights.created_at, "
        "activity.description FROM agent_insights AS insights "
        "JOIN activity_logs AS activity ON activity.log_id = insights.insight_id "
        f"WHERE {where} ORDER BY insights.created_at",
        params,
    ).fetchall()


def _as_of(todo: Todo, at: str) -> Todo | None:
    """The row as it stood at `at`, or None when it was deleted by then."""

    if todo.deletion is not None and todo.deletion.at <= at:
        return None
    return replace(
        todo,
        check=todo.check if todo.check and todo.check.at <= at else None,
        ai_report=(
            todo.ai_report if todo.ai_report and todo.ai_report.at <= at else None
        ),
        deletion_request=(
            todo.deletion_request
            if todo.deletion_request and todo.deletion_request.requested_at <= at
            else None
        ),
        deletion=None,
    )


def _todo_list(
    connection: sqlite3.Connection, *, user_id: str, at: str, zone: ZoneInfo
) -> TodoList:
    rows = connection.execute(
        f"SELECT {TODO_SELECT} FROM todo_items AS todo "
        "WHERE todo.user_id = ? AND todo.created_at <= ? "
        "ORDER BY todo.created_at, todo.todo_id",
        (user_id, at),
    ).fetchall()
    todos = [
        todo
        for todo in (_as_of(todo_from_row(row), at) for row in rows)
        if todo is not None
    ]
    # Today's conversation: whether an Action was running then is not stored.
    conversations = resolve_todo_conversations(connection, user_id=user_id, todos=todos)
    return TodoList(
        today=local_date_at(at, zone),
        items=tuple(
            TodoEntry(todo=todo, conversation=conversations[todo.todo_id])
            for todo in todos
        ),
    )


def _evidence(
    connection: sqlite3.Connection, *, insight_id: str, activity: str
) -> CompletionEvidence:
    records = connection.execute(
        "SELECT event_id, observed_at, app_name, bundle_id, window_title, source, "
        "speaker, shown_time, quote FROM source_records WHERE run_id = ? "
        "ORDER BY observed_at, record_id",
        (insight_id,),
    ).fetchall()
    return CompletionEvidence(
        activity=activity,
        records=tuple(VerifiedRecord(*record) for record in records),
        external_changes=None,
    )


async def _replay_one(
    connection: sqlite3.Connection,
    row: sqlite3.Row,
    *,
    zone: ZoneInfo,
    agent: InsightAgent,
    recorder: _Recorder,
) -> dict[str, Any]:
    insight_id, user_id, at, activity = row
    todo_list = _todo_list(connection, user_id=user_id, at=at, zone=zone)
    projects = dict(
        connection.execute(
            "SELECT project_id, display_name FROM workspace_projects WHERE user_id = ?",
            (user_id,),
        ).fetchall()
    )
    proposals = dict(
        connection.execute(
            "SELECT suggestion_id, suggestion_summary FROM agent_suggestions "
            "WHERE user_id = ? AND suggestion_summary IS NOT NULL",
            (user_id,),
        ).fetchall()
    )
    todos = todos_to_judge(todo_list, project_names=projects, proposals=proposals)
    evidence = _evidence(connection, insight_id=insight_id, activity=activity)
    answers = len(recorder.answers)
    sink = CountingSink()
    with TraceContextManager(user_id=user_id, local_job_id=f"todo-judge-{insight_id}"):
        completions = await judge_todo_completions(
            agent, todos=todos, evidence=evidence, sink=sink
        )
    texts = {todo.todo_id: todo.text for todo in todos}
    return {
        "insight_id": insight_id,
        "at": at,
        "todos": [todo.text for todo in todos],
        "records": len(evidence.records),
        "raw": recorder.answers[answers:],
        "usage": recorder.usage[answers:],
        "completions": [
            {
                "todo_id": completion.todo_id,
                "todo": texts[completion.todo_id],
                "reason": completion.reason,
                "quotes": list(completion.quotes),
            }
            for completion in completions
        ],
    }


def _chatgpt_connection(auth_path: Path, model: str) -> tuple[str, ChatGptConnection]:
    tokens = json.loads(auth_path.read_text(encoding="utf-8"))["tokens"]
    access_token = str(tokens["access_token"])
    # The JWT's exp claim, read without verifying: the backend verifies it.
    claims = access_token.split(".")[1]
    payload = json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))
    return access_token, ChatGptConnection(
        model=model,
        credential=ChatGptCredential(
            access_token=access_token,
            expires_at=datetime.fromtimestamp(int(payload["exp"]), UTC).isoformat(),
            account_id=str(tokens["account_id"]),
        ),
    )


async def _run(args: argparse.Namespace) -> int:
    if args.provider == "chatgpt":
        secret, connection = _chatgpt_connection(args.codex_auth, args.model)
    else:
        secret = os.environ.get("OPENAI_API_KEY", "").strip().strip("'\"")
        if not secret:
            print("OPENAI_API_KEY is not set")
            return 2
        connection = ApiKeyConnection(
            provider="openai", model=args.model, api_key=secret
        )
    zone_name = local_zone_name()
    if zone_name is None:
        print("The OS time zone has no IANA name")
        return 2
    zone = ZoneInfo(zone_name)
    database = sqlite3.connect(f"file:{args.db.resolve()}?mode=ro", uri=True)
    database.row_factory = sqlite3.Row
    rows = _insights(database, since=args.since, ids=args.insight_id)
    if args.sample and args.sample < len(rows):
        rows = sorted(
            random.Random(args.seed).sample(rows, args.sample),
            key=lambda row: str(row[2]),
        )
    mark_configured()
    set_llm_connection(connection)
    client = LocalLlmProxyClient(proxy_url="https://unused.invalid/v1/llm/proxy")
    recorder = _Recorder(client.aio.models)
    client.aio.models = recorder  # type: ignore[assignment]
    agent = InsightAgent(client=client, llm_config={})
    failures = 0
    with args.out.open("a", encoding="utf-8") as out:
        for row in rows:
            register_logged_out_owner(str(row[1]))
            try:
                record = await _replay_one(
                    database, row, zone=zone, agent=agent, recorder=recorder
                )
            except Exception as error:  # a harness: report each replay's failure
                failures += 1
                record = {
                    "insight_id": row[0],
                    "error": f"{type(error).__name__}: {error}".replace(
                        secret, "<redacted>"
                    ),
                }
            out.write(json.dumps(record, ensure_ascii=False) + "\n")
            out.flush()
            usage = (record.get("usage") or [{}])[0]
            print(
                f"{row[2]} todos={len(record.get('todos', []))} "
                f"done={len(record.get('completions', []))} "
                f"prompt_tokens={usage.get('prompt_tokens')} "
                f"{record.get('error') or ''}"
            )
    print(f"model={args.model} replays={len(rows)} failures={failures}")
    return 1 if failures else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--since", default="2026-11-25")
    parser.add_argument("--insight-id", action="append", default=[])
    parser.add_argument("--sample", type=int, help="replay this many, drawn at random")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument(
        "--provider",
        choices=("openai", "chatgpt"),
        default="openai",
        help="openai: OPENAI_API_KEY; chatgpt: the ChatGPT route, Codex CLI sign-in",
    )
    parser.add_argument(
        "--codex-auth", type=Path, default=Path.home() / ".codex" / "auth.json"
    )
    return asyncio.run(_run(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
