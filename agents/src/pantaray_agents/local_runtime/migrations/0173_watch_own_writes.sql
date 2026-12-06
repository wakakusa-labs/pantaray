-- When Pantaray wrote to each connected account through its tools: the start
-- and end of each write call, whatever came of it. A change the watched
-- services show from within such a call is Pantaray's own and fires no hook,
-- so a hook whose turn writes to what it watches does not set itself off.
CREATE TABLE watch_own_writes (
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    account TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL
);

CREATE INDEX watch_own_writes_by_account
    ON watch_own_writes(user_id, account, finished_at);
