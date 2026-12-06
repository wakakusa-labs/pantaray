-- Per connected calendar account, each event as the hooks' reads last saw
-- it: its form (title, start, end, place and status, as one text), and its
-- title, organizer and whether the user organizes it. A change the next read
-- shows is new, a change of form, or no change at all (an attendee's reply);
-- a cancelled event the service leaves bare takes its title and organizer
-- from here. Kept until a while after the event ends, however long it goes
-- unchanged, since a reply to it or its cancellation may come any time before.
CREATE TABLE calendar_event_states (
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    account TEXT NOT NULL,
    event_id TEXT NOT NULL,
    form TEXT NOT NULL,
    cancelled INTEGER NOT NULL CHECK (cancelled IN (0, 1)),
    title TEXT,
    organizer TEXT,
    organized_by_user INTEGER CHECK (organized_by_user IN (0, 1)),
    observed_at TEXT NOT NULL,
    keep_until TEXT NOT NULL,
    PRIMARY KEY (user_id, account, event_id)
);

CREATE INDEX calendar_event_states_by_age
    ON calendar_event_states(user_id, keep_until);
