"""Tool capabilities for one private Action feedback document attempt."""

from __future__ import annotations

import asyncio
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path

from pantaray_agents.agents.suggestion_agent.react import SUGGESTION_PYTHON_TOOL_ID
from pantaray_agents.local_runtime.descriptor_access import (
    DescriptorPathError,
    open_directory_descriptor,
    open_regular_file_at_descriptor,
)
from pantaray_agents.schema.read_access import READ_ACCESS_SCOPE_WORKSPACE
from pantaray_agents.tools.contract import (
    ReactToolCall,
    ReactToolDefinition,
    ReactToolResult,
    tool_error_response,
)
from pantaray_agents.tools.files.read_only_tools import read_only_file_tools

from .outside_workspace_grant import app_owned_roots, path_is_within
from .suggestion_research.artifact_patch import (
    PathOutsideFolder,
    SuggestionArtifactPatch,
    folder_relative,
)
from .suggestion_research.commands import PinnedFolder, SuggestionCommandSession
from .suggestion_research.html_pages import BackgroundBrowserOwner, BackgroundHtmlPages


class DocumentFeedbackWorkspaceError(ValueError):
    """The attempt's private workspace or a declared candidate is invalid."""


@dataclass(frozen=True, slots=True)
class DocumentFeedbackWorkspace:
    """Existing private attempt directories, distinct and outside app storage.

    The job owns the directories and keeps the input copies fixed. The candidate
    and tool result directories start empty and belong only to this attempt.
    """

    db_path: Path
    busy_timeout_ms: int
    user_id: str
    owner_process_id: str
    input_folder: Path
    candidate_folder: Path
    spill_root: Path


@dataclass(frozen=True, slots=True)
class StagedFeedbackDocument:
    relative_path: str
    byte_size: int


@dataclass(frozen=True, slots=True)
class FeedbackDocumentTools:
    input_folder: Path
    candidate_folder: PinnedFolder
    definitions: tuple[ReactToolDefinition, ...]
    html_pages: BackgroundHtmlPages

    def stage(self, paths: list[str]) -> tuple[StagedFeedbackDocument, ...]:
        """Bind the submitted names to regular files in the current attempt."""

        root = self.candidate_folder
        documents: list[StagedFeedbackDocument] = []
        inodes: set[tuple[int, int]] = set()
        try:
            root_fd = open_directory_descriptor(root_path=root.path)
            try:
                identity = os.fstat(root_fd)
                if (identity.st_dev, identity.st_ino) != (root.device, root.inode):
                    raise DocumentFeedbackWorkspaceError(
                        "The candidate folder was replaced."
                    )
                for path in paths:
                    info = _private_file_stat(root_fd, path)
                    inode = (info.st_dev, info.st_ino)
                    if info.st_size == 0 or inode in inodes:
                        raise DocumentFeedbackWorkspaceError(
                            "Candidate files must be nonempty and distinct."
                        )
                    documents.append(StagedFeedbackDocument(path, info.st_size))
                    inodes.add(inode)
            finally:
                os.close(root_fd)
        except (DescriptorPathError, OSError) as exc:
            raise DocumentFeedbackWorkspaceError(
                "Declare existing regular files written inside the candidate folder."
            ) from exc
        return tuple(documents)


def build_feedback_document_tools(
    workspace: DocumentFeedbackWorkspace, *, input_paths: tuple[str, ...]
) -> FeedbackDocumentTools:
    owner = _live_feedback_owner(workspace)
    protected = app_owned_roots(workspace.db_path)
    inputs, candidate, spill = (
        _private_folder(path)
        for path in (
            workspace.input_folder,
            workspace.candidate_folder,
            workspace.spill_root,
        )
    )
    writable = (candidate.path, spill.path)
    roots = (inputs.path, *writable)
    if any(
        path_is_within(path=path, root=other) or path_is_within(path=other, root=path)
        for index, path in enumerate(roots)
        for other in (*roots[index + 1 :], *protected)
    ):
        raise DocumentFeedbackWorkspaceError(
            "Attempt folders must be disjoint from each other and app storage."
        )
    if any(next(path.iterdir(), None) is not None for path in writable):
        raise DocumentFeedbackWorkspaceError(
            "The candidate and tool result folders must start empty."
        )
    _validate_input_inventory(inputs.path, input_paths)

    files = read_only_file_tools(
        db_path=workspace.db_path,
        folders=(inputs.path,),
        read_access_scope=READ_ACCESS_SCOPE_WORKSPACE,
        app_storage_roots=protected,
        spill_root=spill.path,
        own_folder=candidate.path,
    )
    commands = SuggestionCommandSession(
        db_path=workspace.db_path,
        workspace_roots=(inputs.path,),
        read_access_scope=READ_ACCESS_SCOPE_WORKSPACE,
        spill_root=spill.path,
        artifact_folder=candidate,
    )
    patch = SuggestionArtifactPatch(candidate.path).definition()

    async def apply_patch(call: ReactToolCall, step: int) -> ReactToolResult:
        if not candidate.unchanged():
            return tool_error_response(
                tool_name=call.tool_name,
                error_code="ARTIFACT_FOLDER_REPLACED",
                message="The candidate folder was replaced, so nothing can be patched.",
            )
        return await patch.execute(call, step)

    html_pages = BackgroundHtmlPages(
        files=files,
        folder=candidate,
        resolve_owner=lambda: owner,
        browser_turn=asyncio.Lock(),
    )
    return FeedbackDocumentTools(
        input_folder=inputs.path,
        candidate_folder=candidate,
        definitions=(
            *files.definitions(),
            *html_pages.definitions(),
            *(
                tool
                for tool in commands.definitions()
                if tool.name == SUGGESTION_PYTHON_TOOL_ID
            ),
            replace(patch, execute=apply_patch),
        ),
        html_pages=html_pages,
    )


def _live_feedback_owner(
    workspace: DocumentFeedbackWorkspace,
) -> BackgroundBrowserOwner:
    with closing(
        sqlite3.connect(
            f"{workspace.db_path.resolve().as_uri()}?mode=ro",
            uri=True,
            timeout=workspace.busy_timeout_ms / 1_000,
        )
    ) as connection:
        row = connection.execute(
            """
            SELECT 1 FROM processes
             WHERE process_id = ? AND user_id = ? AND kind = 'post_action_pipeline'
               AND status = 'running'
            """,
            (workspace.owner_process_id, workspace.user_id),
        ).fetchone()
    if row is None:
        raise DocumentFeedbackWorkspaceError(
            "A running post-Action process owned by the user is required."
        )
    return BackgroundBrowserOwner(
        workspace.db_path,
        workspace.busy_timeout_ms,
        workspace.user_id,
        workspace.owner_process_id,
    )


def _private_folder(path: Path) -> PinnedFolder:
    if not path.is_absolute():
        raise DocumentFeedbackWorkspaceError("Attempt folders must be absolute.")
    try:
        path = path.parent.resolve(strict=True) / path.name
        folder = PinnedFolder.pin(path)
        info = path.lstat()
    except OSError as exc:
        raise DocumentFeedbackWorkspaceError(
            "Attempt folders must be existing real directories."
        ) from exc
    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise DocumentFeedbackWorkspaceError(
            "Attempt folders must be private to the running user."
        )
    return folder


def _validate_input_inventory(root: Path, paths: tuple[str, ...]) -> None:
    names: set[str] = set()
    for path in paths:
        try:
            relative = folder_relative(root, path)
        except PathOutsideFolder as exc:
            raise DocumentFeedbackWorkspaceError("Invalid fixed input path.") from exc
        if relative != path or path in names:
            raise DocumentFeedbackWorkspaceError(
                "Fixed input paths must be distinct relative paths."
            )
        names.add(relative)
    directories = {
        str(parent)
        for name in names
        for parent in Path(name).parents
        if parent != Path(".")
    }

    def raise_walk_error(error: OSError) -> None:
        raise error

    try:
        root_fd = open_directory_descriptor(root_path=root)
        try:
            for name in names:
                _private_file_stat(root_fd, name)
            for parent, children, files in root.walk(on_error=raise_walk_error):
                root_relative = parent.relative_to(root)
                if any(
                    str(root_relative / name) not in directories for name in children
                ) or any(str(root_relative / name) not in names for name in files):
                    raise DocumentFeedbackWorkspaceError(
                        "The fixed input folder contains unlisted paths."
                    )
        finally:
            os.close(root_fd)
    except (DescriptorPathError, OSError) as exc:
        raise DocumentFeedbackWorkspaceError(
            "Fixed inputs must be existing regular copies."
        ) from exc


def _private_file_stat(root_fd: int, relative_path: str) -> os.stat_result:
    descriptor = open_regular_file_at_descriptor(
        parent_descriptor=root_fd, relative_path=relative_path
    )
    try:
        info = os.fstat(descriptor)
        if info.st_nlink != 1:
            raise DocumentFeedbackWorkspaceError(
                "Files in a private attempt must not have hard links."
            )
        return info
    finally:
        os.close(descriptor)
