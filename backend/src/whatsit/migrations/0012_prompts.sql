CREATE TABLE prompts (
    name TEXT PRIMARY KEY,
    text TEXT,
    version INTEGER NOT NULL DEFAULT 0,
    based_on TEXT NOT NULL,
    updated_by INTEGER REFERENCES users(id),
    updated_at TEXT
);

CREATE TABLE prompt_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    text TEXT NOT NULL,
    based_on TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT 'edited' CHECK (note IN ('edited', 'restored', 'reset', 'kept')),
    user_id INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL
);
CREATE INDEX prompt_versions_by_name ON prompt_versions (name, id);
