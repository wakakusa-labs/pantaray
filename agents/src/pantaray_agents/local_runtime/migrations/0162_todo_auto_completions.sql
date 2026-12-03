-- Each time Pantaray checked a TODO off because what it observed shows the work
-- done: its reason and the excerpts it rests on, shown to the user as
-- Pantaray's comment on the TODO. The user's uncheck marks it undone, and the
-- TODO is not checked off again on the same excerpts or by a judgement that
-- began before that undo. A record goes with its TODO when the TODO is purged.
CREATE TABLE todo_auto_completions (
    completion_id TEXT PRIMARY KEY CHECK (length(completion_id) > 0),
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    todo_id TEXT NOT NULL REFERENCES todo_items(todo_id) ON DELETE CASCADE,
    -- Provenance only: the short Insight run, or the message, whose judgement
    -- checked the TODO off. Purging that run leaves the record as it was.
    run_id TEXT NOT NULL CHECK (length(run_id) > 0),
    reason TEXT NOT NULL CHECK (length(reason) > 0),
    quotes_json TEXT NOT NULL CHECK (
        json_valid(quotes_json) AND json_type(quotes_json) = 'array'
        AND json_array_length(quotes_json) > 0
    ),
    created_at TEXT NOT NULL,
    undone_at TEXT,
    -- A replayed run checks a TODO off at most once.
    UNIQUE (run_id, todo_id)
);

CREATE INDEX idx_todo_auto_completions_todo
    ON todo_auto_completions(todo_id, created_at);
