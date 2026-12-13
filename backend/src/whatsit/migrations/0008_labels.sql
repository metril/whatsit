ALTER TABLE drafts ADD COLUMN asset_id TEXT;

CREATE TABLE labels (
    id TEXT PRIMARY KEY,
    draft_id TEXT NOT NULL UNIQUE REFERENCES drafts(id),
    session_id TEXT NOT NULL REFERENCES sessions(id),
    state TEXT NOT NULL CHECK (state IN ('waiting', 'designing', 'ready', 'failed')),
    revision INTEGER NOT NULL DEFAULT 1,
    words TEXT,
    choice TEXT,
    definition TEXT,
    preview BLOB,
    warnings TEXT NOT NULL DEFAULT '[]',
    problem TEXT,
    picked INTEGER NOT NULL DEFAULT 1,
    printed_by INTEGER REFERENCES users(id),
    printed_at TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX labels_by_session ON labels (session_id);

CREATE TABLE prints (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    by_user INTEGER NOT NULL REFERENCES users(id),
    request_id TEXT NOT NULL UNIQUE,
    label_ids TEXT NOT NULL,
    lm_jobs TEXT NOT NULL DEFAULT '[]',
    printed_ids TEXT NOT NULL DEFAULT '[]',
    next_chunk INTEGER NOT NULL DEFAULT 0,
    claimed_at TEXT,
    definitions TEXT NOT NULL DEFAULT '[]',
    state TEXT NOT NULL CHECK (state IN ('sending', 'printing', 'done', 'failed')),
    problem TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT
);
-- One print at a time for a session.
CREATE UNIQUE INDEX prints_one_live ON prints (session_id) WHERE state IN ('sending', 'printing');

-- Label designs may queue many at once (one per draft); readings stay one per group.
DROP INDEX jobs_one_live;
CREATE UNIQUE INDEX jobs_one_live ON jobs (kind, group_id)
    WHERE state IN ('queued', 'running') AND kind != 'label';
CREATE UNIQUE INDEX jobs_one_label ON jobs (draft_id)
    WHERE kind = 'label' AND state IN ('queued', 'running');
