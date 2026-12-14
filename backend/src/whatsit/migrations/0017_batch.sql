ALTER TABLE sessions ADD COLUMN ai_mode TEXT NOT NULL DEFAULT 'continuous'
    CHECK (ai_mode IN ('continuous', 'batch'));
ALTER TABLE sessions ADD COLUMN deleted_at TEXT;
