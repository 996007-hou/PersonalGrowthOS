CREATE TABLE records (
    id TEXT PRIMARY KEY,
    goal_id TEXT REFERENCES goals(id),
    task_id TEXT REFERENCES tasks(id),
    raw_text TEXT NOT NULL CHECK (length(trim(raw_text)) > 0),
    occurred_on TEXT,
    timezone TEXT NOT NULL CHECK (timezone = 'Asia/Shanghai'),
    captured_at TEXT NOT NULL,
    analysis_status TEXT NOT NULL CHECK (analysis_status IN ('pending', 'analyzed', 'failed'))
);
CREATE INDEX records_captured ON records(captured_at DESC, id);
CREATE INDEX records_goal ON records(goal_id, captured_at);

CREATE TABLE fact_events (
    id TEXT PRIMARY KEY,
    record_id TEXT NOT NULL UNIQUE REFERENCES records(id),
    goal_id TEXT REFERENCES goals(id),
    task_id TEXT REFERENCES tasks(id),
    occurred_on TEXT,
    timezone TEXT NOT NULL CHECK (timezone = 'Asia/Shanghai'),
    duration_minutes INTEGER CHECK (duration_minutes BETWEEN 0 AND 1440),
    statement TEXT NOT NULL CHECK (length(trim(statement)) > 0),
    task_status TEXT NOT NULL CHECK (task_status IN ('keep', 'in_progress', 'done')),
    confirmed_action_id TEXT NOT NULL REFERENCES actions(id),
    valid INTEGER NOT NULL CHECK (valid IN (0, 1)),
    CHECK (task_id IS NULL OR goal_id IS NOT NULL),
    CHECK (task_id IS NOT NULL OR task_status = 'keep')
);
CREATE INDEX facts_date ON fact_events(occurred_on, valid);
CREATE INDEX facts_goal ON fact_events(goal_id, valid);
