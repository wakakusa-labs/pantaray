from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from pantaray_agents.agents.action_feedback.document_maker import (
    DocumentFeedbackRequest,
    DocumentFeedbackWorkspace,
    DocumentFeedbackWorkspaceError,
    StagedFeedbackDocument,
    make_action_feedback_documents,
)
from pantaray_agents.agents.action_feedback.verification import (
    CriterionFinding,
    ReviewCriterion,
)
from pantaray_agents.agents.core import CountingSink
from pantaray_agents.agents.core.llm_file_inputs import LlmFileInput
from pantaray_agents.agents.core.mixins.llm_tool_use_mixin import ActionTurnReply
from pantaray_agents.conversation.loop import ConversationRequest
from pantaray_agents.local_runtime.tooling.action_feedback_document_tools import (
    build_feedback_document_tools,
)
from pantaray_agents.local_runtime.tooling.sandbox.seatbelt_profiles import (
    render_seatbelt_profile,
)
from pantaray_agents.tools.contract import ReactToolRegistry
from pantaray_llm.contracts.action_turn import LlmActionTurnResponse
from pantaray_llm.contracts.conversation import LlmTurnToolResultItem
from pantaray_llm.contracts.tool_use import LlmToolCall

from .test_suggestion_commands import _EXITED, _capture_request
from .test_suggestion_html_pages import _assert_one_session, _call, _run
from .test_suggestion_make_tools import _python
from .test_suggestion_research_tools import BUSY_TIMEOUT_MS, _bootstrap_db
from .test_workspace_settings_repository import TIMESTAMP


@pytest.fixture
def workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> DocumentFeedbackWorkspace:
    db_dir = tmp_path / "app-data"
    db_dir.mkdir()
    db_path = _bootstrap_db(db_dir)
    artifact_root = db_dir / "artifacts"
    artifact_root.mkdir()
    monkeypatch.setenv("LOCAL_ARTIFACT_ROOT", str(artifact_root))
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """
            INSERT INTO processes(
                process_id, user_id, kind, status, started_at,
                updated_at, heartbeat_at, next_event_seq
            ) VALUES ('feedback-1', 'user-1', 'post_action_pipeline', 'running',
                      ?, ?, ?, 1)
            """,
            (TIMESTAMP, TIMESTAMP, TIMESTAMP),
        )
    input_folder = tmp_path / "input"
    candidate_folder = tmp_path / "candidate"
    spill_root = tmp_path / "spill"
    for path in (input_folder, candidate_folder, spill_root):
        path.mkdir(mode=0o700)
    (input_folder / "brief.md").write_text("Original facts.\n")
    return DocumentFeedbackWorkspace(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        user_id="user-1",
        owner_process_id="feedback-1",
        input_folder=input_folder.resolve(),
        candidate_folder=candidate_folder.resolve(),
        spill_root=spill_root.resolve(),
    )


@pytest.mark.asyncio
async def test_model_revises_a_private_document_and_declares_only_its_candidate(
    workspace: DocumentFeedbackWorkspace,
    tmp_path: Path,
) -> None:
    source = workspace.input_folder / "brief.md"
    outside = (tmp_path / "outside.md").resolve()
    outside.write_text("Unrelated data.\n")
    body = "Revised report.\n"
    request = DocumentFeedbackRequest(
        original_request="Prepare a short report.",
        feedback="Put the finding before the details.",
        criteria=(ReviewCriterion("order", "Lead with the finding.", ()),),
        previous_unmet=(
            CriterionFinding(
                criterion_id="order",
                status="fail",
                reason="Finding was buried.",
                citations=(),
            ),
        ),
        input_paths=("brief.md",),
    )
    calls = (
        LlmToolCall(
            call_id="read-source", name="read", arguments={"path": str(source)}
        ),
        LlmToolCall(
            call_id="read-outside", name="read", arguments={"path": str(outside)}
        ),
        LlmToolCall(
            call_id="patch-source",
            name="apply_patch",
            arguments={"changes": [{"op": "delete", "path": str(source)}]},
        ),
        LlmToolCall(
            call_id="create-report",
            name="apply_patch",
            arguments={
                "changes": [
                    {
                        "op": "add",
                        "path": "report.md",
                        "new_lines": [body.rstrip()],
                        "trailing_newline": True,
                    },
                ]
            },
        ),
        LlmToolCall(
            call_id="stage-traversal",
            name="stage_feedback_documents",
            arguments={"paths": ["../outside.md"]},
        ),
        LlmToolCall(
            call_id="stage-missing",
            name="stage_feedback_documents",
            arguments={"paths": ["missing.md"]},
        ),
        LlmToolCall(
            call_id="stage-candidate",
            name="stage_feedback_documents",
            arguments={"paths": ["report.md"]},
        ),
    )
    pending = iter(calls)
    results: list[LlmTurnToolResultItem] = []

    async def send(
        turn: ConversationRequest, _reference_images: tuple[LlmFileInput, ...]
    ) -> ActionTurnReply:
        assert {
            "stage_feedback_documents",
            "apply_patch",
            "run_python",
            "read",
            "list",
            "glob",
            "grep",
            "render_pdf_page",
            "render_html_page",
            "save_html_as_pdf",
        } == {tool.name for tool in turn.tools}
        assert request.feedback in turn.prompt
        assert request.criteria[0].description in turn.prompt
        assert request.previous_unmet[0].reason in turn.prompt
        assert str(source) in turn.prompt
        results[:] = [
            item
            for item in turn.conversation
            if isinstance(item, LlmTurnToolResultItem)
        ]
        return ActionTurnReply(
            response=LlmActionTurnResponse(
                mode="action_turn", messages=[], calls=[next(pending)]
            ),
            provider_turn=None,
        )

    sink = CountingSink()
    made = await make_action_feedback_documents(
        request, workspace=workspace, send=send, usage=lambda: sink.delta
    )

    assert made == (StagedFeedbackDocument("report.md", len(body.encode())),)
    assert (workspace.candidate_folder / "report.md").read_text() == body
    assert source.read_text() == "Original facts.\n"
    assert outside.read_text() == "Unrelated data.\n"
    output = {item.call_id: item.output for item in results}
    assert "Original facts." in str(output["read-source"])
    assert "Unrelated data." not in str(output["read-outside"])
    assert "error_code" in str(output["read-outside"])
    assert "error_code" in str(output["patch-source"])
    for call_id in ("stage-traversal", "stage-missing"):
        assert "COMPLETION_PRECONDITION_FAILED" in str(output[call_id])


def test_inputs_are_allowlisted_and_candidate_starts_empty(
    workspace: DocumentFeedbackWorkspace,
) -> None:
    extra = workspace.input_folder / "unlisted.md"
    extra.write_text("Outside the approved input inventory.")
    with pytest.raises(DocumentFeedbackWorkspaceError, match="unlisted"):
        build_feedback_document_tools(workspace, input_paths=("brief.md",))
    extra.unlink()
    (workspace.candidate_folder / "stale.md").write_text("A prior attempt's bytes.")
    with pytest.raises(DocumentFeedbackWorkspaceError, match="start empty"):
        build_feedback_document_tools(workspace, input_paths=("brief.md",))


@pytest.mark.parametrize("user_id", ["different-user", "user-1"])
def test_candidate_tools_require_the_running_users_feedback_process(
    workspace: DocumentFeedbackWorkspace, user_id: str
) -> None:
    if user_id == "user-1":
        with sqlite3.connect(workspace.db_path) as connection:
            connection.execute(
                "UPDATE processes SET status = 'completed' WHERE process_id = 'feedback-1'"
            )
    with pytest.raises(DocumentFeedbackWorkspaceError, match="owned by the user"):
        build_feedback_document_tools(
            replace(workspace, user_id=user_id), input_paths=("brief.md",)
        )


def test_declared_candidates_cannot_alias_inputs_or_be_directories(
    workspace: DocumentFeedbackWorkspace,
) -> None:
    source = workspace.input_folder / "brief.md"
    tools = build_feedback_document_tools(workspace, input_paths=("brief.md",))
    (workspace.candidate_folder / "linked.md").symlink_to(source)
    os.link(source, workspace.candidate_folder / "hard-link.md")
    (workspace.candidate_folder / "folder").mkdir()
    for name in ("linked.md", "hard-link.md", "folder"):
        with pytest.raises(DocumentFeedbackWorkspaceError):
            tools.stage([name])


@pytest.mark.asyncio
async def test_feedback_pdf_uses_the_private_background_browser(
    workspace: DocumentFeedbackWorkspace,
) -> None:
    page = workspace.input_folder / "brief.html"
    page.write_text("<h1>Private draft</h1>")
    tools = build_feedback_document_tools(
        workspace, input_paths=("brief.md", "brief.html")
    )
    result, sent = await _run(
        ReactToolRegistry(tools.definitions),
        _call("save_html_as_pdf", {"path": str(page), "pdf_path": "draft.pdf"}),
        sweep_db=workspace.db_path,
    )
    assert result.status == "success"
    assert (workspace.candidate_folder / "draft.pdf").read_bytes().startswith(b"%PDF-")
    _assert_one_session(sent, "navigate", "print")
    for _, message in sent[:2]:
        assert message["action_id"] is None
        assert message["user_browser"] is None
        policy = message["policy"]
        assert isinstance(policy, dict)
        assert (policy["allow_network"], policy["write_hosts"]) == (False, [])


@pytest.mark.skipif(
    sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file(),
    reason="requires Darwin with sandbox-exec",
)
@pytest.mark.asyncio
async def test_model_python_reads_fixed_inputs_but_cannot_write_there_or_use_network(
    workspace: DocumentFeedbackWorkspace,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = workspace.input_folder / "brief.md"
    outside = (tmp_path / "outside.md").resolve()
    outside.write_text("Unrelated.")
    transient = (tmp_path / "sandbox-temp").resolve()
    transient.mkdir()
    captured = _capture_request(monkeypatch, transient, _EXITED)
    tools = build_feedback_document_tools(workspace, input_paths=("brief.md",))
    program = f"""
import os
import socket
from pathlib import Path

source = Path({str(source)!r})
outside = Path({str(outside)!r})
Path("candidate.md").write_text(source.read_text())
for name, attempt in (
    ("input write", lambda: source.write_text("changed")),
    ("link input", lambda: os.link(source, "linked.md")),
    ("outside read", outside.read_text),
    ("network", lambda: socket.socket().bind(("127.0.0.1", 0))),
):
    try:
        attempt()
    except OSError:
        print(name, "denied")
    else:
        print(name, "allowed")
"""
    await ReactToolRegistry(tools.definitions).execute(_python(program), 1)
    (built,) = captured
    assert built.real_write_roots == [str(workspace.candidate_folder), str(transient)]
    assert built.network_policy == "deny"
    assert not built.use_login_environment
    completed = subprocess.run(
        ["/usr/bin/sandbox-exec", "-p", render_seatbelt_profile(built), *built.argv],
        cwd=built.cwd,
        env=built.env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.splitlines() == [
        "input write denied",
        "link input denied",
        "outside read denied",
        "network denied",
    ]
    assert source.read_text() == "Original facts.\n"
    assert (
        workspace.candidate_folder / "candidate.md"
    ).read_text() == source.read_text()
