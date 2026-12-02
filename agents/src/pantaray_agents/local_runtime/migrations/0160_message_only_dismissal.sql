-- A message_only suggestion may now be dismissed: the user deleting its TODO
-- without taking it up records a rejected reaction. It still never carries
-- acceptance or any Action state, in the suggestions table or in its history
-- projection, whose table is rebuilt for its CHECK.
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

DROP TRIGGER IF EXISTS reject_message_only_history_action_lane_insert;
DROP TRIGGER IF EXISTS reject_message_only_history_action_lane_update;

CREATE TABLE agent_suggestion_history_v0160 (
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
        OR action_status IN ('idle', 'processing', 'success', 'error', 'canceled')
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
    CHECK (
        interaction_contract <> 'message_only'
        OR user_reaction IS NULL
        OR user_reaction = 'rejected'
    ),
    CHECK (
        (has_suggestion = 1 AND interaction_contract IS NOT NULL)
        OR (has_suggestion = 0 AND interaction_contract IS NULL)
    ),
    FOREIGN KEY (suggestion_id) REFERENCES agent_suggestions(suggestion_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    FOREIGN KEY (action_id) REFERENCES agent_actions(action_id) ON DELETE SET NULL
);

INSERT INTO agent_suggestion_history_v0160 SELECT * FROM agent_suggestion_history;
DROP TABLE agent_suggestion_history;
ALTER TABLE agent_suggestion_history_v0160 RENAME TO agent_suggestion_history;

CREATE INDEX idx_agent_suggestion_history_user_created
ON agent_suggestion_history(user_id, suggestion_created_at DESC);

CREATE INDEX idx_agent_suggestion_history_visible
ON agent_suggestion_history(user_id, has_suggestion, suggestion_created_at DESC);

CREATE TRIGGER reject_message_only_history_action_lane_insert
BEFORE INSERT ON agent_suggestion_history
WHEN NEW.interaction_contract = 'message_only'
 AND (
     NEW.user_reaction IS NOT NULL AND NEW.user_reaction != 'rejected'
     OR NEW.accepted_at IS NOT NULL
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
     NEW.user_reaction IS NOT NULL AND NEW.user_reaction != 'rejected'
     OR NEW.accepted_at IS NOT NULL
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
