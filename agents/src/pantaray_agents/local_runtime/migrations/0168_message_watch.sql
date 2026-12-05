-- When each hook last started listening: saved, its definition changed, or
-- switched on again, whoever wrote the switch (the owner, the Action's yes, a
-- stop after failures cleared). An on message hook fires only on a message
-- that arrived since, so one already waiting, or one that came while the hook
-- was off, never fires it. Starting to listen also empties the hook's inbox:
-- an event held for the previous definition, or while it was off, is not this
-- one's to hand. A hook saved before this reads as listening from now.
ALTER TABLE user_hooks ADD COLUMN listening_since TEXT;
UPDATE user_hooks SET listening_since = strftime('%Y-%m-%dT%H:%M:%fZ', 'now');

CREATE TRIGGER user_hooks_listening_since_on_insert
AFTER INSERT ON user_hooks
BEGIN
    UPDATE user_hooks SET listening_since = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
    WHERE user_id = NEW.user_id AND hook_id = NEW.hook_id;
END;

CREATE TRIGGER user_hooks_listening_since_on_change
AFTER UPDATE OF version, enabled, stopped_reason ON user_hooks
WHEN NEW.version != OLD.version
    OR ((NEW.enabled = 1 AND NEW.stopped_reason IS NULL)
        AND NOT (OLD.enabled = 1 AND OLD.stopped_reason IS NULL))
BEGIN
    UPDATE user_hooks SET listening_since = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
    WHERE user_id = NEW.user_id AND hook_id = NEW.hook_id;
    DELETE FROM hook_inbox WHERE user_id = NEW.user_id AND hook_id = NEW.hook_id;
END;

-- A message that fired a hook, keyed by the account and the service's own id
-- for it, so the next probe, whose period overlaps, does not fire it again.
-- arrived_at is the message's own time, which ages it out.
CREATE TABLE message_hook_deliveries (
    user_id TEXT NOT NULL,
    hook_id TEXT NOT NULL,
    message_key TEXT NOT NULL,
    arrived_at TEXT NOT NULL,
    PRIMARY KEY (user_id, hook_id, message_key),
    FOREIGN KEY (user_id, hook_id)
        REFERENCES user_hooks(user_id, hook_id) ON DELETE CASCADE
);

CREATE INDEX message_hook_deliveries_by_age
    ON message_hook_deliveries(user_id, arrived_at);
