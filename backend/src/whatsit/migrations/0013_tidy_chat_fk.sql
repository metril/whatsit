-- tidies.chat_id becomes a real foreign key (a deleted chat leaves its tidies, with no chat).
-- SQLite can't add one with ALTER, so the table is rebuilt; tidy_items keeps its rows because
-- migrations run with foreign keys off. A chat_id that points at no chat is set to NULL first.
CREATE TABLE tidies_new (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    collection_id TEXT NOT NULL,
    photos INTEGER NOT NULL,
    places INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    touched_at TEXT NOT NULL,
    origin TEXT NOT NULL DEFAULT 'tidy' CHECK (origin IN ('tidy', 'chat')),
    chat_id TEXT REFERENCES chats(id) ON DELETE SET NULL
);
INSERT INTO tidies_new (id, user_id, collection_id, photos, places, created_at, touched_at,
                        origin, chat_id)
    SELECT id, user_id, collection_id, photos, places, created_at, touched_at, origin,
           CASE WHEN chat_id IN (SELECT id FROM chats) THEN chat_id END
    FROM tidies;
DROP TABLE tidies;
ALTER TABLE tidies_new RENAME TO tidies;
CREATE INDEX tidies_by_user ON tidies (user_id, touched_at);
