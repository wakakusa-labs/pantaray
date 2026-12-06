-- How a Suggestion's TODO gets checked: 'opening' the first time the user
-- opens its Suggestion, after which it is 'opened'; NULL is once its work is
-- done, as every TODO stored before this column is.
ALTER TABLE todo_items ADD COLUMN suggestion_completion TEXT
    CHECK (
        suggestion_completion IS NULL
        OR (suggestion_completion IN ('opening', 'opened') AND origin_kind = 'suggestion')
    );
