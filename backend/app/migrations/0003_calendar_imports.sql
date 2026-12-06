CREATE TABLE calendar_imports (
    source_id TEXT PRIMARY KEY REFERENCES time_sources(id) ON DELETE CASCADE,
    state_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
