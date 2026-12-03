-- The USER message of the TODO's conversation that first carried the added
-- Suggestion to its Action, so each one reaches that conversation once; null
-- until a message takes it.
ALTER TABLE todo_suggestion_appends ADD COLUMN handed_message_id TEXT;
