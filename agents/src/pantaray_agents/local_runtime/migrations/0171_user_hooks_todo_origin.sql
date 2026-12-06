PRAGMA foreign_keys = OFF;

-- A hook may belong to a TODO instead of a conversation: a Suggestion sets up
-- the follow-up its TODO needs before any conversation exists. Such a hook
-- continues the TODO's conversation, opening it on its first fire when there
-- is none, so it names no target, title or place of its own. Exactly one of
-- origin_action_id and origin_todo_id is set. Checking the TODO off switches
-- its hooks off; deleting it (which only marks it) or purging it deletes them,
-- whichever writer does it.
-- SQLite cannot drop NOT NULL in place, so the table is rebuilt with its index
-- and triggers. Foreign keys stay off so dropping the old table does not
-- cascade to the watches and deliveries that reference it.
CREATE TABLE user_hooks_v0171 (
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    hook_id TEXT NOT NULL,
    origin_action_id TEXT
        REFERENCES agent_actions(action_id) ON DELETE CASCADE,
    origin_todo_id TEXT REFERENCES todo_items(todo_id) ON DELETE CASCADE,
    target_action_id TEXT REFERENCES agent_actions(action_id) ON DELETE CASCADE,
    organization_id TEXT
        REFERENCES workspace_organizations(organization_id) ON DELETE SET NULL,
    project_id TEXT REFERENCES workspace_projects(project_id) ON DELETE SET NULL,
    trigger_json TEXT NOT NULL CHECK (json_valid(trigger_json)),
    until TEXT,
    message TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    next_fire_at TEXT,
    last_message_id TEXT,
    last_result TEXT CHECK (
        last_result IN ('completed', 'failed', 'canceled', 'not_started')
    ),
    failure_count INTEGER NOT NULL DEFAULT 0 CHECK (failure_count >= 0),
    stopped_reason TEXT CHECK (stopped_reason IN ('start_failed', 'turn_failed')),
    title TEXT,
    listening_since TEXT,
    PRIMARY KEY (user_id, hook_id),
    CHECK ((origin_action_id IS NULL) != (origin_todo_id IS NULL)),
    -- A project names its organization, as a TODO's does.
    CHECK (organization_id IS NULL OR project_id IS NULL),
    CHECK (target_action_id IS NULL OR (organization_id IS NULL AND project_id IS NULL)),
    -- A conversation's hook has a target or the title of the TODO each fire
    -- starts; a TODO's hook has neither.
    CHECK (
        CASE WHEN origin_todo_id IS NULL
             THEN (target_action_id IS NULL) = (title IS NOT NULL)
             ELSE target_action_id IS NULL AND title IS NULL
                  AND organization_id IS NULL AND project_id IS NULL
        END
    )
);

INSERT INTO user_hooks_v0171(
    user_id, hook_id, origin_action_id, target_action_id, organization_id,
    project_id, trigger_json, until, message, enabled, version, next_fire_at,
    last_message_id, last_result, failure_count, stopped_reason, title,
    listening_since
)
SELECT user_id, hook_id, origin_action_id, target_action_id, organization_id,
    project_id, trigger_json, until, message, enabled, version, next_fire_at,
    last_message_id, last_result, failure_count, stopped_reason, title,
    listening_since
FROM user_hooks;

DROP TABLE user_hooks;
ALTER TABLE user_hooks_v0171 RENAME TO user_hooks;

CREATE INDEX user_hooks_by_origin ON user_hooks(origin_action_id);
CREATE INDEX user_hooks_by_origin_todo ON user_hooks(origin_todo_id);
CREATE INDEX user_hooks_by_target ON user_hooks(target_action_id);

-- As 0153: a deleted hook takes its events in the shared inbox with it.
CREATE TRIGGER user_hooks_delete_inbox AFTER DELETE ON user_hooks
BEGIN
    DELETE FROM hook_inbox WHERE user_id = OLD.user_id AND hook_id = OLD.hook_id;
END;

-- As 0155: a hook that starts or stops listening loses its window watch.
CREATE TRIGGER user_hooks_listening_resets_activity_watch
AFTER UPDATE OF enabled, stopped_reason ON user_hooks
WHEN (OLD.enabled = 1 AND OLD.stopped_reason IS NULL)
    IS NOT (NEW.enabled = 1 AND NEW.stopped_reason IS NULL)
BEGIN
    DELETE FROM activity_hook_watches
    WHERE user_id = NEW.user_id AND hook_id = NEW.hook_id;
END;

-- As 0168: when a hook starts listening, and what it heard before then goes.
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

CREATE TRIGGER todo_items_check_switches_off_hooks
AFTER UPDATE OF checked_at ON todo_items
WHEN OLD.checked_at IS NULL AND NEW.checked_at IS NOT NULL
BEGIN
    UPDATE user_hooks SET enabled = 0
    WHERE user_id = NEW.user_id AND origin_todo_id = NEW.todo_id;
END;

CREATE TRIGGER todo_items_delete_deletes_hooks
AFTER UPDATE OF deleted_at ON todo_items
WHEN OLD.deleted_at IS NULL AND NEW.deleted_at IS NOT NULL
BEGIN
    DELETE FROM user_hooks
    WHERE user_id = NEW.user_id AND origin_todo_id = NEW.todo_id;
END;

PRAGMA foreign_keys = ON;
