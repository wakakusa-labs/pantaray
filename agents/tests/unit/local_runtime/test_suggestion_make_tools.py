"""The make stage writes into the Suggestion's artifact folder and nowhere else."""

from __future__ import annotations

import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from pantaray_agents.local_runtime.tooling.action_session_temp_paths import (
    resolve_suggestion_artifacts_root,
)
from pantaray_agents.local_runtime.tooling.repository.command_network_settings import (
    update_command_network_enabled,
)
from pantaray_agents.local_runtime.tooling.sandbox.seatbelt_profiles import (
    render_seatbelt_profile,
)
from pantaray_agents.local_runtime.tooling.suggestion_research import (
    LocalSuggestionResearchTools,
)
from pantaray_agents.local_runtime.tooling.suggestion_research.artifact_patch import (
    SuggestionArtifactPatch,
)
from pantaray_agents.local_runtime.tooling.suggestion_research.runtime import (
    suggestion_tool_results_root,
)
from pantaray_agents.tools.contract import (
    ReactToolCall,
    ReactToolRegistry,
    ToolCallEnvelope,
)

from .test_suggestion_commands import _EXITED, _capture_request, _command
from .test_suggestion_commands import suggestion_db as suggestion_db  # the fixture
from .test_suggestion_research_tools import BUSY_TIMEOUT_MS, _snapshot
from .test_workspace_settings_repository import TIMESTAMP


def _patch(change: dict[str, object]) -> ReactToolCall:
    args = {"changes": [change]}
    return ReactToolCall(
        tool_name="apply_patch",
        tool_args=args,  # type: ignore[arg-type]
        tool_call_envelope=ToolCallEnvelope("apply_patch", None, args),  # type: ignore[arg-type]
    )


def _add(path: str) -> ReactToolCall:
    return _patch(
        {"op": "add", "path": path, "new_lines": ["hi"], "trailing_newline": True}
    )


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    (tmp_path / "made").mkdir()
    return (tmp_path / "made").resolve()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["notes/plan.md", "{folder}/notes/plan.md"])
async def test_a_file_is_written_by_a_path_inside_the_folder(
    folder: Path, path: str
) -> None:
    patch = SuggestionArtifactPatch(folder)

    result = await patch.run(_add(path.format(folder=folder)), 1)

    assert result.output["path"] == "notes/plan.md"
    assert (folder / "notes" / "plan.md").read_text() == "hi\n"


@pytest.mark.asyncio
async def test_writes_that_would_leave_the_folder_are_refused(
    folder: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "real.md").write_text("theirs\n")
    (folder / "link").symlink_to(outside, target_is_directory=True)
    (folder / "file-link.md").symlink_to(outside / "real.md")
    patch = SuggestionArtifactPatch(folder)
    edit = {"old_lines": ["theirs"], "new_lines": ["ours"]}

    results = [
        await patch.run(call, 1)
        for call in (
            _add(str(outside / "new.md")),
            _add("../outside/new.md"),
            _add(f"{folder}/../outside/new.md"),
            _add("link/new.md"),
            _patch({"op": "update", "path": "file-link.md", "edits": [edit]}),
        )
    ]

    assert [result.status for result in results] == ["error"] * len(results)
    assert [path.name for path in outside.iterdir()] == ["real.md"]
    assert (outside / "real.md").read_text() == "theirs\n"


@pytest.mark.asyncio
async def test_make_stage_commands_write_only_into_the_folder_offline(
    suggestion_db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The user lets research commands reach the network; making never does.
    update_command_network_enabled(
        db_path=suggestion_db,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        user_id="user-1",
        command_network_enabled=True,
        now=TIMESTAMP,
    )
    temp_dir = (tmp_path / "temp").resolve()
    requests = _capture_request(monkeypatch, temp_dir, _EXITED)
    tools = LocalSuggestionResearchTools(
        db_path=suggestion_db,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        snapshot=_snapshot(db_path=suggestion_db),
        activity_start=None,
    )

    research = await tools.build_tool_definitions(user_id="user-1", run_id="sug-1")
    make = await tools.build_make_tools(
        user_id="user-1", run_id="sug-1", suggestion_id="sug-1"
    )
    await ReactToolRegistry(make.definitions).execute(_command("pandoc -o a.docx"), 1)

    assert "apply_patch" not in {tool.name for tool in research}
    assert "apply_patch" in {tool.name for tool in make.definitions}
    (request,) = requests
    folder = str(make.folder)
    assert request.cwd == folder
    assert request.real_write_roots == [folder, str(temp_dir)]
    assert (request.network_policy, request.run_outside_sandbox) == ("deny", False)
    # The folder sits in private storage: only it and the temp dir are excepted.
    profile = render_seatbelt_profile(request)
    write_deny = profile.split("(deny file-write* (require-all", 1)[1]
    excepted = write_deny.split("(require-not (require-any\n", 1)[1].split("))))")[0]
    assert sorted(line.strip() for line in excepted.strip().splitlines()) == sorted(
        [f'(subpath "{temp_dir}")', f'(subpath "{folder}")']
    )


def _tools(db_path: Path, *, scope: str = "workspace") -> LocalSuggestionResearchTools:
    snapshot = replace(_snapshot(db_path=db_path), read_access_scope=scope)
    return LocalSuggestionResearchTools(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        snapshot=snapshot,
        activity_start=None,
    )


def _read(path: Path) -> ReactToolCall:
    args = {"path": str(path)}
    return ReactToolCall(
        tool_name="read",
        tool_args=args,  # type: ignore[arg-type]
        tool_call_envelope=ToolCallEnvelope("read", None, args),  # type: ignore[arg-type]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["workspace", "full_access"])
async def test_the_make_stage_reads_its_own_folder_and_no_other(
    suggestion_db: Path, scope: str
) -> None:
    other = resolve_suggestion_artifacts_root(
        db_path=suggestion_db, user_id="user-1", suggestion_id="sug-other"
    )
    other.mkdir(parents=True)
    (other / "theirs.md").write_text("another Suggestion's file\n")
    make = await _tools(suggestion_db, scope=scope).build_make_tools(
        user_id="user-1", run_id="sug-1", suggestion_id="sug-1"
    )
    (make.folder / "draft.md").write_text("my draft\n")
    registry = ReactToolRegistry(make.definitions)

    own = await registry.execute(_read(make.folder / "draft.md"), 1)
    theirs = await registry.execute(_read(other.resolve() / "theirs.md"), 2)

    assert own.status == "success", own.output
    assert "my draft" in own.output["content"]
    assert theirs.status == "error"


@pytest.mark.asyncio
async def test_another_goal_reads_the_runs_research_and_writes_its_own_folder(
    suggestion_db: Path,
) -> None:
    # A run's other goals continue its research conversation: what it spilled
    # stays readable, while their files go to their own Suggestion's folder.
    spilled = suggestion_tool_results_root(db_path=suggestion_db, run_id="sug-1")
    spilled.mkdir(parents=True)
    (spilled / "listing.txt").write_text("a long tool result\n")
    make = await _tools(suggestion_db).build_make_tools(
        user_id="user-1", run_id="sug-1", suggestion_id="goal-2"
    )
    registry = ReactToolRegistry(make.definitions)

    read = await registry.execute(_read(spilled.resolve() / "listing.txt"), 1)
    written = await registry.execute(_add("draft.md"), 2)

    assert read.status == "success", read.output
    assert "a long tool result" in read.output["content"]
    assert written.status == "success", written.output
    assert (
        make.folder
        == resolve_suggestion_artifacts_root(
            db_path=suggestion_db, user_id="user-1", suggestion_id="goal-2"
        ).resolve()
    )
    assert (make.folder / "draft.md").read_text() == "hi\n"


@pytest.mark.skipif(
    sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file(),
    reason="requires Darwin with /usr/bin/sandbox-exec",
)
@pytest.mark.asyncio
async def test_a_command_cannot_swap_the_folder_for_a_way_outside(
    suggestion_db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = (tmp_path / "outside").resolve()
    outside.mkdir()
    temp_dir = (tmp_path / "temp").resolve()
    temp_dir.mkdir()
    requests = _capture_request(monkeypatch, temp_dir, _EXITED)
    make = await _tools(suggestion_db).build_make_tools(
        user_id="user-1", run_id="sug-1", suggestion_id="sug-1"
    )
    registry = ReactToolRegistry(make.definitions)
    folder = make.folder
    swap = f"rm -rf '{folder}' || mv '{folder}' '{temp_dir}/away'; ln -s '{outside}' '{folder}'"
    await registry.execute(_command(swap), 1)

    # Run under the profile that command really gets: its children are
    # writable, the folder itself can be neither removed nor renamed.
    profile = render_seatbelt_profile(requests[0])
    subprocess.run(
        [
            "/usr/bin/sandbox-exec",
            "-p",
            profile,
            "/bin/bash",
            "-c",
            f"{swap}; echo x > '{folder}/made.md'",
        ],
        capture_output=True,
        check=False,
    )
    assert folder.is_dir() and not folder.is_symlink()
    assert (folder / "made.md").is_file()
    # Swapped by any other means, the folder no longer runs a command at all.
    shutil.rmtree(folder)
    folder.symlink_to(outside, target_is_directory=True)
    refused = await registry.execute(_command("echo x > escaped.md"), 2)

    assert refused.output["error_code"] == "ARTIFACT_FOLDER_REPLACED"
    assert len(requests) == 1
    assert list(outside.iterdir()) == []


def _python(code: str) -> ReactToolCall:
    args = {"code": code, "cwd": None}
    return ReactToolCall(
        tool_name="run_python",
        tool_args=args,  # type: ignore[arg-type]
        tool_call_envelope=ToolCallEnvelope("run_python", None, args),  # type: ignore[arg-type]
    )


@pytest.mark.asyncio
async def test_run_python_is_offered_to_the_make_stage_only(
    suggestion_db: Path,
) -> None:
    tools = LocalSuggestionResearchTools(
        db_path=suggestion_db,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        snapshot=_snapshot(db_path=suggestion_db),
        activity_start=None,
    )

    research = await tools.build_tool_definitions(user_id="user-1", run_id="sug-1")
    make = await tools.build_make_tools(
        user_id="user-1", run_id="sug-1", suggestion_id="sug-1"
    )

    made = {tool.name for tool in make.definitions}
    assert {"bash", "run_python"} <= made
    assert "run_python" not in {tool.name for tool in research}
    # Neither asks anything, so both are make-stage tools.
    assert {"render_html_page", "save_html_as_pdf"} <= made


@pytest.mark.skipif(
    sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file(),
    reason="requires Darwin with /usr/bin/sandbox-exec",
)
@pytest.mark.asyncio
async def test_run_python_writes_only_into_the_folder_offline(
    suggestion_db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The user lets research commands reach the network; run_python never does.
    update_command_network_enabled(
        db_path=suggestion_db,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        user_id="user-1",
        command_network_enabled=True,
        now=TIMESTAMP,
    )
    outside = (tmp_path / "outside").resolve()
    outside.mkdir()
    temp_dir = (tmp_path / "temp").resolve()
    temp_dir.mkdir()
    requests = _capture_request(monkeypatch, temp_dir, _EXITED)
    make = await _tools(suggestion_db).build_make_tools(
        user_id="user-1", run_id="sug-1", suggestion_id="sug-1"
    )
    code = f"""
import pathlib, socket
pathlib.Path("made.txt").write_text("ok")
for name, attempt in (
    ("outside", lambda: pathlib.Path({str(outside)!r}, "escaped.txt").write_text("x")),
    ("network", lambda: socket.create_connection(("1.1.1.1", 443), timeout=3)),
):
    try:
        attempt()
        print(name, "allowed")
    except OSError:
        print(name, "denied")
"""
    await ReactToolRegistry(make.definitions).execute(_python(code), 1)

    (request,) = requests
    assert request.network_policy == "deny"
    assert request.real_write_roots == [str(make.folder), str(temp_dir)]
    assert request.cwd == str(make.folder)
    # Run under the profile and argv the call really gets.
    ran = subprocess.run(
        [
            "/usr/bin/sandbox-exec",
            "-p",
            render_seatbelt_profile(request),
            *request.argv,
        ],
        cwd=request.cwd,
        env=request.env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ran.stdout.split("\n")[:2] == ["outside denied", "network denied"], (
        ran.stderr
    )
    assert (make.folder / "made.txt").read_text() == "ok"
    assert list(outside.iterdir()) == []
