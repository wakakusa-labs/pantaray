from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

MIGRATION_VERSION_PREFIX_LENGTH = 4


@dataclass(frozen=True)
class MigrationSpec:
    version: int
    name: str
    sql: str

    @property
    def checksum_sha256(self) -> str:
        return hashlib.sha256(self.sql.encode("utf-8")).hexdigest()


class MigrationError(RuntimeError):
    """Raised when local runtime migrations cannot be applied safely."""


def load_default_migrations() -> tuple[MigrationSpec, ...]:
    migrations_dir = Path(__file__).resolve().parent.parent.parent / "migrations"
    migration_names = (
        "0111_baseline.sql",
        "0112_local_owner.sql",
        "0113_local_embedding_profile.sql",
        "0114_action_tool_call_identity.sql",
        "0115_memory_fragment_trigram_index.sql",
        "0116_action_provider_turn_identity.sql",
        "0117_source_records.sql",
        "0118_source_records_memory.sql",
        "0119_approved_folder_manifest_roots.sql",
        "0120_insight_source_cursor.sql",
        "0121_memory_note_source.sql",
        "0122_action_provider_turn_fingerprint.sql",
        "0123_chat_items.sql",
        "0124_memory_chat_cursors.sql",
        "0125_workspace_folders_in_projects.sql",
        "0126_action_withdrawn_messages.sql",
        "0127_suggestion_dismiss_reason.sql",
        "0128_memory_dismissal_cursors.sql",
        "0129_memory_manifest_roots.sql",
        "0130_integration_permissions.sql",
        "0131_suggestion_artifacts.sql",
        "0132_memory_search_indexes.sql",
        "0133_suggestion_outcome_verdicts.sql",
        "0134_drop_suggestion_outcome_verdicts.sql",
        "0135_todo_items.sql",
        "0136_todo_progress.sql",
        "0137_todo_starts_on.sql",
        "0138_workspace_organization_icons.sql",
        "0139_todo_start_unset.sql",
        "0140_todo_import_drafts.sql",
        "0141_todo_organization.sql",
        "0142_todo_attachments.sql",
        "0143_approval_review_source.sql",
        "0144_approval_review_question_reason.sql",
        "0145_run_owned_tool_runtime_resources.sql",
        "0146_running_command_invocation_audits.sql",
        "0147_hook_states.sql",
        "0148_hook_inbox.sql",
        "0149_memory_update_hook_inbox.sql",
        "0150_hook_states_per_user.sql",
        "0151_hook_settings.sql",
        "0152_agent_tasks.sql",
        "0153_user_hooks.sql",
        "0154_user_hook_titles.sql",
        "0155_activity_watch.sql",
        "0156_todo_hook_origin.sql",
        "0157_todo_deferred_run.sql",
        "0158_microphone_watch.sql",
        "0159_help_outcome_states.sql",
        "0160_message_only_dismissal.sql",
        "0161_todo_suggestion_completion.sql",
        "0162_todo_auto_completions.sql",
        "0163_suggestion_ratings.sql",
        "0164_memory_update_without_activity_summaries.sql",
        "0165_retire_activity_summary_generation.sql",
        "0166_todo_suggestion_appends.sql",
        "0167_todo_suggestion_append_handover.sql",
        "0168_message_watch.sql",
        "0169_message_watch_reads.sql",
        "0170_message_watch_services.sql",
        "0171_user_hooks_todo_origin.sql",
        "0172_calendar_event_states.sql",
        "0173_watch_own_writes.sql",
        "0174_todo_goal_words_or_target.sql",
        "0175_feedback_memory_inbox.sql",
        "0176_verified_suggestion_files.sql",
        "0177_todo_ready_files.sql",
    )
    return tuple(
        MigrationSpec(
            version=_parse_migration_version(name),
            name=name,
            sql=(migrations_dir / name).read_text(encoding="utf-8"),
        )
        for name in migration_names
    )


def _parse_migration_version(migration_name: str) -> int:
    prefix = migration_name[:MIGRATION_VERSION_PREFIX_LENGTH]
    separator = migration_name[
        MIGRATION_VERSION_PREFIX_LENGTH : MIGRATION_VERSION_PREFIX_LENGTH + 1
    ]
    if separator != "_" or not prefix.isdecimal():
        raise MigrationError(f"Invalid local runtime migration name: {migration_name}")
    return int(prefix)
