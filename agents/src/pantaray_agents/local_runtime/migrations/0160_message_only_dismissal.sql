-- A message_only suggestion may now be dismissed: the user deleting its TODO
-- without taking it up records a rejected reaction. It still never carries
-- acceptance or any Action state.
DROP TRIGGER IF EXISTS reject_message_only_action_lane_insert;
DROP TRIGGER IF EXISTS reject_message_only_action_lane_update;

CREATE TRIGGER reject_message_only_action_lane_insert
BEFORE INSERT ON agent_suggestions
WHEN NEW.interaction_contract = 'message_only'
 AND (
     NEW.user_reaction IS NOT NULL AND NEW.user_reaction != 'rejected'
     OR NEW.accepted_at IS NOT NULL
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
    SELECT RAISE(ABORT, 'message_only suggestions must not carry action lane state');
END;

CREATE TRIGGER reject_message_only_action_lane_update
BEFORE UPDATE ON agent_suggestions
WHEN NEW.interaction_contract = 'message_only'
 AND (
     NEW.user_reaction IS NOT NULL AND NEW.user_reaction != 'rejected'
     OR NEW.accepted_at IS NOT NULL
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
    SELECT RAISE(ABORT, 'message_only suggestions must not carry action lane state');
END;
