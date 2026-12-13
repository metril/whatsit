ALTER TABLE drafts ADD COLUMN duplicates TEXT NOT NULL DEFAULT '[]';
ALTER TABLE drafts ADD COLUMN dismissed TEXT NOT NULL DEFAULT '[]';
ALTER TABLE drafts ADD COLUMN checked_rev INTEGER;
ALTER TABLE drafts ADD COLUMN checked_by INTEGER REFERENCES users(id);
ALTER TABLE drafts ADD COLUMN target_id TEXT;
ALTER TABLE drafts ADD COLUMN target_name TEXT;
ALTER TABLE drafts ADD COLUMN add_quantity INTEGER NOT NULL DEFAULT 0;
ALTER TABLE drafts ADD COLUMN approved_how TEXT CHECK (approved_how IN ('one', 'sure', 'auto'));
ALTER TABLE drafts ADD COLUMN note TEXT;
