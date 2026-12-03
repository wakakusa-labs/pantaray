-- A shown Suggestion that continues the work of a TODO that was open when it
-- was saved: it joins that TODO's conversation instead of becoming a TODO of
-- its own, and leaves the TODO itself as it was. `notify` is whether the popup
-- shows it; otherwise only the TODO row's unread mark tells the user. A record
-- goes with its TODO when the TODO is purged, and with its Suggestion.
CREATE TABLE todo_suggestion_appends (
    suggestion_id TEXT PRIMARY KEY
        REFERENCES agent_suggestions(suggestion_id) ON DELETE CASCADE,
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    todo_id TEXT NOT NULL REFERENCES todo_items(todo_id) ON DELETE CASCADE,
    notify INTEGER NOT NULL CHECK (notify IN (0, 1)),
    created_at TEXT NOT NULL
);

CREATE INDEX idx_todo_suggestion_appends_todo
    ON todo_suggestion_appends(todo_id, created_at);
