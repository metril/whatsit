CREATE TABLE document_choices (
    user_id INTEGER PRIMARY KEY REFERENCES users(id),
    collection_id TEXT,
    tag_ids TEXT NOT NULL DEFAULT '[]',
    type_ids TEXT NOT NULL DEFAULT '[]',
    cursor TEXT,
    checked_at TEXT,
    problem TEXT
);

CREATE TABLE receipts (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    collection_id TEXT NOT NULL,
    doc_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    created TEXT,
    sender TEXT,
    state TEXT NOT NULL CHECK (
        state IN ('queued', 'matching', 'ready', 'failed', 'nothing', 'saving', 'saved', 'dismissed')
    ),
    attempts INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 1,
    result TEXT,
    problem TEXT,
    request_id TEXT,
    approved_at TEXT,
    saved_at TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (user_id, collection_id, doc_id)
);
CREATE INDEX receipts_by_user_state ON receipts (user_id, state);

CREATE TABLE receipt_lines (
    id TEXT PRIMARY KEY,
    receipt_id TEXT NOT NULL REFERENCES receipts(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    text TEXT NOT NULL,
    quantity INTEGER,
    unit_price REAL,
    item_id TEXT,
    item_name TEXT,
    reason TEXT NOT NULL DEFAULT '',
    replace_fields TEXT NOT NULL DEFAULT '[]',
    linked_at TEXT,
    filled_at TEXT,
    problem TEXT
);
CREATE INDEX receipt_lines_by_receipt ON receipt_lines (receipt_id);
