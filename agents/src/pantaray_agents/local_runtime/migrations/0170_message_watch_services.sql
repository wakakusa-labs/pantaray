-- Whether the last check of each mail or chat service, made while a hook
-- waited on a message, read any of its accounts. The schedules say from this
-- whether a message hook hears anything, without asking the service.
CREATE TABLE message_watch_services (
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    service TEXT NOT NULL,
    readable INTEGER NOT NULL CHECK (readable IN (0, 1)),
    checked_at TEXT NOT NULL,
    PRIMARY KEY (user_id, service)
);
