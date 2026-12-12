ALTER TABLE drafts ADD COLUMN approved_by INTEGER REFERENCES users(id);
ALTER TABLE drafts ADD COLUMN approved_at TEXT;
ALTER TABLE drafts ADD COLUMN saved_at TEXT;
ALTER TABLE drafts ADD COLUMN problem TEXT;
ALTER TABLE drafts ADD COLUMN crop TEXT;
ALTER TABLE drafts ADD COLUMN homebox_id TEXT;

CREATE TABLE save_steps (
    draft_id TEXT NOT NULL REFERENCES drafts(id),
    step TEXT NOT NULL,
    homebox_id TEXT,
    marker TEXT,
    outcome TEXT NOT NULL CHECK (outcome IN ('started', 'done')),
    attempts INTEGER NOT NULL DEFAULT 0,
    started_at TEXT,
    finished_at TEXT,
    PRIMARY KEY (draft_id, step)
);

ALTER TABLE photos ADD COLUMN purged_at TEXT;
