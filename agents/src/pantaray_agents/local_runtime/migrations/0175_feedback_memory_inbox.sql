-- Move undelivered verified corrections to their immediate Memory hook.
UPDATE hook_inbox
SET hook_id = 'builtin.feedback_memory_update'
WHERE hook_id = 'builtin.memory_update' AND event_name = 'action.feedback_verified';
