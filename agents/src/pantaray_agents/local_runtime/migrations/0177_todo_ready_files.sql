CREATE TABLE todo_ready_files (
    todo_id TEXT PRIMARY KEY NOT NULL,
    filename TEXT NOT NULL,
    content BLOB NOT NULL,
    content_sha256 TEXT NOT NULL,
    FOREIGN KEY (todo_id) REFERENCES todo_items(todo_id) ON DELETE CASCADE
);
