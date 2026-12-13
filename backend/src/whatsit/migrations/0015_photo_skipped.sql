-- A photo step can end `skipped` (sent on purpose to no one: a crop too small, another photo
-- purged), so the saver doesn't look for it in Homebox. SQLite can't change a CHECK with ALTER,
-- so the table is rebuilt.
CREATE TABLE save_steps_new (
    draft_id TEXT NOT NULL REFERENCES drafts(id),
    step TEXT NOT NULL,
    homebox_id TEXT,
    marker TEXT,
    outcome TEXT NOT NULL CHECK (outcome IN ('started', 'done', 'skipped')),
    attempts INTEGER NOT NULL DEFAULT 0,
    started_at TEXT,
    finished_at TEXT,
    PRIMARY KEY (draft_id, step)
);
INSERT INTO save_steps_new (draft_id, step, homebox_id, marker, outcome, attempts, started_at,
                            finished_at)
    SELECT draft_id, step, homebox_id, marker, outcome, attempts, started_at, finished_at
    FROM save_steps;
DROP TABLE save_steps;
ALTER TABLE save_steps_new RENAME TO save_steps;
