CREATE TABLE time_profiles (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    settings_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE time_sources (
    id TEXT PRIMARY KEY,
    origin_key TEXT UNIQUE,
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('course', 'work', 'rest')),
    enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
    coverage_from TEXT NOT NULL,
    coverage_until TEXT NOT NULL,
    requires_coverage INTEGER NOT NULL CHECK (requires_coverage IN (0, 1)),
    origin TEXT NOT NULL,
    notes_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE time_rules (
    id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES time_sources(id) ON DELETE CASCADE,
    rule_key TEXT NOT NULL,
    definition_json TEXT NOT NULL,
    UNIQUE (source_id, rule_key)
);
