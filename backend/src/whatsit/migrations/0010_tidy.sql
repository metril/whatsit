CREATE TABLE tidies (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    collection_id TEXT NOT NULL,
    photos INTEGER NOT NULL,
    places INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    touched_at TEXT NOT NULL
);
CREATE INDEX tidies_by_user ON tidies (user_id, touched_at);

CREATE TABLE tidy_items (
    id TEXT PRIMARY KEY,
    tidy_id TEXT NOT NULL REFERENCES tidies(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL,
    collection_id TEXT NOT NULL,
    item_id TEXT NOT NULL,
    name TEXT NOT NULL,
    position INTEGER NOT NULL,
    state TEXT NOT NULL CHECK (
        state IN (
            'queued', 'suggesting', 'ready', 'none', 'failed', 'saving', 'saved', 'undone',
            'dismissed', 'gone'
        )
    ),
    attempts INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 1,
    seen TEXT,
    result TEXT,
    request_id TEXT,
    applied TEXT,
    before TEXT,
    after TEXT,
    problem TEXT,
    saved_at TEXT,
    undone_at TEXT
);
CREATE INDEX tidy_items_by_tidy ON tidy_items (tidy_id, position);
CREATE UNIQUE INDEX tidy_items_one_open ON tidy_items (user_id, collection_id, item_id)
    WHERE state IN ('queued', 'suggesting', 'ready', 'failed', 'saving');
