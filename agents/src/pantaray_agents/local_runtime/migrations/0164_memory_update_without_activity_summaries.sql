-- Activity summaries are no longer Memory update evidence. A Memory update
-- still waiting to run keeps its other evidence and drops its summary ids; one
-- that was handed only summaries has nothing left to read and is canceled.
-- Finished jobs keep their payloads, and the summaries themselves stay.
CREATE TEMP TABLE memory_update_jobs_v0164 AS
SELECT jobs.job_id, jobs.process_id,
       json_array_length(payloads.payload_json, '$.short_insight_ids') = 0
       AND json_array_length(payloads.payload_json, '$.action_terminals') = 0
       AND json_type(payloads.payload_json, '$.chat') IS NULL
       AND json_type(payloads.payload_json, '$.dismissed_suggestion_ids') IS NULL
       AND json_type(payloads.payload_json, '$.rated_suggestion_ids') IS NULL
           AS summaries_only
FROM jobs
JOIN job_payloads AS payloads ON payloads.job_id = jobs.job_id
WHERE jobs.job_type = 'memory_update'
  AND jobs.status IN ('queued', 'running', 'paused', 'retryable_error', 'blocked');

UPDATE job_payloads
SET payload_json = json_remove(payload_json, '$.summary_ids')
WHERE job_id IN (SELECT job_id FROM memory_update_jobs_v0164);

UPDATE job_attempts
SET
    status = 'canceled',
    completed_at = COALESCE(
        completed_at,
        strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
    ),
    error_code = COALESCE(error_code, 'ACTIVITY_SUMMARY_EVIDENCE_RETIRED'),
    error_message = COALESCE(
        error_message,
        'Activity summaries are no longer Memory update evidence'
    )
WHERE status = 'running'
  AND job_id IN (SELECT job_id FROM memory_update_jobs_v0164 WHERE summaries_only);

UPDATE jobs
SET
    status = 'canceled',
    claimed_by = NULL,
    claimed_at = NULL,
    heartbeat_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
    next_retry_at = NULL,
    completed_at = COALESCE(
        completed_at,
        strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
    ),
    error_code = COALESCE(error_code, 'ACTIVITY_SUMMARY_EVIDENCE_RETIRED')
WHERE job_id IN (SELECT job_id FROM memory_update_jobs_v0164 WHERE summaries_only);

UPDATE processes
SET
    status = 'canceled',
    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
    completed_at = COALESCE(
        completed_at,
        strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
    ),
    heartbeat_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
    current_job_id = NULL
WHERE process_id IN (
    SELECT process_id FROM memory_update_jobs_v0164 WHERE summaries_only
);

DROP TABLE memory_update_jobs_v0164;
