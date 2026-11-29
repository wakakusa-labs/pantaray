-- Where the look-back left each delivered suggestion or Action: settled once
-- the records show what it moved or where it stopped for good, or open until
-- expected_by, the time its outcome should become known by, which a later
-- look-back may move. An item without a row is open with no time set. A row
-- goes with the item it describes.
CREATE TABLE help_outcome_states (
    user_id TEXT NOT NULL,
    suggestion_id TEXT,
    action_id TEXT,
    settled_at TEXT,
    expected_by TEXT,
    CHECK ((suggestion_id IS NULL) <> (action_id IS NULL)),
    CHECK ((settled_at IS NULL) <> (expected_by IS NULL)),
    UNIQUE (user_id, suggestion_id),
    UNIQUE (user_id, action_id),
    FOREIGN KEY (user_id, suggestion_id)
        REFERENCES agent_suggestions(user_id, suggestion_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id, action_id)
        REFERENCES agent_actions(user_id, action_id) ON DELETE CASCADE
);
