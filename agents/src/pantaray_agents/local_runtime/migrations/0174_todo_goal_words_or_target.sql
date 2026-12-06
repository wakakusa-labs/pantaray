-- A goal is words, a target, or both: either one is enough. A target is an
-- amount with its unit, so the two are kept or left out together. The
-- deadline is optional; goals set before keep theirs. SQLite
-- cannot change a CHECK in place, so the table is rebuilt with its index and
-- the triggers that bump the change counter. Nothing references the table, so
-- foreign keys stay on. Every goal set before has words and a target.
CREATE TABLE todo_goals_v0174 (
    project_id TEXT PRIMARY KEY REFERENCES workspace_projects(project_id) ON DELETE CASCADE,
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    text TEXT CHECK (text IS NULL OR length(text) > 0),
    target_quantity REAL CHECK (target_quantity IS NULL OR target_quantity > 0),
    unit TEXT CHECK (unit IS NULL OR length(unit) > 0),
    deadline TEXT,
    -- When the goal was first set; records count from here. Editing the goal
    -- keeps it, clearing and setting again starts over.
    set_at TEXT NOT NULL,
    CHECK ((target_quantity IS NULL) = (unit IS NULL)),
    CHECK (text IS NOT NULL OR target_quantity IS NOT NULL)
);

INSERT INTO todo_goals_v0174(
    project_id, user_id, text, target_quantity, unit, deadline, set_at
)
SELECT project_id, user_id, text, target_quantity, unit, deadline, set_at
FROM todo_goals;

DROP TABLE todo_goals;
ALTER TABLE todo_goals_v0174 RENAME TO todo_goals;

CREATE INDEX idx_todo_goals_user ON todo_goals(user_id);

CREATE TRIGGER todo_goals_count_insert
AFTER INSERT ON todo_goals
BEGIN
    INSERT INTO todo_revisions(user_id, revision) VALUES (NEW.user_id, 1)
    ON CONFLICT(user_id) DO UPDATE SET revision = revision + 1;
END;

CREATE TRIGGER todo_goals_count_update
AFTER UPDATE ON todo_goals
BEGIN
    INSERT INTO todo_revisions(user_id, revision)
    SELECT NEW.user_id, 1 WHERE EXISTS (SELECT 1 FROM users WHERE user_id = NEW.user_id)
    ON CONFLICT(user_id) DO UPDATE SET revision = revision + 1;
END;

-- A project or user deletion removing the goal counts too; the guard keeps a
-- user's deletion from writing a counter for them.
CREATE TRIGGER todo_goals_count_delete
AFTER DELETE ON todo_goals
BEGIN
    INSERT INTO todo_revisions(user_id, revision)
    SELECT OLD.user_id, 1 WHERE EXISTS (SELECT 1 FROM users WHERE user_id = OLD.user_id)
    ON CONFLICT(user_id) DO UPDATE SET revision = revision + 1;
END;
