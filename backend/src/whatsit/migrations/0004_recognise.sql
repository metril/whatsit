CREATE TABLE jobs (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    group_id TEXT NOT NULL REFERENCES photo_groups(id),
    version INTEGER NOT NULL,
    person_id INTEGER REFERENCES users(id),
    state TEXT NOT NULL CHECK (state IN ('queued', 'running', 'done', 'failed', 'superseded')),
    asked INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    run_after TEXT,
    problem TEXT,
    photo_ids TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    finished_at TEXT
);
-- Never two live jobs for one group.
CREATE UNIQUE INDEX jobs_one_live ON jobs (kind, group_id) WHERE state IN ('queued', 'running');
CREATE INDEX jobs_by_group ON jobs (group_id);

CREATE TABLE drafts (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    group_id TEXT NOT NULL REFERENCES photo_groups(id),
    job_id TEXT REFERENCES jobs(id),
    position INTEGER NOT NULL,
    ai_value TEXT,
    value TEXT NOT NULL,
    photo_id TEXT,
    box TEXT,
    checks TEXT NOT NULL DEFAULT '[]',
    state TEXT NOT NULL DEFAULT 'ready',
    touched_at TEXT,
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE INDEX drafts_by_session ON drafts (session_id, position);
CREATE INDEX drafts_by_group ON drafts (group_id);

-- Money is whole millionths of a dollar.
CREATE TABLE ai_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id INTEGER REFERENCES users(id),
    group_id TEXT,
    task TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('reserved', 'settled', 'lost')),
    reserved_micro INTEGER NOT NULL,
    cost_micro INTEGER NOT NULL DEFAULT 0,
    priced INTEGER NOT NULL DEFAULT 1,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    ms INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX ai_usage_by_month ON ai_usage (created_at);

CREATE TABLE collection_tags (
    collection_id TEXT PRIMARY KEY,
    tags TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);
