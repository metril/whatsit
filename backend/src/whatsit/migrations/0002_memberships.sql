ALTER TABLE users ADD COLUMN homebox_rejected_at TEXT;

CREATE TABLE memberships (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    collection_id TEXT NOT NULL,
    name TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    PRIMARY KEY (user_id, collection_id)
);
