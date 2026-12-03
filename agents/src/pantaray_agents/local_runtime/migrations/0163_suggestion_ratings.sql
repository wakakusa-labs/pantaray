-- The user's current rating of a suggestion, good or bad, and when they gave
-- it; taking it back clears both. A reason is what the user wrote about a bad
-- rating, never an empty string. A rating accepts, dismisses, checks or
-- deletes nothing.
ALTER TABLE agent_suggestions ADD COLUMN rating TEXT CHECK (
    rating IS NULL OR rating IN ('good', 'bad')
);
ALTER TABLE agent_suggestions ADD COLUMN rating_reason TEXT CHECK (
    rating_reason IS NULL OR (rating = 'bad' AND LENGTH(rating_reason) > 0)
);
ALTER TABLE agent_suggestions ADD COLUMN rated_at TEXT CHECK (
    (rated_at IS NULL) = (rating IS NULL)
);
