CREATE TABLE record_analysis_requests (
    id TEXT PRIMARY KEY,
    record_id TEXT NOT NULL REFERENCES records(id),
    source_digest TEXT NOT NULL,
    base_revision INTEGER NOT NULL CHECK (base_revision >= 0),
    mode TEXT NOT NULL CHECK (mode = 'local_rules'),
    state TEXT NOT NULL CHECK (state IN ('queued','ready','failed','stale','superseded')),
    result_json TEXT,
    error_code TEXT,
    action_id TEXT NOT NULL REFERENCES actions(id),
    created_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX record_analysis_latest ON record_analysis_requests(record_id, created_at DESC, id DESC);
