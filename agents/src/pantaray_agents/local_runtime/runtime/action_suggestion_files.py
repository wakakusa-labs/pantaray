"""Give an Action its own copy of the files of the Suggestions it continues.

Accepting an offer and replying to a notice both create the Action in one
submit transaction. Inside it, the bytes of each file the Suggestion lists are
copied from the Suggestion's folder into a new file at ``suggestion/{path}`` in
the Action's scratch workspace, and the first USER message names the copied
paths. Each USER message of a TODO's conversation likewise carries the
Suggestions added to that TODO since the last one, with their files copied to
``suggestion/{suggestion_id}/{path}``. A copy, not a hard link: the Action
edits its files in place, and that must change neither the Suggestion's file
nor another Action's copy of it. From then on the Action's copy is the one
that counts: the Suggestion's folder may be removed.
"""

from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import uuid
from pathlib import Path
from types import TracebackType
from typing import Self

from pantaray_agents.local_runtime.descriptor_access import (
    DescriptorPathError,
    DescriptorPathMissingError,
    open_directory_at_descriptor,
    open_directory_descriptor,
    open_regular_file_at_descriptor,
)
from pantaray_agents.local_runtime.todos.action_link import served_todo_id
from pantaray_agents.local_runtime.todos.model import TodoId
from pantaray_agents.local_runtime.todos.project_change import tell_todo_project
from pantaray_agents.local_runtime.todos.suggestion_appends import (
    hand_appended_suggestions,
)
from pantaray_agents.local_runtime.tooling.action_session_temp_paths import (
    MANAGED_DIRECTORY_MODE,
    open_durable_action_storage_child,
    resolve_action_storage_paths,
    resolve_suggestion_artifacts_root,
)
from pantaray_agents.local_runtime.tooling.resources.action_session_temp_cleanup import (
    remove_descriptor_confined_directory_child,
)
from pantaray_agents.schema.agent.action_message import AddedSuggestionInput
from pantaray_agents.schema.agent.suggestion import SUGGESTION_ARTIFACTS_ADAPTER

from .action_message_models import (
    ExistingActionTarget,
    NewActionTarget,
    SubmitActionMessageCommand,
)

logger = logging.getLogger(__name__)

# The workspace directory a Suggestion's files are copied into.
SUGGESTION_FILES_DIRNAME = "suggestion"
_COPIED_FILE_MODE = 0o600


class ActionSuggestionFiles:
    """The Suggestion files one submit transaction copies into an Action.

    Enter it outside that transaction: when the transaction does not commit,
    the directory it created for a new Action is removed on the way out. A
    copy into an existing Action is left, and the message that retries the
    hand-over keeps it.
    """

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._workspace: Path | None = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if exc_type is not None and self._workspace is not None:
            remove_descriptor_confined_directory_child(
                parent_path=self._workspace, child_name=SUGGESTION_FILES_DIRNAME
            )

    def copy(
        self,
        command: SubmitActionMessageCommand,
        action_id: str,
        connection: sqlite3.Connection,
    ) -> SubmitActionMessageCommand:
        """The command whose message carries the Suggestions its Action continues.

        A new Action started from a Suggestion gets that Suggestion's files
        (`suggestion_files`); a message of a TODO's conversation gets the
        Suggestions added to the TODO that no earlier message carried
        (`added_suggestions`), each one handed over in this transaction, and
        the TODO's project when it is not the one last told
        (`tell_todo_project`). A
        listed path that is not a regular file inside the Suggestion's folder,
        such as a symlink, is left out.
        """

        command = self._copy_origin_files(command, action_id, connection)
        todo_id = _conversation_todo(connection, command)
        if todo_id is None:
            return command
        command = tell_todo_project(connection, command, todo_id=todo_id)
        handed = hand_appended_suggestions(
            connection,
            user_id=command.user_id,
            todo_id=todo_id,
            message_id=command.message.message_id,
        )
        if not handed:
            return command
        if isinstance(command.target, NewActionTarget):
            self._workspace = resolve_action_storage_paths(
                db_path=self._db_path, user_id=command.user_id, action_id=action_id
            ).workspace
        added = tuple(
            AddedSuggestionInput(
                text=suggestion.answer,
                files=_copy_added_files(
                    db_path=self._db_path,
                    user_id=command.user_id,
                    action_id=action_id,
                    suggestion_id=suggestion.suggestion_id,
                    artifacts=suggestion.artifacts,
                ),
            )
            for suggestion in handed
        )
        message = command.message.model_copy(update={"added_suggestions": added})
        return command.model_copy(update={"message": message})

    def _copy_origin_files(
        self,
        command: SubmitActionMessageCommand,
        action_id: str,
        connection: sqlite3.Connection,
    ) -> SubmitActionMessageCommand:
        target = command.target
        if not isinstance(target, NewActionTarget):
            return command
        suggestion_id = target.suggestion_id or target.reply_to_suggestion_id
        if suggestion_id is None:
            return command
        row = connection.execute(
            "SELECT artifacts_json FROM agent_suggestions"
            " WHERE user_id = ? AND suggestion_id = ?",
            (command.user_id, suggestion_id),
        ).fetchone()
        # A missing row is refused by the origin check of the same transaction.
        if row is None:
            return command
        artifacts = SUGGESTION_ARTIFACTS_ADAPTER.validate_json(row["artifacts_json"])
        if not artifacts:
            return command
        linked = self._copy_files(
            user_id=command.user_id,
            action_id=action_id,
            suggestion_id=suggestion_id,
            artifacts=artifacts,
        )
        if len(linked) < len(artifacts):
            logger.warning(
                "Suggestion %s lists %d files that are not regular files in its "
                "folder; they were not copied",
                suggestion_id,
                len(artifacts) - len(linked),
            )
        if not linked:
            return command
        message = command.message.model_copy(update={"suggestion_files": linked})
        return command.model_copy(update={"message": message})

    def _copy_files(
        self,
        *,
        user_id: str,
        action_id: str,
        suggestion_id: str,
        artifacts: list[str],
    ) -> tuple[str, ...]:
        try:
            source_fd = open_directory_descriptor(
                root_path=resolve_suggestion_artifacts_root(
                    db_path=self._db_path, user_id=user_id, suggestion_id=suggestion_id
                )
            )
        except DescriptorPathMissingError:
            return ()
        try:
            paths = resolve_action_storage_paths(
                db_path=self._db_path, user_id=user_id, action_id=action_id
            )
            self._workspace = paths.workspace
            target_fd = _create_suggestion_directory(
                storage_base=paths.storage_base, workspace=paths.workspace
            )
            try:
                return tuple(
                    f"{SUGGESTION_FILES_DIRNAME}/{path}"
                    for path in artifacts
                    if _copy_file(source_fd=source_fd, target_fd=target_fd, path=path)
                )
            finally:
                os.close(target_fd)
        finally:
            os.close(source_fd)


def _create_suggestion_directory(*, storage_base: Path, workspace: Path) -> int:
    """Create ``{workspace}/suggestion`` without following a symlink on the way."""

    descriptor = os.open(storage_base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for name in workspace.relative_to(storage_base).parts:
            child = open_durable_action_storage_child(parent_fd=descriptor, name=name)
            os.close(descriptor)
            descriptor = child
        # The Action is new, so an existing directory is not one to reuse.
        os.mkdir(
            SUGGESTION_FILES_DIRNAME, mode=MANAGED_DIRECTORY_MODE, dir_fd=descriptor
        )
        os.fsync(descriptor)
        return os.open(
            SUGGESTION_FILES_DIRNAME,
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
            dir_fd=descriptor,
        )
    finally:
        os.close(descriptor)


def _conversation_todo(
    connection: sqlite3.Connection, command: SubmitActionMessageCommand
) -> TodoId | None:
    """The TODO whose conversation this message is in, or None."""

    target = command.target
    if isinstance(target, ExistingActionTarget):
        return served_todo_id(
            connection, user_id=command.user_id, action_id=target.action_id
        )
    if command.message.todo_handoff is not None:
        return command.message.todo_handoff.todo_id
    suggestion_id = target.suggestion_id or target.reply_to_suggestion_id
    if suggestion_id is None:
        return None
    row = connection.execute(
        "SELECT todo_id FROM todo_items WHERE user_id = ? AND suggestion_id = ?",
        (command.user_id, suggestion_id),
    ).fetchone()
    return None if row is None else str(row[0])


def _copy_added_files(
    *,
    db_path: Path,
    user_id: str,
    action_id: str,
    suggestion_id: str,
    artifacts: tuple[str, ...],
) -> tuple[str, ...]:
    """Copy an added Suggestion's files to ``suggestion/{suggestion_id}/``;
    their workspace paths."""

    if not artifacts:
        return ()
    try:
        source_fd = open_directory_descriptor(
            root_path=resolve_suggestion_artifacts_root(
                db_path=db_path, user_id=user_id, suggestion_id=suggestion_id
            )
        )
    except DescriptorPathMissingError:
        return ()
    try:
        paths = resolve_action_storage_paths(
            db_path=db_path, user_id=user_id, action_id=action_id
        )
        target_fd = os.open(
            paths.storage_base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        )
        for name in (
            *paths.workspace.relative_to(paths.storage_base).parts,
            SUGGESTION_FILES_DIRNAME,
            suggestion_id,
        ):
            try:
                child = open_durable_action_storage_child(
                    parent_fd=target_fd, name=name
                )
            finally:
                os.close(target_fd)
            target_fd = child
        try:
            return tuple(
                f"{SUGGESTION_FILES_DIRNAME}/{suggestion_id}/{path}"
                for path in artifacts
                if _copy_file(
                    source_fd=source_fd,
                    target_fd=target_fd,
                    path=path,
                    keep_existing=True,
                )
            )
        finally:
            os.close(target_fd)
    finally:
        os.close(source_fd)


def _copy_file(
    *, source_fd: int, target_fd: int, path: str, keep_existing: bool = False
) -> bool:
    """Copy one file; with `keep_existing`, a whole copy already at the path,
    left by a hand-over that did not commit, stays as it is."""
    *parents, name = path.split("/")
    try:
        source_parent = open_directory_at_descriptor(
            parent_descriptor=source_fd, relative_path="/".join(parents) or "."
        )
    except DescriptorPathError:
        return False
    try:
        try:
            file_fd = open_regular_file_at_descriptor(
                parent_descriptor=source_parent, relative_path=name
            )
        except DescriptorPathError:
            return False
    finally:
        os.close(source_parent)
    try:
        target_parent = os.dup(target_fd)
        try:
            for directory in parents:
                child = open_durable_action_storage_child(
                    parent_fd=target_parent, name=directory
                )
                os.close(target_parent)
                target_parent = child
            # Written under a temporary name and linked into place, so the path
            # only ever holds a whole copy and an existing one is never replaced.
            # The temporary name leaves the file's own out, so a name near
            # the file system's limit still fits.
            written = f".{uuid.uuid4().hex}.part" if keep_existing else name
            copy_fd = os.open(
                written,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                _COPIED_FILE_MODE,
                dir_fd=target_parent,
            )
            # Bytes are read from the descriptor that passed the checks, so a
            # name swapped since then cannot bring in anything else.
            with (
                os.fdopen(file_fd, "rb", closefd=False) as source,
                os.fdopen(copy_fd, "wb") as copy,
            ):
                shutil.copyfileobj(source, copy)
                copy.flush()
                os.fsync(copy.fileno())
            if keep_existing:
                try:
                    os.link(
                        written,
                        name,
                        src_dir_fd=target_parent,
                        dst_dir_fd=target_parent,
                        follow_symlinks=False,
                    )
                except FileExistsError:
                    pass
                finally:
                    os.unlink(written, dir_fd=target_parent)
            os.fsync(target_parent)
        finally:
            os.close(target_parent)
    finally:
        os.close(file_fd)
    return True


__all__ = ["SUGGESTION_FILES_DIRNAME", "ActionSuggestionFiles"]
