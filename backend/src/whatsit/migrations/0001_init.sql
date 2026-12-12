CREATE TABLE settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    encrypted INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    issuer TEXT NOT NULL,
    subject TEXT NOT NULL,
    name TEXT NOT NULL,
    email TEXT,
    is_admin INTEGER NOT NULL DEFAULT 0,
    homebox_token TEXT,
    homebox_account TEXT,
    paperless_token TEXT,
    paperless_account TEXT,
    created_at TEXT NOT NULL,
    last_login_at TEXT,
    UNIQUE (issuer, subject)
);
