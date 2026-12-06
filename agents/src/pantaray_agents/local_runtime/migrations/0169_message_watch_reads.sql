-- Per connected account, when the message hooks' last read that went through
-- the whole of its period started. The next read reaches back to it (up to a
-- day), so a period whose probe failed, ran out of time or was not read whole
-- is read again rather than skipped. Written with the deliveries it found.
CREATE TABLE message_watch_reads (
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    account TEXT NOT NULL,
    read_through TEXT NOT NULL,
    PRIMARY KEY (user_id, account)
);
