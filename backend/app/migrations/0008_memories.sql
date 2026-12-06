CREATE TABLE memories (
    id TEXT PRIMARY KEY,
    source_fact_id TEXT NOT NULL UNIQUE REFERENCES fact_events(id),
    source_record_id TEXT NOT NULL REFERENCES records(id),
    source_digest TEXT NOT NULL,
    current_version INTEGER NOT NULL CHECK (current_version >= 1),
    state TEXT NOT NULL CHECK (state IN ('confirmed', 'deleted')),
    created_action_id TEXT NOT NULL REFERENCES actions(id),
    deleted_action_id TEXT REFERENCES actions(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT
);
CREATE TABLE memory_versions (
    memory_id TEXT NOT NULL REFERENCES memories(id),
    version INTEGER NOT NULL CHECK (version >= 1),
    kind TEXT NOT NULL CHECK (kind IN ('stable_preference','goal_background','contextual_correction')),
    content TEXT,
    scope TEXT NOT NULL CHECK (scope IN ('global','goal')),
    goal_id TEXT REFERENCES goals(id),
    context TEXT,
    action_id TEXT NOT NULL REFERENCES actions(id),
    created_at TEXT NOT NULL,
    redacted INTEGER NOT NULL DEFAULT 0 CHECK (redacted IN (0,1)),
    PRIMARY KEY (memory_id, version),
    CHECK ((scope='global' AND goal_id IS NULL) OR (scope='goal' AND goal_id IS NOT NULL)),
    CHECK (kind!='goal_background' OR scope='goal'),
    CHECK ((redacted=1 AND content IS NULL AND context IS NULL) OR
        (redacted=0 AND content IS NOT NULL AND length(trim(content)) BETWEEN 1 AND 1000 AND
        ((kind='contextual_correction' AND context IS NOT NULL AND length(trim(context)) BETWEEN 1 AND 500) OR
        (kind!='contextual_correction' AND context IS NULL))))
);
CREATE INDEX memory_state_updated ON memories(state, updated_at DESC, id DESC);
