-- Baseline: the schema and rows a new database had after migrations
-- 0001-0111. Stores older than 0112 are deleted at startup
-- (LOCAL_RUNTIME_RESET_VERSION), so only new databases run this file.

CREATE TABLE users (
    user_id TEXT PRIMARY KEY,
    ui_language TEXT NOT NULL,
    last_import_completed_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE tool_definitions (
    tool_id TEXT PRIMARY KEY,
    tool_name TEXT NOT NULL,
    tool_description TEXT NOT NULL,
    category TEXT NOT NULL,
    risk_level TEXT NOT NULL,
    input_schema_json TEXT NOT NULL CHECK (json_valid(input_schema_json)),
    output_schema_json TEXT CHECK (output_schema_json IS NULL OR json_valid(output_schema_json)),
    rate_limit_json TEXT CHECK (rate_limit_json IS NULL OR json_valid(rate_limit_json)),
    is_enabled INTEGER NOT NULL CHECK (is_enabled IN (0, 1)),
    version TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
, intent_class TEXT, required_capabilities_json TEXT, timeout_ms INTEGER, llm_guide_json TEXT);

CREATE TABLE agent_facts (
    fact_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('processing', 'success', 'error', 'canceled', 'timeout')),
    facts_profile_brief TEXT,
    error TEXT CHECK (error IS NULL OR json_valid(error)),
    prompt_text TEXT,
    response_text TEXT,
    llm_output TEXT CHECK (llm_output IS NULL OR json_valid(llm_output)),
    prompt_name TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    source_insight_ids TEXT CHECK (source_insight_ids IS NULL OR json_valid(source_insight_ids)),
    structured_fact_storage_path TEXT,
    structured_fact_sha256 TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
);

CREATE TABLE memory_artifacts (
    artifact_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    source_type TEXT NOT NULL CHECK (source_type IN ('long_term_insight', 'facts')),
    source_record_id TEXT NOT NULL,
    root_path TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    logical_created_at TEXT NOT NULL,
    logical_updated_at TEXT NOT NULL,
    indexed_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    UNIQUE (user_id, source_type, source_record_id)
);

CREATE TABLE memory_artifact_files (
    file_id TEXT PRIMARY KEY,
    artifact_id TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    byte_size INTEGER NOT NULL CHECK (byte_size >= 0),
    mime_type TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (artifact_id) REFERENCES memory_artifacts(artifact_id) ON DELETE CASCADE,
    UNIQUE (artifact_id, relative_path)
);

CREATE TABLE memory_artifact_blocks (
    block_rowid INTEGER PRIMARY KEY AUTOINCREMENT,
    block_id TEXT NOT NULL UNIQUE,
    file_id TEXT NOT NULL,
    block_kind TEXT NOT NULL CHECK (block_kind IN ('heading', 'paragraph', 'list_item')),
    heading_path TEXT,
    block_index INTEGER NOT NULL CHECK (block_index >= 0),
    search_text TEXT NOT NULL,
    preview_text TEXT NOT NULL,
    start_offset INTEGER CHECK (start_offset IS NULL OR start_offset >= 0),
    end_offset INTEGER CHECK (end_offset IS NULL OR end_offset >= 0),
    FOREIGN KEY (file_id) REFERENCES memory_artifact_files(file_id) ON DELETE CASCADE,
    UNIQUE (file_id, block_index)
);

CREATE VIRTUAL TABLE memory_artifact_blocks_fts USING fts5(
    search_text,
    content='memory_artifact_blocks',
    content_rowid='block_rowid'
);

CREATE TABLE scheduler_jobs (
    job_name TEXT PRIMARY KEY,
    job_kind TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('active', 'paused', 'blocked')),
    cursor_value TEXT,
    next_run_after TEXT,
    last_started_at TEXT,
    last_completed_at TEXT,
    last_success_at TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_failures >= 0)
);

CREATE TABLE scheduler_job_runs (
    run_id TEXT PRIMARY KEY,
    job_name TEXT NOT NULL,
    logical_window_start TEXT NOT NULL,
    logical_window_end TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'completed', 'failed', 'skipped')),
    attempt INTEGER NOT NULL DEFAULT 1 CHECK (attempt >= 1),
    error_code TEXT,
    error_details_json TEXT CHECK (error_details_json IS NULL OR json_valid(error_details_json)),
    enqueued_at TEXT NOT NULL,
    started_at TEXT,
    completed_at TEXT,
    FOREIGN KEY (job_name) REFERENCES scheduler_jobs(job_name) ON DELETE CASCADE
);

CREATE TABLE fts_jobs (
    fts_job_id TEXT PRIMARY KEY,
    target_table TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'completed', 'failed')),
    enqueued_at TEXT NOT NULL,
    started_at TEXT,
    completed_at TEXT,
    last_indexed_cursor TEXT,
    error_message TEXT
);

CREATE TABLE import_runs (
    import_run_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('running', 'completed', 'failed')),
    started_at TEXT NOT NULL,
    completed_at TEXT,
    requested_by TEXT NOT NULL,
    force_reindex INTEGER NOT NULL CHECK (force_reindex IN (0, 1)),
    error_code TEXT,
    error_message TEXT,
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
);

CREATE TABLE import_run_sources (
    import_run_source_id TEXT PRIMARY KEY,
    import_run_id TEXT NOT NULL,
    source_name TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('running', 'completed', 'failed', 'skipped')),
    watermark_value TEXT,
    imported_count INTEGER NOT NULL DEFAULT 0 CHECK (imported_count >= 0),
    skipped_count INTEGER NOT NULL DEFAULT 0 CHECK (skipped_count >= 0),
    artifact_repaired_count INTEGER NOT NULL DEFAULT 0 CHECK (artifact_repaired_count >= 0),
    started_at TEXT NOT NULL,
    completed_at TEXT,
    error_code TEXT,
    error_message TEXT,
    FOREIGN KEY (import_run_id) REFERENCES import_runs(import_run_id) ON DELETE CASCADE,
    UNIQUE (import_run_id, source_name)
);

CREATE TABLE runtime_lock_resources (
                resource_id TEXT PRIMARY KEY,
                lock_path TEXT NOT NULL,
                lock_id TEXT NOT NULL,
                owner_pid INTEGER NOT NULL CHECK (owner_pid > 0),
                status TEXT NOT NULL CHECK (
                    status IN ('active', 'cleaned', 'cleanup_failed', 'abandoned')
                ),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                cleaned_at TEXT,
                cleanup_error TEXT,
                cleanup_attempts INTEGER NOT NULL DEFAULT 0 CHECK (cleanup_attempts >= 0)
            );

CREATE TABLE runtime_lock_events (
                event_id TEXT PRIMARY KEY,
                resource_id TEXT,
                event_type TEXT NOT NULL,
                message TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (resource_id) REFERENCES runtime_lock_resources(resource_id) ON DELETE SET NULL
            );

CREATE TABLE agent_suggestion_history (
            suggestion_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            suggestion_created_at TEXT NOT NULL,
            suggestion_updated_at TEXT NOT NULL,
            suggestion_status TEXT NOT NULL CHECK (
                suggestion_status IN ('processing', 'success', 'error', 'timeout', 'canceled')
            ),
            has_suggestion INTEGER NOT NULL CHECK (has_suggestion IN (0, 1)),
            answer TEXT NOT NULL,
            interaction_contract TEXT CHECK (
                interaction_contract IS NULL
                OR interaction_contract IN ('action_offer', 'message_only')
            ),
            user_reaction TEXT,
            accepted_at TEXT,
            rejected_at TEXT,
            action_status TEXT CHECK (
                action_status IS NULL
                OR action_status IN (
                    'idle',
                    'processing',
                    'success',
                    'error',
                    'canceled'
                )
            ),
            action_failure_code TEXT,
            action_failure_stage TEXT,
            action_failure_message_public TEXT,
            action_request_payload_present INTEGER NOT NULL DEFAULT 0 CHECK (
                action_request_payload_present IN (0, 1)
            ),
            action_id TEXT,
            action_created_at TEXT,
            action_updated_at TEXT,
            final_output TEXT,
            last_sequence INTEGER NOT NULL DEFAULT 0 CHECK (last_sequence >= 0),
            CHECK (interaction_contract <> 'message_only' OR user_reaction IS NULL),
            CHECK (
                (has_suggestion = 1 AND interaction_contract IS NOT NULL)
                OR (has_suggestion = 0 AND interaction_contract IS NULL)
            ),
            FOREIGN KEY (suggestion_id) REFERENCES agent_suggestions(suggestion_id) ON DELETE CASCADE,
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
            FOREIGN KEY (action_id) REFERENCES agent_actions(action_id) ON DELETE SET NULL
        );

CREATE TABLE agent_suggestion_critics (
    critic_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    suggestion_id TEXT,
    model TEXT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('triggered', 'suppressed')),
    critic_score INTEGER CHECK (critic_score IS NULL OR (critic_score >= 0 AND critic_score <= 100)),
    status TEXT NOT NULL CHECK (status IN ('success', 'error')),
    critic_input TEXT NOT NULL CHECK (json_valid(critic_input)),
    prompt_text TEXT,
    response_text TEXT,
    thinking TEXT,
    embeddings_artifact_path TEXT,
    latency_ms INTEGER CHECK (latency_ms IS NULL OR latency_ms >= 0),
    error TEXT CHECK (error IS NULL OR json_valid(error)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    FOREIGN KEY (suggestion_id) REFERENCES "agent_suggestions"(suggestion_id) ON DELETE SET NULL
);

CREATE TABLE memory_record_references (
    user_id TEXT NOT NULL,
    owner_memory_key TEXT NOT NULL,
    local_ref_id TEXT NOT NULL,
    target_memory_key TEXT NOT NULL,
    reference_note TEXT,
    anchor_text TEXT,
    anchor_order INTEGER NOT NULL CHECK (anchor_order >= 0),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    PRIMARY KEY (owner_memory_key, local_ref_id)
);

CREATE TABLE process_events (
            process_event_rowid INTEGER PRIMARY KEY AUTOINCREMENT,
            process_id TEXT NOT NULL,
            event_seq INTEGER NOT NULL CHECK (event_seq >= 1),
            event_id TEXT NOT NULL,
            event_name TEXT NOT NULL,
            payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
            chunk_index INTEGER,
            created_at TEXT NOT NULL,
            FOREIGN KEY (process_id) REFERENCES processes(process_id) ON DELETE CASCADE,
            UNIQUE (process_id, event_seq),
            UNIQUE (process_id, event_id)
        );

CREATE TABLE jobs (
            job_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            job_type TEXT NOT NULL,
            process_id TEXT,
            status TEXT NOT NULL CHECK (
                status IN (
                    'queued',
                    'running',
                    'paused',
                    'retryable_error',
                    'blocked',
                    'completed',
                    'failed',
                    'abandoned',
                    'canceled'
                )
            ),
            attempt INTEGER NOT NULL DEFAULT 0 CHECK (attempt >= 0),
            claimed_by TEXT,
            claimed_at TEXT,
            heartbeat_at TEXT,
            cancel_requested_at TEXT,
            timeout_at TEXT,
            next_retry_at TEXT,
            scheduled_at TEXT NOT NULL,
            started_at TEXT,
            completed_at TEXT,
            error_code TEXT,
            logical_key TEXT,
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
            FOREIGN KEY (process_id) REFERENCES processes(process_id) ON DELETE SET NULL
        );

CREATE TABLE job_attempts (
            attempt_id TEXT PRIMARY KEY,
            job_id TEXT NOT NULL,
            attempt_number INTEGER NOT NULL CHECK (attempt_number >= 1),
            started_at TEXT NOT NULL,
            completed_at TEXT,
            status TEXT NOT NULL CHECK (status IN ('running', 'completed', 'failed', 'canceled')),
            error_code TEXT,
            error_message TEXT,
            FOREIGN KEY (job_id) REFERENCES jobs(job_id) ON DELETE CASCADE,
            UNIQUE (job_id, attempt_number)
        );

CREATE VIRTUAL TABLE memory_search_agent_suggestions_fts USING fts5(
    answer,
    content='agent_suggestions',
    content_rowid='rowid'
);

CREATE VIRTUAL TABLE memory_search_agent_actions_fts USING fts5(
    final_output,
    content='agent_actions',
    content_rowid='rowid'
);

CREATE VIRTUAL TABLE memory_search_activity_logs_fts USING fts5(
    description,
    content='activity_logs',
    content_rowid='rowid'
);

CREATE VIRTUAL TABLE memory_search_activity_summaries_fts USING fts5(
    summary,
    content='activity_summaries',
    content_rowid='rowid'
);

CREATE TABLE workspace_organizations (
    organization_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('active', 'inactive')) DEFAULT 'active',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    UNIQUE (user_id, organization_id),
    UNIQUE (user_id, display_name)
);

CREATE TABLE workspace_projects (
    project_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('active', 'inactive')) DEFAULT 'active',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL, sort_order INTEGER NOT NULL DEFAULT 0
CHECK (sort_order >= 0),
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    UNIQUE (user_id, project_id),
    UNIQUE (user_id, display_name)
);

CREATE TABLE workspace_project_organizations (
    user_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    organization_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (user_id, project_id, organization_id),
    FOREIGN KEY (user_id, project_id)
        REFERENCES workspace_projects(user_id, project_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id, organization_id)
        REFERENCES workspace_organizations(user_id, organization_id) ON DELETE CASCADE
);

CREATE TABLE approval_preferences (
    preference_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    scope_type TEXT NOT NULL CHECK (scope_type = 'global'),
    scope_ref TEXT CHECK (scope_ref IS NULL),
    approval_mode TEXT NOT NULL CHECK (approval_mode IN ('prompt_each_time', 'always_allow')),
    applies_to_json TEXT NOT NULL CHECK (json_valid(applies_to_json)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL CHECK (updated_by = 'user'),
    revoked_at TEXT,
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    CHECK (scope_type = 'global' AND scope_ref IS NULL)
);

CREATE TABLE capability_grants (
    grant_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    preference_id TEXT,
    capability TEXT NOT NULL,
    scope_type TEXT NOT NULL CHECK (scope_type = 'global'),
    scope_ref TEXT CHECK (scope_ref IS NULL),
    grant_source TEXT NOT NULL CHECK (grant_source IN ('settings', 'prompt')),
    granted_at TEXT NOT NULL,
    granted_by TEXT NOT NULL CHECK (granted_by = 'user'),
    revoked_at TEXT,
    revocation_reason TEXT,
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    FOREIGN KEY (preference_id) REFERENCES approval_preferences(preference_id) ON DELETE SET NULL,
    CHECK (scope_type = 'global' AND scope_ref IS NULL)
);

CREATE TABLE execution_sessions (
    execution_session_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    action_id TEXT,
    parent_execution_session_id TEXT,
    exec_mode TEXT NOT NULL CHECK (
        exec_mode IN ('brokered_file_ops', 'workspace_command')
    ),
    cwd_path TEXT NOT NULL,
    action_temp_dir TEXT,
    app_runtime_python TEXT,
    network_policy TEXT NOT NULL,
    capability_snapshot_json TEXT NOT NULL CHECK (json_valid(capability_snapshot_json)),
    tool_allowlist_json TEXT CHECK (
        tool_allowlist_json IS NULL OR json_valid(tool_allowlist_json)
    ),
    status TEXT NOT NULL CHECK (
        status IN ('running', 'completed', 'failed', 'canceled', 'expired')
    ),
    started_at TEXT NOT NULL,
    completed_at TEXT,
    expires_at TEXT, read_access_scope TEXT NOT NULL DEFAULT 'workspace'
CHECK (read_access_scope IN ('workspace', 'full_access')),
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    FOREIGN KEY (action_id) REFERENCES agent_actions(action_id) ON DELETE CASCADE,
    FOREIGN KEY (parent_execution_session_id)
        REFERENCES execution_sessions(execution_session_id) ON DELETE SET NULL
);

CREATE TABLE workspace_manifests (
    manifest_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    action_id TEXT NOT NULL,
    execution_session_id TEXT,
    scratch_root_path TEXT NOT NULL,
    created_at TEXT NOT NULL,
    materialized_at TEXT,
    status TEXT NOT NULL CHECK (status IN ('materializing', 'ready', 'failed')),
    error_json TEXT CHECK (error_json IS NULL OR json_valid(error_json)), workspace_context_snapshot_json TEXT NOT NULL
DEFAULT '{"folders":[],"organizations":[],"projects":[]}'
CHECK (json_valid(workspace_context_snapshot_json)),
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    FOREIGN KEY (action_id) REFERENCES agent_actions(action_id) ON DELETE CASCADE,
    FOREIGN KEY (execution_session_id)
        REFERENCES execution_sessions(execution_session_id) ON DELETE SET NULL,
    UNIQUE (action_id)
);

CREATE TABLE tool_invocations (
    invocation_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    action_id TEXT NOT NULL,
    step_id TEXT,
    tool_id TEXT NOT NULL,
    manifest_id TEXT,
    execution_session_id TEXT NOT NULL,
    cwd TEXT,
    timeout_ms INTEGER CHECK (timeout_ms IS NULL OR timeout_ms > 0),
    intent_class TEXT NOT NULL CHECK (
        intent_class IN (
            'read_only',
            'surgical_edit',
            'bulk_edit',
            'process_exec_local',
            'dependency_install',
            'dependency_update',
            'network_access',
            'automation_control',
            'screen_capture'
        )
    ),
    network_policy TEXT,
    command_summary_json TEXT CHECK (
        command_summary_json IS NULL OR json_valid(command_summary_json)
    ),
    capability_snapshot_json TEXT CHECK (
        capability_snapshot_json IS NULL OR json_valid(capability_snapshot_json)
    ),
    tool_request_id TEXT,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    status TEXT NOT NULL CHECK (
        status IN ('queued', 'running', 'completed', 'failed', 'canceled', 'timed_out')
    ),
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    FOREIGN KEY (action_id) REFERENCES agent_actions(action_id) ON DELETE CASCADE,
    FOREIGN KEY (step_id) REFERENCES agent_action_steps(step_id) ON DELETE SET NULL,
    FOREIGN KEY (tool_id) REFERENCES tool_definitions(tool_id) ON DELETE RESTRICT,
    FOREIGN KEY (manifest_id) REFERENCES workspace_manifests(manifest_id) ON DELETE SET NULL,
    FOREIGN KEY (execution_session_id)
        REFERENCES execution_sessions(execution_session_id) ON DELETE CASCADE
);

CREATE TABLE tool_outputs (
    output_id TEXT PRIMARY KEY,
    invocation_id TEXT NOT NULL,
    search_text TEXT,
    stdout_text TEXT,
    stderr_text TEXT,
    output_json TEXT CHECK (output_json IS NULL OR json_valid(output_json)),
    redaction_applied INTEGER NOT NULL CHECK (redaction_applied IN (0, 1)),
    created_at TEXT NOT NULL, output_storage_kind TEXT CHECK (
    output_storage_kind IS NULL
    OR output_storage_kind IN ('inline_json', 'action_file')
),
    FOREIGN KEY (invocation_id) REFERENCES tool_invocations(invocation_id) ON DELETE CASCADE
);

CREATE TABLE tool_runtime_resources (
    resource_id TEXT PRIMARY KEY,
    execution_session_id TEXT NOT NULL,
    tool_invocation_id TEXT,
    action_id TEXT,
    resource_kind TEXT NOT NULL CHECK (
        resource_kind IN ('process_group', 'temp_file', 'temp_dir', 'socket', 'lock')
    ),
    status TEXT NOT NULL CHECK (
        status IN ('active', 'cleaned', 'cleanup_failed', 'abandoned')
    ),
    pid INTEGER,
    pgid INTEGER,
    process_start_signature TEXT,
    resource_path TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    cleaned_at TEXT,
    cleanup_error TEXT,
    cleanup_attempts INTEGER NOT NULL DEFAULT 0 CHECK (cleanup_attempts >= 0),
    lock_id TEXT,
    FOREIGN KEY (execution_session_id)
        REFERENCES execution_sessions(execution_session_id) ON DELETE CASCADE,
    FOREIGN KEY (tool_invocation_id)
        REFERENCES tool_invocations(invocation_id) ON DELETE SET NULL
);

CREATE TABLE tool_runtime_resource_events (
    event_id TEXT PRIMARY KEY,
    resource_id TEXT,
    tool_invocation_id TEXT,
    action_id TEXT,
    event_type TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (resource_id)
        REFERENCES tool_runtime_resources(resource_id) ON DELETE SET NULL,
    FOREIGN KEY (tool_invocation_id)
        REFERENCES tool_invocations(invocation_id) ON DELETE SET NULL
);

CREATE TABLE agent_insight_update_runs (
    insight_update_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    insight_id TEXT,
    status TEXT NOT NULL CHECK (status IN ('processing', 'success', 'error')),
    base_storage_path TEXT,
    base_sha256 TEXT,
    final_storage_path TEXT,
    final_sha256 TEXT,
    insight_profile_brief TEXT,
    error TEXT CHECK (error IS NULL OR json_valid(error)),
    prompt_name TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
);

CREATE TABLE agent_insight_update_run_steps (
    insight_update_id TEXT NOT NULL,
    step_number INTEGER NOT NULL CHECK (step_number > 0),
    step_kind TEXT NOT NULL CHECK (step_kind IN ('llm', 'tool')),
    status TEXT NOT NULL CHECK (status IN ('processing', 'success', 'error')),
    llm_prompt_text TEXT,
    llm_response_text TEXT,
    tool_name TEXT,
    tool_input_json TEXT CHECK (tool_input_json IS NULL OR json_valid(tool_input_json)),
    tool_output_json TEXT CHECK (tool_output_json IS NULL OR json_valid(tool_output_json)),
    error_code TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')), thinking TEXT,
    PRIMARY KEY (insight_update_id, step_number),
    FOREIGN KEY (insight_update_id) REFERENCES agent_insight_update_runs(insight_update_id) ON DELETE CASCADE
);

CREATE TABLE agent_fact_structuring_runs (
    fact_run_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    fact_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('processing', 'success', 'error')),
    base_storage_path TEXT,
    base_sha256 TEXT,
    final_storage_path TEXT,
    final_sha256 TEXT,
    facts_profile_brief TEXT,
    error TEXT CHECK (error IS NULL OR json_valid(error)),
    prompt_name TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    source_insight_ids TEXT CHECK (source_insight_ids IS NULL OR json_valid(source_insight_ids)),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
);

CREATE TABLE agent_fact_structuring_run_steps (
    fact_run_id TEXT NOT NULL,
    step_number INTEGER NOT NULL CHECK (step_number > 0),
    step_kind TEXT NOT NULL CHECK (step_kind IN ('llm', 'tool')),
    status TEXT NOT NULL CHECK (status IN ('processing', 'success', 'error')),
    llm_prompt_text TEXT,
    llm_response_text TEXT,
    tool_name TEXT,
    tool_input_json TEXT CHECK (tool_input_json IS NULL OR json_valid(tool_input_json)),
    tool_output_json TEXT CHECK (tool_output_json IS NULL OR json_valid(tool_output_json)),
    error_code TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')), thinking TEXT,
    PRIMARY KEY (fact_run_id, step_number),
    FOREIGN KEY (fact_run_id) REFERENCES agent_fact_structuring_runs(fact_run_id) ON DELETE CASCADE
);

CREATE TABLE workspace_folders (
    folder_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    canonical_real_path TEXT NOT NULL,
    real_path TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('active', 'inactive')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    UNIQUE (user_id, folder_id),
    UNIQUE (user_id, canonical_real_path)
);

CREATE TABLE workspace_folder_organizations (
    user_id TEXT NOT NULL,
    folder_id TEXT NOT NULL,
    organization_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (user_id, folder_id, organization_id),
    FOREIGN KEY (user_id, folder_id)
        REFERENCES workspace_folders(user_id, folder_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id, organization_id)
        REFERENCES workspace_organizations(user_id, organization_id) ON DELETE CASCADE
);

CREATE TABLE workspace_folder_projects (
    user_id TEXT NOT NULL,
    folder_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (user_id, folder_id, project_id),
    FOREIGN KEY (user_id, folder_id)
        REFERENCES workspace_folders(user_id, folder_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id, project_id)
        REFERENCES workspace_projects(user_id, project_id) ON DELETE CASCADE
);

CREATE TABLE file_references (
    file_reference_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    action_id TEXT NOT NULL,
    manifest_id TEXT NOT NULL,
    root_id TEXT,
    tool_invocation_id TEXT,
    local_path TEXT NOT NULL,
    canonical_local_path TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    FOREIGN KEY (action_id) REFERENCES agent_actions(action_id) ON DELETE CASCADE,
    FOREIGN KEY (manifest_id) REFERENCES workspace_manifests(manifest_id) ON DELETE CASCADE,
    FOREIGN KEY (root_id) REFERENCES workspace_manifest_roots(root_id) ON DELETE CASCADE,
    FOREIGN KEY (tool_invocation_id) REFERENCES tool_invocations(invocation_id) ON DELETE SET NULL,
    UNIQUE (action_id, manifest_id, canonical_local_path)
);

CREATE TABLE read_access_preferences (
    user_id TEXT PRIMARY KEY,
    read_access_scope TEXT NOT NULL CHECK (
        read_access_scope IN ('workspace', 'full_access')
    ),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL CHECK (updated_by = 'user'),
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
);

CREATE TABLE "activity_logs" (
    log_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    description TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('processing', 'success', 'error', 'canceled', 'timeout')),
    error TEXT CHECK (error IS NULL OR json_valid(error)),
    prompt_text TEXT,
    prompt_name TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    source_capture_paths TEXT CHECK (source_capture_paths IS NULL OR json_valid(source_capture_paths)),
    used_image_count INTEGER CHECK (used_image_count IS NULL OR used_image_count >= 0),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')), thinking TEXT,
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    UNIQUE (user_id, period_start, period_end)
);

CREATE TABLE "activity_summaries" (
    summary_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    summary_type TEXT NOT NULL CHECK (summary_type IN ('1h', '24h', '1w', '1m', '3m')),
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    summary TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('processing', 'success', 'error', 'canceled', 'timeout')),
    error TEXT CHECK (error IS NULL OR json_valid(error)),
    prompt_text TEXT,
    prompt_name TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    source_ids TEXT CHECK (source_ids IS NULL OR json_valid(source_ids)),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    thinking TEXT,
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    UNIQUE (user_id, summary_type, period_start, period_end)
);

CREATE TABLE approval_sessions (
    approval_session_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    action_id TEXT NOT NULL,
    manifest_id TEXT,
    tool_request_id TEXT NOT NULL,
    tool_invocation_id TEXT,
    tool_id TEXT NOT NULL,
    intent_class TEXT NOT NULL,
    approval_source TEXT NOT NULL CHECK (approval_source IN ('prompt', 'settings')),
    status TEXT NOT NULL CHECK (
        status IN ('pending', 'approved_once', 'denied', 'interrupted')
    ),
    approved_capabilities_json TEXT NOT NULL CHECK (json_valid(approved_capabilities_json)),
    command_summary_json TEXT NOT NULL CHECK (json_valid(command_summary_json)),
    requested_at TEXT NOT NULL,
    decided_at TEXT,
    created_at TEXT NOT NULL,
    claimed_at TEXT,
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    FOREIGN KEY (action_id) REFERENCES agent_actions(action_id) ON DELETE CASCADE,
    FOREIGN KEY (manifest_id) REFERENCES workspace_manifests(manifest_id) ON DELETE SET NULL,
    FOREIGN KEY (tool_invocation_id) REFERENCES tool_invocations(invocation_id) ON DELETE SET NULL,
    CHECK (
        (status = 'pending' AND decided_at IS NULL)
        OR (status != 'pending' AND decided_at IS NOT NULL)
    ),
    CHECK (claimed_at IS NULL OR tool_invocation_id IS NOT NULL),
    CHECK (
        status NOT IN ('pending', 'denied')
        OR (claimed_at IS NULL AND tool_invocation_id IS NULL)
    ),
    UNIQUE (user_id, tool_request_id)
);

CREATE TABLE command_invocation_audits (
    invocation_id TEXT PRIMARY KEY,
    approval_session_id TEXT,
    execution_kind TEXT NOT NULL CHECK (
        execution_kind IN ('agent_generated', 'workspace_command')
    ),
    executable_source_kind TEXT NOT NULL CHECK (
        executable_source_kind IN (
            'app_runtime_python',
            'trusted_system_executable',
            'workspace_managed_executable'
        )
    ),
    resolved_executable_path TEXT NOT NULL,
    terminal_outcome TEXT NOT NULL CHECK (
        terminal_outcome IN (
            'exited',
            'signaled',
            'timed_out',
            'canceled',
            'sandbox_violation',
            'spawn_failed',
            'budget_exceeded',
            'broker_failed'
        )
    ),
    exit_code INTEGER,
    signal INTEGER,
    stdout_bytes INTEGER NOT NULL DEFAULT 0 CHECK (stdout_bytes >= 0),
    stderr_bytes INTEGER NOT NULL DEFAULT 0 CHECK (stderr_bytes >= 0),
    stdout_max_bytes INTEGER NOT NULL CHECK (stdout_max_bytes > 0),
    stderr_max_bytes INTEGER NOT NULL CHECK (stderr_max_bytes > 0),
    temp_storage_limit_bytes INTEGER NOT NULL CHECK (temp_storage_limit_bytes > 0),
    child_count_limit INTEGER NOT NULL CHECK (child_count_limit > 0),
    open_file_lease_limit INTEGER NOT NULL CHECK (open_file_lease_limit > 0),
    budget_exceeded_kind TEXT CHECK (
        budget_exceeded_kind IS NULL
        OR budget_exceeded_kind IN (
            'stdout_limit',
            'stderr_limit',
            'temp_storage_limit',
            'child_count_limit',
            'open_file_lease_limit'
        )
    ),
    sandbox_violation_kind TEXT CHECK (
        sandbox_violation_kind IS NULL
        OR sandbox_violation_kind IN (
            'path_escape',
            'write_denied',
            'exec_denied',
            'network_denied',
            'unknown'
        )
    ),
    sandbox_violation_summary TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (invocation_id) REFERENCES tool_invocations(invocation_id) ON DELETE CASCADE,
    FOREIGN KEY (approval_session_id) REFERENCES approval_sessions(approval_session_id) ON DELETE RESTRICT
);

CREATE TABLE memory_revisions (
    user_id TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    body_kind TEXT NOT NULL CHECK (body_kind IN ('inline', 'artifact_tree')),
    inline_body TEXT,
    artifact_root_path TEXT,
    fragment_schema_version INTEGER NOT NULL CHECK (fragment_schema_version > 0),
    content_sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL, profile_brief TEXT
CHECK (profile_brief IS NULL OR length(trim(profile_brief)) > 0),
    PRIMARY KEY (user_id, revision_id),
    UNIQUE (user_id, node_id, revision_id),
    FOREIGN KEY (user_id, node_id) REFERENCES memory_nodes(user_id, node_id)
        ON DELETE NO ACTION DEFERRABLE INITIALLY DEFERRED,
    CHECK (
        (body_kind = 'inline' AND inline_body IS NOT NULL AND artifact_root_path IS NULL)
        OR
        (body_kind = 'artifact_tree' AND inline_body IS NULL AND artifact_root_path IS NOT NULL)
    )
);

CREATE TABLE memory_revision_parents (
    user_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    child_revision_id TEXT NOT NULL,
    parent_revision_id TEXT NOT NULL,
    PRIMARY KEY (user_id, child_revision_id),
    FOREIGN KEY (user_id, node_id, child_revision_id)
        REFERENCES memory_revisions(user_id, node_id, revision_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id, node_id, parent_revision_id)
        REFERENCES memory_revisions(user_id, node_id, revision_id) ON DELETE CASCADE,
    CHECK (child_revision_id != parent_revision_id)
);

CREATE TABLE memory_fragments (
    user_id TEXT NOT NULL,
    fragment_id TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    source_path TEXT NOT NULL,
    block_kind TEXT NOT NULL CHECK (block_kind IN (
        'record_root', 'document_root', 'heading', 'paragraph', 'list_item',
        'block_quote', 'code_block', 'table', 'other'
    )),
    block_index INTEGER NOT NULL CHECK (block_index >= 0),
    heading_path TEXT,
    content_text TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    PRIMARY KEY (user_id, fragment_id),
    UNIQUE (user_id, revision_id, fragment_id),
    UNIQUE (user_id, revision_id, source_path, block_index),
    FOREIGN KEY (user_id, revision_id)
        REFERENCES memory_revisions(user_id, revision_id) ON DELETE CASCADE
);

CREATE TABLE memory_links (
    user_id TEXT NOT NULL,
    source_revision_id TEXT NOT NULL,
    local_ref_id TEXT NOT NULL,
    source_fragment_id TEXT NOT NULL,
    target_fragment_id TEXT NOT NULL,
    reference_note TEXT NOT NULL CHECK (
        length(trim(reference_note)) > 0
        AND instr(reference_note, char(10)) = 0
        AND instr(reference_note, char(13)) = 0
    ),
    created_at TEXT NOT NULL,
    PRIMARY KEY (user_id, source_revision_id, local_ref_id),
    FOREIGN KEY (user_id, source_revision_id, source_fragment_id)
        REFERENCES memory_fragments(user_id, revision_id, fragment_id)
        ON DELETE CASCADE,
    FOREIGN KEY (user_id, target_fragment_id)
        REFERENCES memory_fragments(user_id, fragment_id)
        ON DELETE NO ACTION DEFERRABLE INITIALLY DEFERRED
);

CREATE TABLE memory_evidence_edges (
    user_id TEXT NOT NULL,
    derived_revision_id TEXT NOT NULL,
    source_revision_id TEXT NOT NULL,
    evidence_role TEXT NOT NULL CHECK (length(trim(evidence_role)) > 0),
    PRIMARY KEY (user_id, derived_revision_id, source_revision_id, evidence_role),
    FOREIGN KEY (user_id, derived_revision_id)
        REFERENCES memory_revisions(user_id, revision_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id, source_revision_id)
        REFERENCES memory_revisions(user_id, revision_id)
        ON DELETE NO ACTION DEFERRABLE INITIALLY DEFERRED
);

CREATE TABLE memory_link_quarantine (
    user_id TEXT NOT NULL,
    quarantine_id TEXT NOT NULL,
    owner_source TEXT NOT NULL,
    owner_record_id TEXT NOT NULL,
    local_ref_id TEXT NOT NULL,
    source_path TEXT,
    source_markup TEXT NOT NULL,
    legacy_target_memory_key TEXT,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (user_id, quarantine_id),
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
);

CREATE TABLE memory_artifact_deletions (
    user_id TEXT NOT NULL,
    deletion_id TEXT NOT NULL,
    artifact_path TEXT NOT NULL,
    reason TEXT NOT NULL CHECK (reason IN ('revision_gc', 'user_erasure')),
    state TEXT NOT NULL CHECK (
        state IN ('planned', 'quarantined', 'database_detached')
    ),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, deletion_id),
    UNIQUE (user_id, artifact_path)
);

CREATE TABLE memory_catalog_cutovers (
    cutover_name TEXT PRIMARY KEY,
    state TEXT NOT NULL CHECK (state IN ('running', 'completed', 'failed')),
    inventory_json TEXT NOT NULL CHECK (json_valid(inventory_json)),
    started_at TEXT NOT NULL,
    completed_at TEXT,
    error_code TEXT,
    CHECK (
        (state = 'completed' AND completed_at IS NOT NULL AND error_code IS NULL)
        OR (state = 'failed' AND completed_at IS NOT NULL AND error_code IS NOT NULL)
        OR (state = 'running' AND completed_at IS NULL AND error_code IS NULL)
    )
);

CREATE VIRTUAL TABLE memory_fragments_fts USING fts5(
    content_text,
    content='memory_fragments',
    content_rowid='rowid'
);

CREATE TABLE "agent_long_term_insight_state" (
    user_id TEXT PRIMARY KEY,
    source_insight_id TEXT,
    source_run_id TEXT NOT NULL,
    storage_path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    insight_profile_brief TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
);

CREATE TABLE memory_repair_queue (
    user_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    detected_revision_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('pending', 'completed')),
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    next_attempt_at TEXT NOT NULL,
    last_error_code TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    PRIMARY KEY (user_id, node_id, detected_revision_id, reason),
    FOREIGN KEY (user_id, node_id)
        REFERENCES memory_nodes(user_id, node_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id, detected_revision_id)
        REFERENCES memory_revisions(user_id, revision_id) ON DELETE CASCADE
);

CREATE TABLE memory_catalog_reconcile_state (
    singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
    last_user_id TEXT,
    last_node_id TEXT,
    updated_at TEXT NOT NULL,
    CHECK (
        (last_user_id IS NULL AND last_node_id IS NULL)
        OR (last_user_id IS NOT NULL AND last_node_id IS NOT NULL)
    )
);

CREATE TABLE agent_suggestion_run_steps (
    suggestion_id TEXT NOT NULL,
    step_number INTEGER NOT NULL CHECK (step_number > 0),
    step_kind TEXT NOT NULL CHECK (step_kind IN ('llm', 'tool')),
    status TEXT NOT NULL CHECK (status IN ('processing', 'success', 'error')),
    llm_prompt_text TEXT,
    llm_response_text TEXT,
    tool_name TEXT,
    tool_input_json TEXT CHECK (
        tool_input_json IS NULL OR json_valid(tool_input_json)
    ),
    tool_output_json TEXT CHECK (
        tool_output_json IS NULL OR json_valid(tool_output_json)
    ),
    error_code TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    PRIMARY KEY (suggestion_id, step_number),
    FOREIGN KEY (suggestion_id)
        REFERENCES agent_suggestions(suggestion_id) ON DELETE CASCADE
);

CREATE TABLE memory_embedding_generations (
    generation_id INTEGER PRIMARY KEY CHECK (generation_id > 0),
    profile_id TEXT NOT NULL CHECK (
        profile_id IN (
            'memory.titan-text-v2-512.v1',
            'memory.titan-text-v2-1024.v1'
        )
    ),
    model_id TEXT NOT NULL CHECK (length(trim(model_id)) > 0),
    dimensions INTEGER NOT NULL CHECK (dimensions > 0),
    normalized INTEGER NOT NULL CHECK (normalized IN (0, 1)),
    distance_metric TEXT NOT NULL CHECK (distance_metric = 'cosine'),
    created_at TEXT NOT NULL
, max_text_chars INTEGER NOT NULL DEFAULT 50000
    CHECK (max_text_chars > 0));

CREATE TABLE memory_embedding_user_generations (
    user_id TEXT NOT NULL,
    generation_id INTEGER NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('building', 'active')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    activated_at TEXT,
    PRIMARY KEY (user_id, generation_id),
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    FOREIGN KEY (generation_id)
        REFERENCES memory_embedding_generations(generation_id) ON DELETE RESTRICT,
    CHECK (
        (state = 'building' AND activated_at IS NULL)
        OR (state = 'active' AND activated_at IS NOT NULL)
    )
);

CREATE TABLE memory_embedding_work (
    user_id TEXT NOT NULL,
    generation_id INTEGER NOT NULL,
    fragment_id TEXT NOT NULL,
    chunk_index INTEGER NOT NULL CHECK (chunk_index >= 0),
    state TEXT NOT NULL CHECK (state IN ('pending', 'retry_wait', 'failed')),
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    next_attempt_at TEXT,
    last_error_code TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, generation_id, fragment_id, chunk_index),
    FOREIGN KEY (user_id, generation_id)
        REFERENCES memory_embedding_user_generations(user_id, generation_id)
        ON DELETE CASCADE,
    FOREIGN KEY (user_id, fragment_id)
        REFERENCES memory_fragments(user_id, fragment_id) ON DELETE CASCADE,
    CHECK (
        (state = 'pending' AND next_attempt_at IS NULL AND last_error_code IS NULL)
        OR (
            state = 'retry_wait'
            AND next_attempt_at IS NOT NULL
            AND length(trim(last_error_code)) > 0
        )
        OR (
            state = 'failed'
            AND next_attempt_at IS NULL
            AND length(trim(last_error_code)) > 0
        )
    )
);

CREATE TABLE memory_embedding_entries_g1 (
    embedding_id INTEGER PRIMARY KEY,
    user_id TEXT NOT NULL,
    generation_id INTEGER NOT NULL CHECK (generation_id = 1),
    fragment_id TEXT NOT NULL,
    chunk_index INTEGER NOT NULL CHECK (chunk_index >= 0),
    revision_id TEXT NOT NULL,
    fragment_content_sha256 TEXT NOT NULL
        CHECK (length(fragment_content_sha256) = 64),
    chunk_content_sha256 TEXT NOT NULL CHECK (length(chunk_content_sha256) = 64),
    created_at TEXT NOT NULL,
    UNIQUE (user_id, fragment_id, chunk_index),
    FOREIGN KEY (user_id, generation_id)
        REFERENCES memory_embedding_user_generations(user_id, generation_id)
        ON DELETE CASCADE,
    FOREIGN KEY (user_id, revision_id, fragment_id)
        REFERENCES memory_fragments(user_id, revision_id, fragment_id)
        ON DELETE CASCADE
);

CREATE VIRTUAL TABLE memory_embedding_vectors_g1 USING vec0(
    embedding_id INTEGER PRIMARY KEY,
    embedding FLOAT[512] distance_metric=cosine,
    user_id TEXT PARTITION KEY,
    revision_id TEXT
);

CREATE TABLE "memory_nodes" (
    user_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    source_type TEXT NOT NULL CHECK (source_type IN (
        'activity_log', 'activity_summary', 'suggestion', 'action',
        'action_file_read', 'agent_experience', 'short_term_insight',
        'long_term_insight', 'fact'
    )),
    source_record_id TEXT NOT NULL,
    lifecycle TEXT NOT NULL CHECK (
        lifecycle IN ('preparing', 'active', 'tombstoned')
    ),
    integrity TEXT NOT NULL CHECK (integrity IN ('healthy', 'corrupt')),
    current_revision_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, node_id),
    UNIQUE (user_id, source_type, source_record_id),
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id, node_id, current_revision_id)
        REFERENCES memory_revisions(user_id, node_id, revision_id)
        ON DELETE NO ACTION DEFERRABLE INITIALLY DEFERRED,
    CHECK (
        (lifecycle = 'preparing' AND current_revision_id IS NULL)
        OR
        (lifecycle IN ('active', 'tombstoned') AND current_revision_id IS NOT NULL)
    ),
    CHECK (lifecycle != 'preparing' OR integrity = 'healthy')
);

CREATE TABLE "memory_revision_intents" (
    user_id TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    base_revision_id TEXT,
    manifest_sha256 TEXT NOT NULL,
    artifact_root_path TEXT NOT NULL,
    intent_kind TEXT NOT NULL CHECK (intent_kind IN (
        'fact', 'long_term_insight', 'agent_experience',
        'fact_repair', 'long_term_insight_repair', 'agent_experience_repair'
    )),
    domain_payload_json TEXT NOT NULL CHECK (json_valid(domain_payload_json)),
    created_at TEXT NOT NULL,
    PRIMARY KEY (user_id, revision_id),
    UNIQUE (user_id, node_id),
    UNIQUE (user_id, artifact_root_path),
    FOREIGN KEY (user_id, node_id)
        REFERENCES memory_nodes(user_id, node_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id, node_id, base_revision_id)
        REFERENCES memory_revisions(user_id, node_id, revision_id)
        ON DELETE NO ACTION DEFERRABLE INITIALLY DEFERRED
);

CREATE TABLE "workspace_manifest_roots" (
    root_id TEXT PRIMARY KEY,
    manifest_id TEXT NOT NULL,
    source_type TEXT NOT NULL CHECK (
        source_type IN ('folder', 'scratch', 'agent_experience')
    ),
    source_id TEXT,
    display_name TEXT NOT NULL,
    canonical_real_path TEXT NOT NULL,
    real_path TEXT NOT NULL,
    can_read INTEGER NOT NULL CHECK (can_read IN (0, 1)),
    can_apply_patch INTEGER NOT NULL CHECK (can_apply_patch IN (0, 1)),
    can_process_read INTEGER NOT NULL CHECK (can_process_read IN (0, 1)),
    can_process_write INTEGER NOT NULL CHECK (can_process_write IN (0, 1)),
    created_at TEXT NOT NULL,
    FOREIGN KEY (manifest_id)
        REFERENCES workspace_manifests(manifest_id) ON DELETE CASCADE,
    CHECK (
        (source_type = 'folder' AND source_id IS NOT NULL AND trim(source_id) <> '')
        OR (source_type = 'scratch' AND source_id = manifest_id)
        OR (
            source_type = 'agent_experience'
            AND source_id IS NOT NULL
            AND trim(source_id) <> ''
        )
    ),
    UNIQUE (manifest_id, canonical_real_path)
);

CREATE TABLE "agent_insights" (
    insight_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    source_activity_summary_id TEXT,
    suggestion_id TEXT,
    action_id TEXT,
    insight_update_id TEXT,
    status TEXT NOT NULL CHECK (
        status IN ('processing', 'success', 'error', 'canceled', 'timeout')
    ),
    short_term_insight_data TEXT NOT NULL,
    facts TEXT NOT NULL,
    insight_profile_brief TEXT,
    thinking TEXT,
    error TEXT CHECK (error IS NULL OR json_valid(error)),
    prompt_text TEXT,
    response_text TEXT,
    prompt_name TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    long_term_insight_storage_path TEXT,
    long_term_insight_sha256 TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')), reconsideration_reason TEXT,
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    FOREIGN KEY (source_activity_summary_id)
        REFERENCES activity_summaries(summary_id) ON DELETE SET NULL,
    FOREIGN KEY (suggestion_id)
        REFERENCES agent_suggestions(suggestion_id) ON DELETE SET NULL,
    FOREIGN KEY (action_id) REFERENCES agent_actions(action_id) ON DELETE SET NULL
);

CREATE VIRTUAL TABLE memory_search_agent_insights_fts USING fts5(
    short_term_insight_data,
    content='agent_insights',
    content_rowid='rowid'
);

CREATE TABLE fact_activity_consumptions (
    user_id TEXT NOT NULL,
    activity_log_id TEXT NOT NULL,
    fact_run_id TEXT,
    consumed_at TEXT NOT NULL,
    PRIMARY KEY (user_id, activity_log_id),
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    FOREIGN KEY (activity_log_id) REFERENCES activity_logs(log_id) ON DELETE CASCADE,
    FOREIGN KEY (fact_run_id)
        REFERENCES agent_fact_structuring_runs(fact_run_id) ON DELETE SET NULL
);

CREATE TABLE "agent_actions" (
            action_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            suggestion_id TEXT UNIQUE,
            initial_user_message_id TEXT NOT NULL,
            status TEXT NOT NULL CHECK (
                status IN ('queued', 'processing', 'success', 'error', 'canceled')
            ),
            execution_target_json TEXT NOT NULL CHECK (json_valid(execution_target_json)),
            final_output TEXT NOT NULL,
            error TEXT CHECK (error IS NULL OR json_valid(error)),
            final_prompt_text TEXT,
            generation INTEGER NOT NULL DEFAULT 1 CHECK (generation >= 1),
            steps_budget INTEGER,
            llm_steps_budget INTEGER,
            tool_steps_budget INTEGER,
            token_budget INTEGER,
            total_steps INTEGER NOT NULL DEFAULT 0 CHECK (total_steps >= 0),
            total_llm_steps INTEGER NOT NULL DEFAULT 0 CHECK (total_llm_steps >= 0),
            total_tool_steps INTEGER NOT NULL DEFAULT 0 CHECK (total_tool_steps >= 0),
            total_prompt_tokens INTEGER NOT NULL DEFAULT 0 CHECK (total_prompt_tokens >= 0),
            total_completion_tokens INTEGER NOT NULL DEFAULT 0 CHECK (total_completion_tokens >= 0),
            total_tokens INTEGER NOT NULL DEFAULT 0 CHECK (total_tokens >= 0),
            prompt_name TEXT NOT NULL,
            prompt_version TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL, initial_approval_mode TEXT
    CHECK (initial_approval_mode IN ('prompt_each_time', 'always_allow')),
            UNIQUE (user_id, action_id),
            UNIQUE (user_id, initial_user_message_id),
            CHECK (LENGTH(TRIM(initial_user_message_id)) > 0),
            CHECK (token_budget IS NULL OR token_budget > 0),
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
            FOREIGN KEY (suggestion_id)
                REFERENCES agent_suggestions(suggestion_id) ON DELETE RESTRICT,
            FOREIGN KEY (user_id, suggestion_id)
                REFERENCES agent_suggestions(user_id, suggestion_id) ON DELETE RESTRICT
        );

CREATE TABLE "agent_suggestions" (
            suggestion_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            status TEXT NOT NULL CHECK (
                status IN ('processing', 'success', 'error', 'timeout', 'canceled')
            ),
            answer TEXT,
            thinking TEXT,
            error TEXT CHECK (error IS NULL OR json_valid(error)),
            prompt_text TEXT,
            response_text TEXT,
            prompt_name TEXT,
            prompt_version TEXT,
            has_suggestion INTEGER CHECK (
                has_suggestion IS NULL OR has_suggestion IN (0, 1)
            ),
            request_images_count INTEGER NOT NULL DEFAULT 0 CHECK (
                request_images_count >= 0
            ),
            used_images_count INTEGER NOT NULL DEFAULT 0 CHECK (
                used_images_count >= 0
            ),
            interaction_contract TEXT CHECK (
                interaction_contract IS NULL
                OR interaction_contract IN ('action_offer', 'message_only')
            ),
            user_reaction TEXT,
            accepted_at TEXT,
            rejected_at TEXT,
            action_status TEXT CHECK (
                action_status IS NULL
                OR action_status IN ('idle', 'processing', 'success', 'error', 'canceled')
            ),
            action_failure_code TEXT,
            action_failure_stage TEXT,
            action_failure_message_public TEXT,
            action_request_payload TEXT CHECK (
                action_request_payload IS NULL OR json_valid(action_request_payload)
            ),
            action_process_id TEXT,
            action_command_id TEXT,
            action_started_at TEXT,
            process_event_sequence INTEGER NOT NULL DEFAULT 0 CHECK (
                process_event_sequence >= 0
            ),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            suggestion_summary TEXT,
            target_context_json TEXT CHECK (
                target_context_json IS NULL OR json_valid(target_context_json)
            ),
            UNIQUE (user_id, suggestion_id),
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
        );

CREATE TABLE "agent_experience_extraction_runs" (
            user_id TEXT NOT NULL,
            job_id TEXT NOT NULL PRIMARY KEY,
            action_id TEXT NOT NULL,
            operation TEXT NOT NULL CHECK (
                operation IN ('no_change', 'upsert', 'supersede')
            ),
            experience_id TEXT,
            superseded_experience_id TEXT,
            revision_id TEXT,
            prompt_name TEXT NOT NULL CHECK (length(trim(prompt_name)) > 0),
            prompt_version TEXT NOT NULL CHECK (length(trim(prompt_version)) > 0),
            completed_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
            FOREIGN KEY (job_id) REFERENCES jobs(job_id) ON DELETE CASCADE,
            FOREIGN KEY (action_id) REFERENCES agent_actions(action_id) ON DELETE CASCADE,
            CHECK (
                (
                    operation = 'no_change'
                    AND experience_id IS NULL
                    AND superseded_experience_id IS NULL
                    AND revision_id IS NULL
                )
                OR (
                    operation = 'upsert'
                    AND experience_id IS NOT NULL
                    AND superseded_experience_id IS NULL
                    AND revision_id IS NOT NULL
                )
                OR (
                    operation = 'supersede'
                    AND experience_id IS NOT NULL
                    AND superseded_experience_id IS NOT NULL
                    AND experience_id <> superseded_experience_id
                    AND revision_id IS NOT NULL
                )
            )
        );

CREATE TABLE "agent_process_events" (
    event_id TEXT PRIMARY KEY,
    suggestion_id TEXT,
    user_id TEXT NOT NULL,
    action_id TEXT,
    sequence INTEGER NOT NULL CHECK (sequence > 0),
    event_name TEXT NOT NULL CHECK (
        event_name IN (
            'process_started', 'suggestion_chunk',
            'suggestion_reaction_committed', 'action_requested',
            'action_resume_requested', 'action_summary',
            'action_message_accepted', 'action_message_adopted',
            'completion_chunk', 'process_paused',
            'process_completed', 'error'
        )
    ),
    payload TEXT NOT NULL CHECK (json_valid(payload)),
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id, suggestion_id)
        REFERENCES agent_suggestions(user_id, suggestion_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id, action_id)
        REFERENCES agent_actions(user_id, action_id) ON DELETE CASCADE,
    UNIQUE (suggestion_id, sequence),
    CHECK (suggestion_id IS NOT NULL OR action_id IS NOT NULL),
    CHECK (
        event_name NOT IN ('action_message_accepted', 'action_message_adopted')
        OR (suggestion_id IS NULL AND action_id IS NOT NULL)
    )
);

CREATE TABLE action_subagent_resource_claims (
    claim_id TEXT PRIMARY KEY CHECK (LENGTH(TRIM(claim_id)) > 0),
    user_id TEXT NOT NULL,
    action_id TEXT NOT NULL,
    parent_process_id TEXT NOT NULL,
    child_process_id TEXT NOT NULL,
    resource_kind TEXT NOT NULL CHECK (
        resource_kind IN ('workspace_path', 'external_resource')
    ),
    root_identity TEXT NOT NULL CHECK (LENGTH(TRIM(root_identity)) > 0),
    normalized_key TEXT NOT NULL CHECK (LENGTH(TRIM(normalized_key)) > 0),
    acquired_at TEXT NOT NULL CHECK (LENGTH(TRIM(acquired_at)) > 0),
    released_at TEXT CHECK (
        released_at IS NULL OR LENGTH(TRIM(released_at)) > 0
    ),
    FOREIGN KEY (user_id, action_id)
        REFERENCES agent_actions(user_id, action_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id, action_id, parent_process_id)
        REFERENCES processes(user_id, action_id, process_id) ON DELETE NO ACTION,
    FOREIGN KEY (user_id, action_id, child_process_id)
        REFERENCES processes(user_id, action_id, process_id) ON DELETE NO ACTION
);

CREATE TABLE context_sources (
    user_id TEXT PRIMARY KEY REFERENCES users(user_id) ON DELETE CASCADE,
    state_json TEXT NOT NULL CHECK (json_valid(state_json))
);

CREATE TABLE context_source_receipts (
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    request_id TEXT NOT NULL,
    request_json TEXT NOT NULL CHECK (json_valid(request_json)),
    result_json TEXT NOT NULL CHECK (json_valid(result_json)),
    PRIMARY KEY (user_id, request_id)
);

CREATE TABLE context_streams (
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    binding_json TEXT NOT NULL CHECK (json_valid(binding_json)),
    cursor TEXT NOT NULL CHECK (length(cursor) > 0),
    PRIMARY KEY (user_id, binding_json),
    CHECK (json_extract(binding_json, '$.user_id') = user_id)
);

CREATE TABLE "memory_agent_triggers" (
    user_id TEXT NOT NULL,
    trigger_kind TEXT NOT NULL CHECK (trigger_kind IN (
        'insight_update_from_insight',
        'fact_from_24h_summary',
        'memory_from_short_insight',
        'memory_from_24h_summary',
        'memory_from_action_terminal'
    )),
    source_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN (
        'pending', 'dispatched', 'skipped', 'blocked'
    )),
    dispatched_job_id TEXT,
    outcome_code TEXT,
    created_at TEXT NOT NULL,
    handled_at TEXT,
    action_id TEXT,
    action_completed_at TEXT,
    source_action_revision_id TEXT,
    turn_start_step_number INTEGER,
    turn_end_step_number INTEGER,
    action_prompt_name TEXT,
    action_prompt_version TEXT,
    suggestion_id TEXT,
    PRIMARY KEY (user_id, trigger_kind, source_id),
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    FOREIGN KEY (dispatched_job_id) REFERENCES jobs(job_id),
    CHECK (
        (status = 'pending'
            AND dispatched_job_id IS NULL
            AND outcome_code IS NULL
            AND handled_at IS NULL)
        OR
        (status = 'dispatched'
            AND dispatched_job_id IS NOT NULL
            AND outcome_code = 'JOB_ENQUEUED'
            AND handled_at IS NOT NULL)
        OR
        (status IN ('skipped', 'blocked')
            AND dispatched_job_id IS NULL
            AND outcome_code IS NOT NULL
            AND handled_at IS NOT NULL)
    ),
    CHECK (
        CASE WHEN trigger_kind = 'memory_from_action_terminal' THEN
            action_id IS NOT NULL
            AND action_completed_at IS NOT NULL
            AND turn_start_step_number IS NOT NULL
            AND turn_end_step_number IS NOT NULL
            AND turn_start_step_number >= 1
            AND turn_end_step_number >= turn_start_step_number
            AND action_prompt_name IS NOT NULL
            AND action_prompt_version IS NOT NULL
        ELSE
            action_id IS NULL
            AND action_completed_at IS NULL
            AND source_action_revision_id IS NULL
            AND turn_start_step_number IS NULL
            AND turn_end_step_number IS NULL
            AND action_prompt_name IS NULL
            AND action_prompt_version IS NULL
            AND suggestion_id IS NULL
        END
    )
);

CREATE TABLE "processes" (
    process_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (
        kind IN (
            'suggestion', 'suggestion_critic', 'action', 'action_subagent',
            'insight', 'fact', 'activity_description', 'activity_summary',
            'post_action_pipeline', 'agent_experience', 'memory'
        )
    ),
    status TEXT NOT NULL CHECK (
        status IN (
            'enqueued', 'running', 'paused', 'completed', 'failed',
            'canceled', 'success', 'error', 'abandoned'
        )
    ),
    suggestion_id TEXT,
    action_id TEXT,
    started_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT,
    heartbeat_at TEXT NOT NULL,
    terminal_event_id TEXT,
    acknowledged_at TEXT,
    current_job_id TEXT,
    next_event_seq INTEGER NOT NULL CHECK (next_event_seq >= 1),
    parent_process_id TEXT,
    result_collected_at TEXT,
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id, action_id, parent_process_id)
        REFERENCES "processes"(user_id, action_id, process_id)
        ON DELETE NO ACTION,
    CHECK (
        (kind = 'action_subagent' AND action_id IS NOT NULL
            AND parent_process_id IS NOT NULL)
        OR
        (kind <> 'action_subagent' AND parent_process_id IS NULL
            AND result_collected_at IS NULL)
    ),
    CHECK (
        result_collected_at IS NULL
        OR status NOT IN ('enqueued', 'running', 'paused')
    )
);

CREATE TABLE action_approval_modes (
    action_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    approval_mode TEXT NOT NULL CHECK (
        approval_mode IN ('prompt_each_time', 'always_allow')
    ),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    FOREIGN KEY (action_id) REFERENCES agent_actions(action_id) ON DELETE CASCADE
);

CREATE TABLE "agent_action_steps" (
    step_id TEXT PRIMARY KEY,
    action_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    parent_step_id TEXT,
    step_number INTEGER CHECK (step_number IS NULL OR step_number >= 1),
    local_step_number INTEGER,
    short_step_id TEXT,
    step_type TEXT NOT NULL CHECK (
        step_type IN ('user_request', 'assistant_message', 'llm_output', 'tool_execution')),
    step_name TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN ('queued', 'processing', 'success', 'error', 'timeout')),
    goal_handle TEXT,
    retry_count INTEGER NOT NULL DEFAULT 0 CHECK (retry_count >= 0),
    started_at TEXT,
    completed_at TEXT,
    execution_time_ms INTEGER CHECK (execution_time_ms IS NULL OR execution_time_ms >= 0),
    prompt_tokens INTEGER NOT NULL DEFAULT 0 CHECK (prompt_tokens >= 0),
    completion_tokens INTEGER NOT NULL DEFAULT 0 CHECK (completion_tokens >= 0),
    user_request_text TEXT,
    user_message_id TEXT,
    user_message_json TEXT CHECK (
        user_message_json IS NULL OR json_valid(user_message_json)),
    thinking TEXT,
    llm_prompt_text TEXT,
    llm_response_text TEXT,
    tool_args TEXT CHECK (tool_args IS NULL OR json_valid(tool_args)),
    tool_output TEXT CHECK (tool_output IS NULL OR json_valid(tool_output)),
    runtime_state_checkpoint TEXT CHECK (
        runtime_state_checkpoint IS NULL OR json_valid(runtime_state_checkpoint)),
    runtime_state_checkpoint_version INTEGER CHECK (
        runtime_state_checkpoint_version IS NULL OR runtime_state_checkpoint_version >= 1),
    error TEXT CHECK (error IS NULL OR json_valid(error)),
    created_at TEXT NOT NULL,
    accepted_sequence INTEGER,
    adoption_canceled_at TEXT,
    expected_process_id TEXT,
    adopted_process_id TEXT,
    source_suggestion_id TEXT,
    FOREIGN KEY (action_id) REFERENCES agent_actions(action_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    FOREIGN KEY (parent_step_id) REFERENCES "agent_action_steps"(step_id) ON DELETE SET NULL,
    FOREIGN KEY (user_id, action_id, expected_process_id) REFERENCES processes(user_id, action_id, process_id) ON DELETE RESTRICT,
    FOREIGN KEY (user_id, action_id, adopted_process_id) REFERENCES processes(user_id, action_id, process_id) ON DELETE RESTRICT,
    CHECK (local_step_number IS NULL OR local_step_number > 0),
    CHECK ((short_step_id IS NULL AND local_step_number IS NULL)
        OR (short_step_id IS NOT NULL AND local_step_number IS NOT NULL)),
    CHECK (short_step_id IS NULL OR LENGTH(short_step_id) <= 128),
    CHECK (step_type = 'user_request' OR step_number IS NOT NULL),
    CHECK (
        step_type <> 'user_request'
        OR (
            goal_handle = 'S'
            AND (
                (step_number IS NULL AND local_step_number IS NULL AND short_step_id IS NULL)
                OR (
                    step_number IS NOT NULL
                    AND local_step_number IS NOT NULL
                    AND short_step_id = 'S-' || local_step_number || '-USER'
                )
            )
        )
    ),
    CHECK (
        (
            step_type = 'user_request'
            AND user_request_text IS NOT NULL
            AND LENGTH(TRIM(user_request_text)) > 0
            AND thinking IS NULL
            AND llm_prompt_text IS NULL
            AND llm_response_text IS NULL
            AND tool_args IS NULL
            AND tool_output IS NULL
        )
        OR (step_type IN ('assistant_message', 'llm_output', 'tool_execution') AND user_request_text IS NULL)
    ),
    CHECK (
        (user_message_id IS NULL AND user_message_json IS NULL)
        OR (
            step_type = 'user_request'
            AND user_message_id IS NOT NULL
            AND LENGTH(TRIM(user_message_id)) > 0
            AND user_message_json IS NOT NULL
        )
    ),
    CHECK (
        (runtime_state_checkpoint IS NULL AND runtime_state_checkpoint_version IS NULL)
        OR (
            runtime_state_checkpoint IS NOT NULL
            AND runtime_state_checkpoint_version IS NOT NULL
        )
    ),
    CHECK (
        accepted_sequence IS NULL
        OR (
            step_type = 'user_request'
            AND accepted_sequence > 0
            AND typeof(accepted_sequence) = 'integer'
        )
    ),
    CHECK (
        step_type IN ('user_request', 'assistant_message')
        OR (
            adoption_canceled_at IS NULL
            AND expected_process_id IS NULL
            AND adopted_process_id IS NULL
        )
    ),
    CHECK (
        step_type <> 'user_request'
        OR (
            accepted_sequence IS NOT NULL
            AND (
                (
                    step_number IS NOT NULL
                    AND local_step_number IS NOT NULL
                    AND short_step_id IS NOT NULL
                    AND adoption_canceled_at IS NULL
                    AND adopted_process_id IS NOT NULL
                )
                OR (
                    step_number IS NULL
                    AND local_step_number IS NULL
                    AND short_step_id IS NULL
                    AND adoption_canceled_at IS NULL
                    AND expected_process_id IS NOT NULL
                    AND adopted_process_id IS NULL
                )
                OR (
                    step_number IS NULL
                    AND local_step_number IS NULL
                    AND short_step_id IS NULL
                    AND adoption_canceled_at IS NOT NULL
                    AND expected_process_id IS NOT NULL
                    AND adopted_process_id IS NULL
                )
            )
        )
    ),
    CHECK (source_suggestion_id IS NULL OR (
        step_type = 'assistant_message' AND LENGTH(TRIM(source_suggestion_id)) > 0
    )),
    CHECK (step_type <> 'assistant_message' OR (
        goal_handle = 'S' AND status = 'success'
        AND local_step_number IS NOT NULL
        AND short_step_id = 'S-' || local_step_number || '-ASSISTANT'
        AND llm_response_text IS NOT NULL AND LENGTH(TRIM(llm_response_text)) > 0
        AND thinking IS NULL AND llm_prompt_text IS NULL
        AND tool_args IS NULL AND tool_output IS NULL
        AND adopted_process_id IS NOT NULL
        AND expected_process_id IS NULL AND adoption_canceled_at IS NULL
        AND started_at IS NOT NULL AND completed_at IS NOT NULL
    ))
);

CREATE TABLE command_network_preferences (
    user_id TEXT PRIMARY KEY REFERENCES users(user_id) ON DELETE CASCADE,
    command_network_enabled INTEGER NOT NULL CHECK (
        typeof(command_network_enabled) = 'integer'
        AND command_network_enabled IN (0, 1)
    ),
    updated_at TEXT NOT NULL
);

CREATE TABLE command_workspace_write_grants (
    invocation_id TEXT NOT NULL REFERENCES tool_invocations(invocation_id) ON DELETE CASCADE,
    actor_process_id TEXT NOT NULL REFERENCES processes(process_id) ON DELETE NO ACTION,
    normalized_key TEXT NOT NULL CHECK (LENGTH(TRIM(normalized_key)) > 0),
    PRIMARY KEY (invocation_id, normalized_key)
);

CREATE INDEX idx_agent_facts_user_created
ON agent_facts(user_id, created_at DESC);

CREATE INDEX idx_memory_artifacts_user_source_updated
ON memory_artifacts(user_id, source_type, logical_updated_at DESC);

CREATE INDEX idx_memory_artifact_blocks_file_block
ON memory_artifact_blocks(file_id, block_index ASC);

CREATE INDEX idx_scheduler_job_runs_job_window ON scheduler_job_runs(job_name, logical_window_start DESC);

CREATE INDEX idx_import_runs_user_started ON import_runs(user_id, started_at DESC);

CREATE INDEX idx_runtime_lock_resources_status_created ON runtime_lock_resources(status, created_at ASC);

CREATE INDEX idx_runtime_lock_events_resource_created ON runtime_lock_events(resource_id, created_at ASC);

CREATE INDEX idx_agent_suggestion_critics_suggestion ON agent_suggestion_critics(suggestion_id);

CREATE INDEX idx_agent_suggestion_critics_user_created ON agent_suggestion_critics(user_id, created_at DESC);

CREATE INDEX idx_memory_record_references_user_owner
ON memory_record_references(user_id, owner_memory_key, anchor_order ASC);

CREATE INDEX idx_memory_record_references_user_target
ON memory_record_references(user_id, target_memory_key, updated_at DESC);

CREATE UNIQUE INDEX idx_scheduler_job_runs_unique_window
ON scheduler_job_runs(job_name, logical_window_start);

CREATE INDEX idx_agent_suggestion_history_user_created
        ON agent_suggestion_history(user_id, suggestion_created_at DESC)
        ;

CREATE INDEX idx_agent_suggestion_history_visible
        ON agent_suggestion_history(user_id, has_suggestion, suggestion_created_at DESC)
        ;

CREATE INDEX idx_process_events_process_created ON process_events(process_id, created_at ASC);

CREATE INDEX idx_process_events_name_created ON process_events(event_name, created_at DESC);

CREATE INDEX idx_jobs_status_schedule ON jobs(status, scheduled_at ASC);

CREATE INDEX idx_jobs_type_status_schedule ON jobs(job_type, status, scheduled_at ASC);

CREATE INDEX idx_jobs_process_id ON jobs(process_id);

CREATE INDEX idx_jobs_retry
        ON jobs(status, next_retry_at ASC) WHERE status = 'retryable_error'
        ;

CREATE INDEX idx_jobs_type_logical_key ON jobs(job_type, logical_key);

CREATE INDEX idx_job_attempts_job ON job_attempts(job_id, attempt_number ASC);

CREATE INDEX idx_approval_preferences_user_scope
ON approval_preferences(user_id, scope_type, scope_ref, updated_at DESC);

CREATE INDEX idx_capability_grants_user_capability
ON capability_grants(user_id, capability, granted_at DESC);

CREATE INDEX idx_workspace_manifests_execution_session ON workspace_manifests(execution_session_id);

CREATE INDEX idx_tool_invocations_action_started ON tool_invocations(action_id, started_at ASC);

CREATE INDEX idx_tool_invocations_step ON tool_invocations(step_id);

CREATE INDEX idx_tool_invocations_tool_request ON tool_invocations(tool_request_id);

CREATE INDEX idx_tool_outputs_invocation_created ON tool_outputs(invocation_id, created_at ASC);

CREATE INDEX idx_tool_runtime_resources_action_status ON tool_runtime_resources(action_id, status, created_at ASC);

CREATE INDEX idx_tool_runtime_resources_invocation_status ON tool_runtime_resources(tool_invocation_id, status, created_at ASC);

CREATE INDEX idx_tool_runtime_resources_status_created ON tool_runtime_resources(status, created_at ASC);

CREATE INDEX idx_tool_runtime_resource_events_invocation_created ON tool_runtime_resource_events(tool_invocation_id, created_at ASC);

CREATE INDEX idx_tool_runtime_resource_events_resource_created ON tool_runtime_resource_events(resource_id, created_at ASC);

CREATE INDEX idx_agent_insight_update_runs_user_updated
ON agent_insight_update_runs(user_id, updated_at DESC);

CREATE INDEX idx_agent_insight_update_runs_insight_updated
ON agent_insight_update_runs(insight_id, updated_at DESC);

CREATE INDEX idx_agent_insight_update_run_steps_run
ON agent_insight_update_run_steps(insight_update_id, step_number);

CREATE INDEX idx_agent_fact_structuring_runs_user_updated
ON agent_fact_structuring_runs(user_id, updated_at DESC);

CREATE INDEX idx_agent_fact_structuring_runs_fact_updated
ON agent_fact_structuring_runs(fact_id, updated_at DESC);

CREATE INDEX idx_agent_fact_structuring_run_steps_run
ON agent_fact_structuring_run_steps(fact_run_id, step_number);

CREATE INDEX idx_workspace_folders_user_status
ON workspace_folders(user_id, status, display_name ASC);

CREATE INDEX idx_file_references_action_created
ON file_references(action_id, created_at ASC);

CREATE INDEX idx_file_references_manifest
ON file_references(manifest_id);

CREATE INDEX idx_file_references_tool_invocation
ON file_references(tool_invocation_id);

CREATE INDEX idx_activity_logs_user_period
ON activity_logs(user_id, period_start DESC);

CREATE INDEX idx_activity_summaries_user_period
ON activity_summaries(user_id, summary_type, period_start DESC);

CREATE INDEX idx_approval_sessions_action_status
ON approval_sessions(action_id, status, requested_at DESC);

CREATE INDEX idx_approval_sessions_tool_invocation_status
ON approval_sessions(tool_invocation_id, status, requested_at DESC);

CREATE INDEX idx_approval_sessions_user_tool_request_status
ON approval_sessions(user_id, tool_request_id, status, requested_at DESC);

CREATE INDEX idx_command_invocation_audits_outcome_created
ON command_invocation_audits(terminal_outcome, created_at DESC);

CREATE INDEX idx_command_invocation_audits_exec_kind_created
ON command_invocation_audits(execution_kind, created_at DESC);

CREATE INDEX idx_memory_links_target
    ON memory_links(user_id, target_fragment_id);

CREATE INDEX idx_memory_fragments_revision
    ON memory_fragments(user_id, revision_id, source_path, block_index);

CREATE UNIQUE INDEX idx_one_user_erasure
    ON memory_artifact_deletions(user_id) WHERE reason = 'user_erasure';

CREATE INDEX idx_memory_repair_queue_due
    ON memory_repair_queue(state, next_attempt_at, created_at);

CREATE INDEX idx_workspace_projects_user_status_order
ON workspace_projects(
    user_id,
    status,
    sort_order ASC,
    display_name ASC,
    project_id ASC
);

CREATE UNIQUE INDEX idx_memory_embedding_user_generation_active
    ON memory_embedding_user_generations(user_id)
    WHERE state = 'active';

CREATE UNIQUE INDEX idx_memory_embedding_user_generation_building
    ON memory_embedding_user_generations(user_id)
    WHERE state = 'building';

CREATE INDEX idx_memory_embedding_work_due
    ON memory_embedding_work(
        user_id, state, next_attempt_at, created_at, generation_id,
        fragment_id, chunk_index
    );

CREATE INDEX idx_memory_nodes_current_revision
    ON memory_nodes(user_id, current_revision_id);

CREATE INDEX idx_memory_nodes_lifecycle
    ON memory_nodes(user_id, lifecycle, integrity, updated_at);

CREATE INDEX idx_memory_nodes_record_exact
    ON memory_nodes(user_id, source_record_id);

CREATE INDEX idx_workspace_manifest_roots_source
    ON workspace_manifest_roots(source_type, source_id);

CREATE INDEX idx_agent_insights_user_created
ON agent_insights(user_id, created_at DESC);

CREATE UNIQUE INDEX idx_agent_insights_user_source_activity_summary
ON agent_insights(user_id, source_activity_summary_id)
WHERE source_activity_summary_id IS NOT NULL AND status = 'success';

CREATE INDEX idx_activity_logs_fact_pending
ON activity_logs(user_id, status, created_at, log_id);

CREATE INDEX idx_agent_suggestions_status_updated
        ON agent_suggestions(status, updated_at DESC);

CREATE INDEX idx_agent_suggestions_user_created
        ON agent_suggestions(user_id, created_at DESC);

CREATE UNIQUE INDEX uq_jobs_active_action
           ON jobs(logical_key)
           WHERE job_type = 'execute_action' AND logical_key IS NOT NULL
             AND status IN ('queued', 'running', 'paused', 'retryable_error');

CREATE INDEX idx_agent_process_events_suggestion_sequence
ON agent_process_events(suggestion_id, sequence ASC);

CREATE INDEX idx_agent_process_events_user_created
ON agent_process_events(user_id, created_at DESC);

CREATE UNIQUE INDEX uq_agent_process_events_action_sequence
ON agent_process_events(action_id, sequence)
WHERE action_id IS NOT NULL;

CREATE INDEX idx_jobs_user_queued_schedule_type
ON jobs(user_id, scheduled_at ASC, job_type)
WHERE status = 'queued';

CREATE INDEX idx_agent_actions_user_history_recency
ON agent_actions(user_id, updated_at DESC, action_id);

CREATE INDEX idx_agent_suggestions_user_history_recency
ON agent_suggestions(user_id, updated_at DESC, suggestion_id);

CREATE INDEX idx_action_subagent_claims_child
ON action_subagent_resource_claims(child_process_id);

CREATE INDEX idx_action_subagent_claims_parent
ON action_subagent_resource_claims(user_id, action_id, parent_process_id);

CREATE INDEX idx_action_subagent_claims_parent_active
ON action_subagent_resource_claims(
    user_id, action_id, parent_process_id,
    resource_kind, root_identity, normalized_key
)
WHERE released_at IS NULL;

CREATE INDEX idx_memory_agent_triggers_pending
ON memory_agent_triggers(user_id, status, created_at, source_id);

CREATE INDEX idx_processes_user_updated
    ON processes(user_id, updated_at DESC);

CREATE INDEX idx_processes_kind_status
    ON processes(kind, status);

CREATE UNIQUE INDEX idx_processes_terminal_event_id
    ON processes(terminal_event_id) WHERE terminal_event_id IS NOT NULL;

CREATE UNIQUE INDEX uq_processes_user_action_process
    ON processes(user_id, action_id, process_id);

CREATE UNIQUE INDEX uq_processes_active_action
    ON processes(action_id)
    WHERE kind = 'action' AND action_id IS NOT NULL
      AND status IN ('enqueued', 'running', 'paused');

CREATE UNIQUE INDEX uq_agent_action_steps_assistant_ref
    ON agent_action_steps(action_id, short_step_id)
    WHERE step_type = 'assistant_message';

CREATE INDEX idx_agent_action_steps_action_created ON agent_action_steps(action_id, created_at ASC);

CREATE INDEX idx_agent_action_steps_adopted_process
ON agent_action_steps(
    user_id,
    action_id,
    adopted_process_id,
    step_number ASC,
    step_id ASC
)
WHERE adopted_process_id IS NOT NULL;

CREATE INDEX idx_agent_action_steps_adopted_user_timeline
ON agent_action_steps(
    user_id,
    action_id,
    step_number DESC,
    step_id DESC,
    adopted_process_id
)
WHERE step_number IS NOT NULL
  AND step_type = 'user_request'
  AND status = 'success'
  AND adopted_process_id IS NOT NULL;

CREATE INDEX idx_agent_action_steps_expected_process
           ON agent_action_steps(user_id, action_id, expected_process_id)
           WHERE expected_process_id IS NOT NULL;

CREATE INDEX idx_agent_action_steps_goal_handle ON agent_action_steps(goal_handle);

CREATE INDEX idx_agent_action_steps_short_step_id_resolution
           ON agent_action_steps(action_id, short_step_id, completed_at DESC,
                                 created_at DESC, step_id DESC);

CREATE INDEX idx_agent_action_steps_unadopted_user_sequence
ON agent_action_steps(
    user_id,
    action_id,
    accepted_sequence DESC,
    step_id DESC
)
WHERE step_type = 'user_request'
  AND step_number IS NULL
  AND adopted_process_id IS NULL
  AND accepted_sequence IS NOT NULL;

CREATE UNIQUE INDEX uq_agent_action_steps_action_accepted_sequence
           ON agent_action_steps(action_id, accepted_sequence)
           WHERE accepted_sequence IS NOT NULL;

CREATE UNIQUE INDEX uq_agent_action_steps_user_message
           ON agent_action_steps(user_id, user_message_id)
           WHERE user_message_id IS NOT NULL;

CREATE INDEX idx_agent_action_steps_action_timeline
ON agent_action_steps(action_id, step_number DESC, step_id DESC)
WHERE step_number IS NOT NULL
  AND step_type IN ('user_request', 'assistant_message', 'tool_execution');

CREATE UNIQUE INDEX uq_agent_action_steps_reply_source
ON agent_action_steps(user_id, source_suggestion_id)
WHERE source_suggestion_id IS NOT NULL;

CREATE TRIGGER reject_message_only_history_action_lane_insert
BEFORE INSERT ON agent_suggestion_history
WHEN NEW.interaction_contract = 'message_only'
 AND (
     NEW.user_reaction IS NOT NULL
     OR NEW.accepted_at IS NOT NULL
     OR NEW.rejected_at IS NOT NULL
     OR NEW.action_status IS NOT NULL
     OR NEW.action_failure_code IS NOT NULL
     OR NEW.action_failure_stage IS NOT NULL
     OR NEW.action_failure_message_public IS NOT NULL
     OR NEW.action_request_payload_present != 0
     OR NEW.action_id IS NOT NULL
     OR NEW.action_created_at IS NOT NULL
     OR NEW.action_updated_at IS NOT NULL
     OR NEW.final_output IS NOT NULL
 )
BEGIN
    SELECT RAISE(ABORT, 'message_only history rows must not carry action lane state');
END;

CREATE TRIGGER reject_message_only_history_action_lane_update
BEFORE UPDATE ON agent_suggestion_history
WHEN NEW.interaction_contract = 'message_only'
 AND (
     NEW.user_reaction IS NOT NULL
     OR NEW.accepted_at IS NOT NULL
     OR NEW.rejected_at IS NOT NULL
     OR NEW.action_status IS NOT NULL
     OR NEW.action_failure_code IS NOT NULL
     OR NEW.action_failure_stage IS NOT NULL
     OR NEW.action_failure_message_public IS NOT NULL
     OR NEW.action_request_payload_present != 0
     OR NEW.action_id IS NOT NULL
     OR NEW.action_created_at IS NOT NULL
     OR NEW.action_updated_at IS NOT NULL
     OR NEW.final_output IS NOT NULL
 )
BEGIN
    SELECT RAISE(ABORT, 'message_only history rows must not carry action lane state');
END;

CREATE TRIGGER reject_tool_runtime_resource_socket_insert
BEFORE INSERT ON tool_runtime_resources
FOR EACH ROW
WHEN NEW.resource_kind = 'socket'
BEGIN
    SELECT RAISE(ABORT, 'socket resources are outside the current local runtime transport scope');
END;

CREATE TRIGGER reject_tool_runtime_resource_socket_update
BEFORE UPDATE OF resource_kind ON tool_runtime_resources
FOR EACH ROW
WHEN NEW.resource_kind = 'socket'
BEGIN
    SELECT RAISE(ABORT, 'socket resources are outside the current local runtime transport scope');
END;

CREATE TRIGGER trg_memory_search_activity_logs_ai
AFTER INSERT ON activity_logs BEGIN
    INSERT INTO memory_search_activity_logs_fts(rowid, description)
    VALUES (new.rowid, new.description);
END;

CREATE TRIGGER trg_memory_search_activity_logs_ad
AFTER DELETE ON activity_logs BEGIN
    INSERT INTO memory_search_activity_logs_fts(
        memory_search_activity_logs_fts,
        rowid,
        description
    ) VALUES('delete', old.rowid, old.description);
END;

CREATE TRIGGER trg_memory_search_activity_logs_au
AFTER UPDATE ON activity_logs BEGIN
    INSERT INTO memory_search_activity_logs_fts(
        memory_search_activity_logs_fts,
        rowid,
        description
    ) VALUES('delete', old.rowid, old.description);
    INSERT INTO memory_search_activity_logs_fts(rowid, description)
    VALUES (new.rowid, new.description);
END;

CREATE TRIGGER trg_memory_search_activity_summaries_ai
AFTER INSERT ON activity_summaries BEGIN
    INSERT INTO memory_search_activity_summaries_fts(rowid, summary)
    VALUES (new.rowid, new.summary);
END;

CREATE TRIGGER trg_memory_search_activity_summaries_ad
AFTER DELETE ON activity_summaries BEGIN
    INSERT INTO memory_search_activity_summaries_fts(
        memory_search_activity_summaries_fts,
        rowid,
        summary
    ) VALUES('delete', old.rowid, old.summary);
END;

CREATE TRIGGER trg_memory_search_activity_summaries_au
AFTER UPDATE ON activity_summaries BEGIN
    INSERT INTO memory_search_activity_summaries_fts(
        memory_search_activity_summaries_fts,
        rowid,
        summary
    ) VALUES('delete', old.rowid, old.summary);
    INSERT INTO memory_search_activity_summaries_fts(rowid, summary)
    VALUES (new.rowid, new.summary);
END;

CREATE TRIGGER memory_fragments_fts_ai AFTER INSERT ON memory_fragments BEGIN
    INSERT INTO memory_fragments_fts(rowid, content_text)
    VALUES (new.rowid, new.content_text);
END;

CREATE TRIGGER memory_fragments_fts_ad AFTER DELETE ON memory_fragments BEGIN
    INSERT INTO memory_fragments_fts(memory_fragments_fts, rowid, content_text)
    VALUES ('delete', old.rowid, old.content_text);
END;

CREATE TRIGGER memory_embedding_entries_g1_ad
AFTER DELETE ON memory_embedding_entries_g1
BEGIN
    DELETE FROM memory_embedding_vectors_g1
    WHERE embedding_id = old.embedding_id;
END;

CREATE TRIGGER trg_memory_search_agent_insights_ai
AFTER INSERT ON agent_insights BEGIN
    INSERT INTO memory_search_agent_insights_fts(rowid, short_term_insight_data)
    VALUES (new.rowid, new.short_term_insight_data);
END;

CREATE TRIGGER trg_memory_search_agent_insights_ad
AFTER DELETE ON agent_insights BEGIN
    INSERT INTO memory_search_agent_insights_fts(
        memory_search_agent_insights_fts,
        rowid,
        short_term_insight_data
    ) VALUES('delete', old.rowid, old.short_term_insight_data);
END;

CREATE TRIGGER trg_memory_search_agent_insights_au
AFTER UPDATE ON agent_insights BEGIN
    INSERT INTO memory_search_agent_insights_fts(
        memory_search_agent_insights_fts,
        rowid,
        short_term_insight_data
    ) VALUES('delete', old.rowid, old.short_term_insight_data);
    INSERT INTO memory_search_agent_insights_fts(rowid, short_term_insight_data)
    VALUES (new.rowid, new.short_term_insight_data);
END;

CREATE TRIGGER trg_memory_search_agent_suggestions_ad
AFTER DELETE ON agent_suggestions BEGIN
    INSERT INTO memory_search_agent_suggestions_fts(
        memory_search_agent_suggestions_fts,
        rowid,
        answer
    ) VALUES('delete', old.rowid, old.answer);
END;

CREATE TRIGGER trg_memory_search_agent_suggestions_ai
AFTER INSERT ON agent_suggestions BEGIN
    INSERT INTO memory_search_agent_suggestions_fts(rowid, answer)
    VALUES (new.rowid, new.answer);
END;

CREATE TRIGGER trg_memory_search_agent_suggestions_au
AFTER UPDATE ON agent_suggestions BEGIN
    INSERT INTO memory_search_agent_suggestions_fts(
        memory_search_agent_suggestions_fts,
        rowid,
        answer
    ) VALUES('delete', old.rowid, old.answer);
    INSERT INTO memory_search_agent_suggestions_fts(rowid, answer)
    VALUES (new.rowid, new.answer);
END;

CREATE TRIGGER reject_message_only_action_lane_insert
            BEFORE INSERT ON agent_suggestions
            WHEN NEW.interaction_contract = 'message_only'
             AND (
        NEW.user_reaction IS NOT NULL
        OR NEW.accepted_at IS NOT NULL
        OR NEW.rejected_at IS NOT NULL
        OR NEW.action_status IS NOT NULL
        OR NEW.action_failure_code IS NOT NULL
        OR NEW.action_failure_stage IS NOT NULL
        OR NEW.action_failure_message_public IS NOT NULL
        OR NEW.action_request_payload IS NOT NULL
        OR NEW.action_process_id IS NOT NULL
        OR NEW.action_command_id IS NOT NULL
        OR NEW.action_started_at IS NOT NULL
    )
            BEGIN
                SELECT RAISE(
                    ABORT,
                    'message_only suggestions must not carry action lane state'
                );
            END;

CREATE TRIGGER reject_message_only_action_lane_update
            BEFORE UPDATE ON agent_suggestions
            WHEN NEW.interaction_contract = 'message_only'
             AND (
        NEW.user_reaction IS NOT NULL
        OR NEW.accepted_at IS NOT NULL
        OR NEW.rejected_at IS NOT NULL
        OR NEW.action_status IS NOT NULL
        OR NEW.action_failure_code IS NOT NULL
        OR NEW.action_failure_stage IS NOT NULL
        OR NEW.action_failure_message_public IS NOT NULL
        OR NEW.action_request_payload IS NOT NULL
        OR NEW.action_process_id IS NOT NULL
        OR NEW.action_command_id IS NOT NULL
        OR NEW.action_started_at IS NOT NULL
    )
            BEGIN
                SELECT RAISE(
                    ABORT,
                    'message_only suggestions must not carry action lane state'
                );
            END;

CREATE TRIGGER reject_message_only_agent_action_insert
BEFORE INSERT ON agent_actions
WHEN EXISTS (
    SELECT 1
    FROM agent_suggestions AS s
    WHERE s.suggestion_id = NEW.suggestion_id
      AND s.interaction_contract = 'message_only'
)
BEGIN
    SELECT RAISE(ABORT, 'message_only suggestions must not own action rows');
END;

CREATE TRIGGER reject_message_only_agent_action_update
BEFORE UPDATE ON agent_actions
WHEN EXISTS (
    SELECT 1
    FROM agent_suggestions AS s
    WHERE s.suggestion_id = NEW.suggestion_id
      AND s.interaction_contract = 'message_only'
)
BEGIN
    SELECT RAISE(ABORT, 'message_only suggestions must not own action rows');
END;

CREATE TRIGGER trg_memory_search_agent_actions_ad
AFTER DELETE ON agent_actions BEGIN
    INSERT INTO memory_search_agent_actions_fts(
        memory_search_agent_actions_fts,
        rowid,
        final_output
    ) VALUES('delete', old.rowid, old.final_output);
END;

CREATE TRIGGER trg_memory_search_agent_actions_ai
AFTER INSERT ON agent_actions BEGIN
    INSERT INTO memory_search_agent_actions_fts(rowid, final_output)
    VALUES (new.rowid, new.final_output);
END;

CREATE TRIGGER trg_memory_search_agent_actions_au
AFTER UPDATE ON agent_actions BEGIN
    INSERT INTO memory_search_agent_actions_fts(
        memory_search_agent_actions_fts,
        rowid,
        final_output
    ) VALUES('delete', old.rowid, old.final_output);
    INSERT INTO memory_search_agent_actions_fts(rowid, final_output)
    VALUES (new.rowid, new.final_output);
END;

CREATE TRIGGER memory_fragments_embedding_work_ai
AFTER INSERT ON memory_fragments
WHEN new.block_kind NOT IN ('record_root', 'document_root')
BEGIN
    INSERT INTO memory_embedding_work(
        user_id, generation_id, fragment_id, chunk_index, state, attempt_count,
        next_attempt_at, last_error_code, created_at, updated_at
    )
    SELECT new.user_id, scopes.generation_id, new.fragment_id,
           chunks.chunk_index, 'pending', 0,
           NULL, NULL,
           strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
           strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
    FROM memory_embedding_user_generations AS scopes
    JOIN (
        WITH RECURSIVE chunk_indices(
            generation_id, chunk_index, max_text_chars
        ) AS (
            SELECT generation_id, 0, max_text_chars
            FROM memory_embedding_generations
            WHERE length(new.content_text) > 0
            UNION ALL
            SELECT generation_id, chunk_index + 1, max_text_chars
            FROM chunk_indices
            WHERE (chunk_index + 1) * max_text_chars
                < length(new.content_text)
        )
        SELECT generation_id, chunk_index FROM chunk_indices
    ) AS chunks ON chunks.generation_id = scopes.generation_id
    WHERE scopes.user_id = new.user_id
      AND scopes.state IN ('active', 'building');
END;

CREATE TRIGGER trg_action_subagent_claim_limit_insert
BEFORE INSERT ON action_subagent_resource_claims
WHEN (
    SELECT COUNT(*)
    FROM action_subagent_resource_claims
    WHERE child_process_id = NEW.child_process_id
) >= 64
BEGIN
    SELECT RAISE(ABORT, 'Action subagent resource claim limit exceeded');
END;

CREATE TRIGGER trg_action_subagent_claim_identity_immutable
BEFORE UPDATE ON action_subagent_resource_claims
WHEN NEW.claim_id IS NOT OLD.claim_id
  OR NEW.user_id IS NOT OLD.user_id
  OR NEW.action_id IS NOT OLD.action_id
  OR NEW.parent_process_id IS NOT OLD.parent_process_id
  OR NEW.child_process_id IS NOT OLD.child_process_id
  OR NEW.resource_kind IS NOT OLD.resource_kind
  OR NEW.root_identity IS NOT OLD.root_identity
  OR NEW.normalized_key IS NOT OLD.normalized_key
  OR NEW.acquired_at IS NOT OLD.acquired_at
BEGIN
    SELECT RAISE(ABORT, 'Action subagent resource claim identity is immutable');
END;

CREATE TRIGGER trg_action_subagent_claim_release_insert
BEFORE INSERT ON action_subagent_resource_claims
WHEN NEW.released_at IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'Action subagent resource claim must be acquired active');
END;

CREATE TRIGGER trg_action_subagent_claim_release_one_way
BEFORE UPDATE OF released_at ON action_subagent_resource_claims
WHEN OLD.released_at IS NOT NULL
  AND NEW.released_at IS NOT OLD.released_at
BEGIN
    SELECT RAISE(ABORT, 'Action subagent resource claim release is immutable');
END;

CREATE TRIGGER trg_action_subagent_parent_insert
BEFORE INSERT ON processes
WHEN NEW.kind = 'action_subagent' AND NOT EXISTS (
    SELECT 1 FROM processes AS parent
    WHERE parent.process_id = NEW.parent_process_id
      AND parent.user_id = NEW.user_id
      AND parent.action_id = NEW.action_id
      AND parent.kind = 'action'
      AND parent.status IN ('enqueued', 'running', 'paused')
)
BEGIN
    SELECT RAISE(ABORT, 'Action subagent parent is invalid or inactive');
END;

CREATE TRIGGER trg_action_subagent_active_limit_insert
BEFORE INSERT ON processes
WHEN NEW.kind = 'action_subagent'
  AND NEW.status IN ('enqueued', 'running', 'paused')
  AND (
      SELECT COUNT(*) FROM processes
      WHERE kind = 'action_subagent'
        AND parent_process_id = NEW.parent_process_id
        AND status IN ('enqueued', 'running', 'paused')
  ) >= 4
BEGIN
    SELECT RAISE(ABORT, 'Action subagent active child limit exceeded');
END;

CREATE TRIGGER trg_action_subagent_active_limit_update
BEFORE UPDATE OF kind, status, parent_process_id ON processes
WHEN NEW.kind = 'action_subagent'
  AND NEW.status IN ('enqueued', 'running', 'paused')
  AND (
      SELECT COUNT(*) FROM processes
      WHERE kind = 'action_subagent'
        AND parent_process_id = NEW.parent_process_id
        AND process_id <> OLD.process_id
        AND status IN ('enqueued', 'running', 'paused')
  ) >= 4
BEGIN
    SELECT RAISE(ABORT, 'Action subagent active child limit exceeded');
END;

CREATE TRIGGER trg_action_subagent_identity_immutable
BEFORE UPDATE OF kind, user_id, action_id, parent_process_id ON processes
WHEN (OLD.kind = 'action_subagent' OR NEW.kind = 'action_subagent')
  AND (
      NEW.kind IS NOT OLD.kind
      OR NEW.user_id IS NOT OLD.user_id
      OR NEW.action_id IS NOT OLD.action_id
      OR NEW.parent_process_id IS NOT OLD.parent_process_id
  )
BEGIN
    SELECT RAISE(ABORT, 'Action subagent identity is immutable');
END;

CREATE TRIGGER trg_action_subagent_parent_kind_immutable
BEFORE UPDATE OF kind ON processes
WHEN OLD.kind = 'action' AND NEW.kind <> 'action' AND EXISTS (
    SELECT 1 FROM processes AS child
    WHERE child.parent_process_id = OLD.process_id
      AND child.kind = 'action_subagent'
)
BEGIN
    SELECT RAISE(ABORT, 'Action subagent parent kind is immutable');
END;

CREATE TRIGGER trg_action_subagent_claim_lineage_insert
BEFORE INSERT ON action_subagent_resource_claims
WHEN NOT EXISTS (
    SELECT 1
    FROM processes AS child
    JOIN processes AS parent
      ON parent.process_id = child.parent_process_id
     AND parent.user_id = child.user_id
     AND parent.action_id = child.action_id
    WHERE child.process_id = NEW.child_process_id
      AND child.user_id = NEW.user_id
      AND child.action_id = NEW.action_id
      AND child.kind = 'action_subagent'
      AND child.parent_process_id = NEW.parent_process_id
      AND parent.kind = 'action'
)
BEGIN
    SELECT RAISE(ABORT, 'Action subagent resource claim lineage is invalid');
END;

CREATE TRIGGER trg_action_user_process_identity_insert
        BEFORE INSERT ON agent_action_steps
        WHEN (
            NEW.expected_process_id IS NOT NULL
            AND NOT EXISTS (
                SELECT 1 FROM processes
                WHERE user_id = NEW.user_id AND action_id = NEW.action_id
                  AND process_id = NEW.expected_process_id AND kind = 'action'
            )
        ) OR (
            NEW.adopted_process_id IS NOT NULL
            AND NOT EXISTS (
                SELECT 1 FROM processes
                WHERE user_id = NEW.user_id AND action_id = NEW.action_id
                  AND process_id = NEW.adopted_process_id AND kind = 'action'
            )
        )
        BEGIN
            SELECT RAISE(ABORT, 'Action USER process must reference an Action process');
        END;

CREATE TRIGGER trg_action_user_process_identity_update
        BEFORE UPDATE OF user_id, action_id, accepted_sequence, expected_process_id, adopted_process_id
        ON agent_action_steps
        WHEN (
            OLD.accepted_sequence IS NOT NULL AND NEW.accepted_sequence IS NOT OLD.accepted_sequence
        ) OR (
            OLD.expected_process_id IS NOT NULL
            AND NEW.expected_process_id IS NOT OLD.expected_process_id
        ) OR (
            OLD.adopted_process_id IS NOT NULL
            AND NEW.adopted_process_id IS NOT OLD.adopted_process_id
        ) OR (
            NEW.expected_process_id IS NOT NULL
            AND NOT EXISTS (
                SELECT 1 FROM processes
                WHERE user_id = NEW.user_id AND action_id = NEW.action_id
                  AND process_id = NEW.expected_process_id AND kind = 'action'
            )
        ) OR (
            NEW.adopted_process_id IS NOT NULL
            AND NOT EXISTS (
                SELECT 1 FROM processes
                WHERE user_id = NEW.user_id AND action_id = NEW.action_id
                  AND process_id = NEW.adopted_process_id AND kind = 'action'
            )
        )
        BEGIN
            SELECT RAISE(ABORT, 'Action USER process identity is invalid or immutable');
        END;

CREATE TRIGGER trg_action_user_referenced_process_kind
        BEFORE UPDATE OF kind ON processes
        WHEN NEW.kind <> 'action' AND EXISTS (
            SELECT 1 FROM agent_action_steps
            WHERE user_id = OLD.user_id AND action_id = OLD.action_id
              AND (expected_process_id = OLD.process_id OR adopted_process_id = OLD.process_id)
        )
        BEGIN
            SELECT RAISE(ABORT, 'Referenced Action USER process kind is immutable');
        END;

INSERT INTO memory_catalog_reconcile_state(
    singleton_id, last_user_id, last_node_id, updated_at
) VALUES (1, NULL, NULL, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));

INSERT INTO memory_embedding_generations(
    generation_id, profile_id, model_id, dimensions, normalized,
    distance_metric, created_at, max_text_chars
) VALUES (
    1, 'memory.titan-text-v2-512.v1', 'amazon.titan-embed-text-v2:0',
    512, 1, 'cosine', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 4000
);

INSERT INTO memory_search_activity_logs_fts(memory_search_activity_logs_fts) VALUES ('rebuild');

INSERT INTO memory_search_activity_summaries_fts(memory_search_activity_summaries_fts) VALUES ('rebuild');

INSERT INTO memory_search_agent_actions_fts(memory_search_agent_actions_fts) VALUES ('rebuild');

INSERT INTO memory_search_agent_insights_fts(memory_search_agent_insights_fts) VALUES ('rebuild');

INSERT INTO memory_search_agent_suggestions_fts(memory_search_agent_suggestions_fts) VALUES ('rebuild');

INSERT INTO sqlite_sequence(name, seq) VALUES ('process_events', 0);
