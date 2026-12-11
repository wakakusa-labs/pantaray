from __future__ import annotations

import asyncio
import hashlib
import json
from contextlib import nullcontext, suppress
from io import BytesIO
from pathlib import Path
from typing import Literal

import pytest
from PIL import Image
from pypdf import PdfWriter

from pantaray_agents.agents.action_feedback.document_maker import (
    DocumentFeedbackWorkspace,
)
from pantaray_agents.agents.action_feedback.repair import ExhaustedRepair
from pantaray_agents.agents.core import CountingSink
from pantaray_agents.agents.core.llm_file_inputs import (
    LlmFileInput,
    build_blob_file_block,
)
from pantaray_agents.agents.core.mixins.llm_tool_use_mixin import (
    ActionTurnReply,
    LlmToolCallTurn,
)
from pantaray_agents.conversation.loop import ConversationRequest
from pantaray_agents.local_runtime.llm_proxy.content_files import prepare_content_file
from pantaray_agents.local_runtime.runtime.action_feedback_artifacts import (
    capture_action_feedback_artifacts,
)
from pantaray_agents.local_runtime.runtime.action_feedback_evidence import (
    ActionFeedbackEvidence,
)
from pantaray_agents.local_runtime.runtime.action_feedback_queue import (
    ActionFeedbackJobPayload,
)
from pantaray_agents.local_runtime.runtime.browser_artifact import (
    BROWSER_TEMP_DIRECTORY,
)
from pantaray_agents.local_runtime.runtime.browser_contract import (
    BrowserOperationSucceeded,
)
from pantaray_agents.local_runtime.runtime.runtime_env import (
    read_local_runtime_artifact_root,
)
from pantaray_agents.local_runtime.tooling.action_session_temp_paths import (
    resolve_action_storage_paths,
)
from pantaray_agents.schema.agent.action_message import ActionUserMessageInput
from pantaray_agents.schema.agent.base import JSONValue
from pantaray_agents.schema.read_access import READ_ACCESS_SCOPE_WORKSPACE
from pantaray_agents.tasks.internal_jobs.action_feedback import ActionFeedbackBrief
from pantaray_agents.tasks.internal_jobs.action_feedback_document_baseline import (
    ActionFeedbackDocumentEvidenceError,
    load_action_feedback_document_baseline,
)
from pantaray_agents.tasks.internal_jobs.action_feedback_document_revision import (
    ActionFeedbackDocumentRevision,
    revise_action_feedback_documents,
)
from pantaray_agents.tools.files.private_storage import PrivateAppStorage
from pantaray_agents.tools.files.read_scope import ReadScope
from pantaray_llm.contracts.action_turn import LlmActionTurnResponse
from pantaray_llm.contracts.tool_use import LlmToolCall, LlmToolDefinition

from .test_action_feedback_artifacts import _link, _root
from .test_action_feedback_document_maker import workspace as workspace
from .test_read_document_broker import write_pdf_page
from .test_suggestion_html_pages import Electron, _ok, desktop_session
from .worker_daemon_test_support import set_minimum_local_runtime_env

_FEEDBACK = "Use a green cover."
_BRIEF = ActionFeedbackBrief(_FEEDBACK, "Cover was red", ("Use a green cover.",))
type _Mode = Literal[
    "repaired",
    "missing",
    "recovered-missing",
    "bad-companion",
    "missing-baseline",
    "truncated-screen",
    "screen-only-fail",
]


_SCREEN_CROP = "<style>@media screen {h1{max-height:.5rem;overflow:hidden}}</style>"


def _html(green: bool) -> str:
    return "<h1>Green cover</h1>" if green else "<h1>Red cover</h1>"


def _pdf(green: bool) -> bytes:
    writer = PdfWriter()
    page = write_pdf_page(writer, ["Green cover" if green else "Red cover"])
    stream = page.get_contents()
    assert stream is not None
    color = b"0 1 0" if green else b"1 0 0"
    stream.set_data(color + b" rg 20 20 100 100 re f\n0 0 0 rg\n" + stream.get_data())
    page.replace_contents(stream)
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


class _PrintingDesktop(Electron):
    """Synchronize a native print reply with the bytes the job asked to print."""

    _document: str
    truncate_screen = False

    def _success(
        self, request: dict[str, object], blocked: list[dict[str, str]], mismatch: bool
    ) -> BrowserOperationSucceeded:
        operation = request["operation"]
        assert isinstance(operation, dict)
        if operation["action"] == "navigate":
            target = operation["target"]
            assert isinstance(target, dict)
            object.__setattr__(self, "_document", Path(target["path"]).read_text())
            policy = request["policy"]
            assert isinstance(policy, dict) and policy["allow_network"] is False
            assert request["action_id"] is None
            return _ok(blocked=blocked, artifact=None)
        green = _html(True) in self._document
        if operation["action"] == "screenshot":
            assert operation["full_page"] is True
            width, height = 240, 1900
            with Image.new(
                "RGB", (width, height), (0, 255, 0) if green else (255, 0, 0)
            ) as image:
                if _SCREEN_CROP in self._document:
                    image.paste((255, 0, 0), (0, 1650, width, height))
                png = BytesIO()
                image.save(png, format="PNG")
            data, kind = png.getvalue(), "png"
            dimensions = {"width_px": width, "height_px": height}
        else:
            assert operation["action"] == "print"
            data, kind = _pdf(green), "pdf"
            dimensions = {}
        artifact_path = (
            self.artifact_root
            / BROWSER_TEMP_DIRECTORY
            / f"{request['operation_request_id']}.{kind}"
        )
        artifact_path.parent.mkdir(parents=True, exist_ok=True)
        artifact_path.write_bytes(data)
        response = _ok(
            blocked=blocked,
            artifact={
                "kind": kind,
                "byte_size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                **dimensions,
            },
        )
        if kind == "png" and self.truncate_screen:
            return response.model_copy(update={"truncated": "page_too_tall"})
        return response


def _evidence(
    workspace: DocumentFeedbackWorkspace, *, capture: bool
) -> ActionFeedbackEvidence:
    storage = resolve_action_storage_paths(
        db_path=workspace.db_path, user_id=workspace.user_id, action_id="revision-demo"
    )
    storage.workspace.mkdir(parents=True)
    pdf, html = storage.workspace / "report.pdf", storage.workspace / "source.html"
    pdf.write_bytes(_pdf(False))
    html.write_text(_html(False))
    answer = f"[PDF]({_link(pdf)})\n[HTML]({_link(html)})"
    if capture:
        scope = ReadScope(
            manifest_roots=(_root(storage.workspace, "scratch"),),
            cwd_path=storage.workspace,
            read_access_scope=READ_ACCESS_SCOPE_WORKSPACE,
            scratch_root_path=storage.workspace,
            private_storage=PrivateAppStorage(
                storage_roots=(storage.storage_base,),
                readable_roots=(storage.workspace,),
            ),
        )
        assert capture_action_feedback_artifacts(
            storage=storage,
            terminal_event_id="original-result",
            final_output=answer,
            scope=scope,
        )
        pdf.write_bytes(_pdf(True))
        html.write_text(_html(True))
    return ActionFeedbackEvidence(
        action_id="revision-demo",
        feedback_step_id="correct-cover",
        feedback_message=ActionUserMessageInput(
            message_id="correction", content=_FEEDBACK
        ),
        prior_process_id="baseline-process",
        source_event_id="original-result",
        source_kind="terminal",
        prior_request=ActionUserMessageInput(
            message_id="original-request", content="Produce the report in PDF and HTML."
        ),
        source_text=answer,
    )


def _call(name: str, arguments: dict[str, JSONValue], *, number: int) -> LlmToolCall:
    return LlmToolCall(name=name, call_id=f"{number}:{name}", arguments=arguments)


@pytest.mark.parametrize(
    "mode",
    [
        "repaired",
        "missing",
        "recovered-missing",
        "bad-companion",
        "missing-baseline",
        "truncated-screen",
        "screen-only-fail",
    ],
)
async def test_document_revision_checks_each_exact_pdf_and_html(
    mode: _Mode,
    workspace: DocumentFeedbackWorkspace,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_minimum_local_runtime_env(
        monkeypatch=monkeypatch, db_path=workspace.db_path, tmp_path=tmp_path
    )
    artifact_root = read_local_runtime_artifact_root()
    artifact_root.mkdir(exist_ok=True)
    evidence = _evidence(workspace, capture=mode != "missing-baseline")
    payload: ActionFeedbackJobPayload = {
        "job_id": "document-job",
        "process_id": workspace.owner_process_id,
        "user_id": workspace.user_id,
        "action_id": evidence.action_id,
        "feedback_step_id": evidence.feedback_step_id,
    }
    attempts = 0
    step = 0

    async def send(request: ConversationRequest) -> ActionTurnReply:
        nonlocal attempts, step
        context = json.loads(request.prompt.split("\n", 1)[1])
        if not request.conversation:
            attempts += 1
            step = 0
            if attempts == 2:
                reason = (
                    "deliverable is missing"
                    if mode in ("missing", "recovered-missing")
                    else "HTML cover remains red"
                )
                if mode == "truncated-screen":
                    reason = "full HTML browser screen is unavailable"
                assert any(
                    reason in f["reason"] for f in context["previous_unmet_findings"]
                )
        step += 1
        if step == 2:
            call = _call(
                "save_html_as_pdf",
                {
                    "path": str(
                        Path(context["candidate_folder"]) / "print-source.html"
                    ),
                    "pdf_path": "report.pdf",
                },
                number=attempts * 10 + step,
            )
        elif step in (1, 3):
            green = (
                step == 1
                or mode in ("truncated-screen", "screen-only-fail")
                or (mode in ("repaired", "recovered-missing") and attempts > 1)
            )
            html = _html(green)
            if mode == "screen-only-fail" and step == 3:
                html += _SCREEN_CROP
            call = _call(
                "apply_patch",
                {
                    "changes": [
                        {
                            "op": "add",
                            "path": "print-source.html" if step == 1 else "source.html",
                            "new_lines": [html],
                            "trailing_newline": False,
                        }
                    ]
                },
                number=attempts * 10 + step,
            )
        else:
            paths: list[JSONValue] = ["report.pdf"]
            if mode != "missing" and (mode != "recovered-missing" or attempts > 1):
                paths.append("source.html")
            call = _call(
                "stage_feedback_documents",
                {"paths": paths},
                number=attempts * 10 + step,
            )
        return ActionTurnReply(
            response=LlmActionTurnResponse(
                mode="action_turn", messages=[], calls=[call]
            ),
            provider_turn=None,
        )

    verdicts: list[tuple[str, str]] = []

    async def judge(
        *,
        prompt: str,
        system_instruction: str,
        tools: tuple[LlmToolDefinition, ...],
        file_inputs: list[LlmFileInput],
        stage: str,
    ) -> LlmToolCallTurn:
        query = json.loads(
            prompt.split("Acceptance criteria and evidence units\n", 1)[1]
        )
        units = {unit["evidence_id"]: unit for unit in query["evidence"]}
        visuals = {
            image["ref"]: prepare_content_file(
                file_data=build_blob_file_block(image)["file_data"],
                user_id=workspace.user_id,
            ).payload
            for image in file_inputs
        }
        assert all(
            any(
                "Red cover" in entry["text"]
                for entry in units[f"baseline:{slot}:text"]["text_lines"]
            )
            for slot in (1, 2)
        )
        assert "HTML browser screen tile 2" in units["candidate:2:screen:2"]["locator"]
        assert "HTML print page 1" in units["candidate:2:print:page:1"]["locator"]
        findings: list[JSONValue] = []
        for criterion in query["criteria"]:
            status = "pass"
            citations: list[JSONValue] = []
            reason = "The checked page uses a green cover."
            for need in criterion["requires"]:
                for id_ in need["required_ids"]:
                    unit = units[id_]
                    modality = need["modality"]
                    if modality == "visual":
                        shot = Image.open(BytesIO(visuals[unit["image_ref"]])).convert(
                            "RGB"
                        )
                        red, green, _ = shot.getpixel(
                            (shot.width // 12, shot.height * 11 // 12)
                        )
                        if red > green:
                            status, reason = "fail", "HTML cover remains red"
                        line = None
                    else:
                        line = next(
                            entry["line"]
                            for entry in reversed(unit["text_lines"])
                            if entry["text"].strip()
                        )
                    citations.append(
                        {"evidence_id": id_, "modality": modality, "line": line}
                    )
            criterion_id = criterion["criterion_id"]
            verdicts.append((criterion_id, status))
            findings.append(
                {
                    "criterion_id": criterion_id,
                    "status": status,
                    "reason": reason,
                    "citations": citations,
                }
            )
        return LlmToolCallTurn(
            calls=(_call(tools[0].name, {"findings": findings}, number=attempts),)
        )

    with desktop_session() as desktop:
        printer = _PrintingDesktop(desktop, artifact_root)
        object.__setattr__(printer, "truncate_screen", mode == "truncated-screen")
        server = asyncio.create_task(printer.serve())
        sink = CountingSink()
        expected = (
            pytest.raises(
                ActionFeedbackDocumentEvidenceError, match="snapshot is unavailable"
            )
            if mode == "missing-baseline"
            else nullcontext()
        )
        try:
            with expected:
                baseline = load_action_feedback_document_baseline(
                    evidence=evidence,
                    user_id=workspace.user_id,
                    db_path=workspace.db_path,
                    busy_timeout_ms=workspace.busy_timeout_ms,
                )
                result = await revise_action_feedback_documents(
                    evidence=evidence,
                    brief=_BRIEF,
                    baseline=baseline,
                    payload=payload,
                    db_path=workspace.db_path,
                    busy_timeout_ms=workspace.busy_timeout_ms,
                    send=send,
                    usage=lambda: sink.delta,
                    send_tool_call=judge,
                )
        finally:
            server.cancel()
            with suppress(asyncio.CancelledError):
                await server
    if mode == "missing-baseline":
        assert attempts == 0 and not verdicts
        return
    if mode == "missing":
        assert isinstance(result, ExhaustedRepair) and attempts == result.attempts == 3
        assert (
            not verdicts
            and "deliverable is missing" in result.failed_findings[0].reason
        )
        return
    if mode == "truncated-screen":
        assert isinstance(result, ExhaustedRepair) and result.attempts == 3
        assert (
            not verdicts
            and "full HTML browser screen is unavailable"
            in result.failed_findings[0].reason
        )
        return
    assert ("layout:candidate:1:page:1", "pass") in verdicts
    if mode != "recovered-missing":
        assert ("layout:candidate:2:screen:2", "fail") in verdicts
    if mode == "screen-only-fail":
        assert isinstance(result, ExhaustedRepair) and result.attempts == 3
        for criterion in ("screen:1", "print:page:1"):
            assert (f"layout:candidate:2:{criterion}", "pass") in verdicts
        return
    if mode == "bad-companion":
        assert isinstance(result, ExhaustedRepair) and result.attempts == 3
        return
    assert (
        isinstance(result, ActionFeedbackDocumentRevision)
        and result.repair.attempts == 2
    )
    for requirement in ("screen:1", "screen:2", "print:page:1"):
        assert (f"layout:candidate:2:{requirement}", "pass") in verdicts
    assert tuple(item.criterion_id for item in result.criteria) == tuple(
        item.criterion_id for item in result.repair.review.findings
    )
    exact = {"report.pdf": _pdf(True), "source.html": _html(True).encode()}
    for file, artifact in zip(
        result.files, result.repair.candidate.artifacts, strict=True
    ):
        assert file.content == exact[file.key]
        assert artifact.sha256 == hashlib.sha256(file.content).hexdigest()
