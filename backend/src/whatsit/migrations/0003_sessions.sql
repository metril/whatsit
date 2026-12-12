CREATE TABLE sessions (
    id TEXT PRIMARY KEY,
    collection_id TEXT NOT NULL,
    collection_name TEXT NOT NULL,
    created_by INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX sessions_by_collection ON sessions (collection_id, created_at);

CREATE TABLE photo_groups (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    place_id TEXT,
    place_path TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX photo_groups_by_session ON photo_groups (session_id);

CREATE TABLE photos (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    group_id TEXT NOT NULL REFERENCES photo_groups(id),
    sha256 TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    width INTEGER,
    height INTEGER,
    state TEXT NOT NULL DEFAULT 'stored' CHECK (state IN ('stored', 'ready', 'unreadable')),
    seq INTEGER NOT NULL,
    taken_at TEXT NOT NULL,
    uploaded_at TEXT NOT NULL,
    uploaded_by INTEGER NOT NULL REFERENCES users(id),
    deleted_at TEXT
);
CREATE INDEX photos_by_session ON photos (session_id);
CREATE INDEX photos_by_group ON photos (group_id);
CREATE INDEX photos_by_state ON photos (state) WHERE state = 'stored';
