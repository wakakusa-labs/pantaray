-- Activity summaries are no longer generated. A summary job still waiting or
-- running has no worker left to claim it, so it is canceled with its process
-- and running attempt. Finished jobs and every stored summary, scheduler row
-- and hook fire time stay as they are.
CREATE TEMP TABLE summary_jobs_v0165 AS
SELECT job_id, process_id
FROM jobs
WHERE job_type = 'summarize_activity'
  AND status IN ('queued', 'running', 'paused', 'retryable_error', 'blocked');

UPDATE job_attempts
SET
    status = 'canceled',
    completed_at = COALESCE(
        completed_at,
        strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
    ),
    error_code = COALESCE(error_code, 'ACTIVITY_SUMMARY_GENERATION_RETIRED'),
    error_message = COALESCE(
        error_message,
        'Activity summaries are no longer generated'
    )
WHERE status = 'running'
  AND job_id IN (SELECT job_id FROM summary_jobs_v0165);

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
    error_code = COALESCE(error_code, 'ACTIVITY_SUMMARY_GENERATION_RETIRED')
WHERE job_id IN (SELECT job_id FROM summary_jobs_v0165);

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
WHERE status IN ('enqueued', 'running', 'paused')
  AND process_id IN (SELECT process_id FROM summary_jobs_v0165);

DROP TABLE summary_jobs_v0165;
