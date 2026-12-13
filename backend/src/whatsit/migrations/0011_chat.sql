CREATE TABLE chats (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    collection_id TEXT NOT NULL,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    touched_at TEXT NOT NULL
);
CREATE INDEX chats_by_user ON chats (user_id, collection_id, touched_at);

CREATE TABLE chat_messages (
    id TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('person', 'whatsit')),
    text TEXT NOT NULL,
    parts TEXT,
    cited TEXT,
    tidy_id TEXT,
    skipped TEXT,
    request_id TEXT,
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX chat_messages_by_request ON chat_messages (chat_id, request_id)
    WHERE request_id IS NOT NULL;

ALTER TABLE tidies ADD COLUMN origin TEXT NOT NULL DEFAULT 'tidy'
    CHECK (origin IN ('tidy', 'chat'));
ALTER TABLE tidies ADD COLUMN chat_id TEXT;
