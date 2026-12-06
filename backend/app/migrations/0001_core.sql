CREATE TABLE app_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    revision INTEGER NOT NULL CHECK (revision >= 0)
);
INSERT INTO app_state VALUES (1, 0);

CREATE TABLE actions (
    id TEXT PRIMARY KEY,
    request_key TEXT NOT NULL UNIQUE,
    request_hash TEXT NOT NULL,
    kind TEXT NOT NULL,
    revision_before INTEGER NOT NULL,
    revision_after INTEGER NOT NULL,
    result_json TEXT NOT NULL,
    undo_patch TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE goals (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    deadline TEXT NOT NULL,
    timezone TEXT NOT NULL,
    success_criteria TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('active', 'completed', 'archived')),
    current_plan_version_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (id, current_plan_version_id) REFERENCES plan_versions(goal_id, id)
        DEFERRABLE INITIALLY DEFERRED
);

CREATE TABLE tasks (
    id TEXT PRIMARY KEY,
    goal_id TEXT NOT NULL REFERENCES goals(id),
    title TEXT NOT NULL,
    task_type TEXT NOT NULL,
    estimated_minutes INTEGER NOT NULL CHECK (estimated_minutes > 0),
    remaining_minutes INTEGER CHECK (remaining_minutes > 0),
    estimate_source TEXT NOT NULL,
    priority INTEGER NOT NULL CHECK (priority BETWEEN 1 AND 5),
    status TEXT NOT NULL CHECK (status IN ('todo', 'in_progress', 'done', 'dropped')),
    due_on TEXT,
    UNIQUE (goal_id, id)
);
CREATE INDEX tasks_goal_status ON tasks(goal_id, status);

CREATE TABLE task_dependencies (
    goal_id TEXT NOT NULL REFERENCES goals(id),
    task_id TEXT NOT NULL,
    predecessor_id TEXT NOT NULL,
    PRIMARY KEY (task_id, predecessor_id),
    CHECK (task_id != predecessor_id),
    FOREIGN KEY (goal_id, task_id) REFERENCES tasks(goal_id, id),
    FOREIGN KEY (goal_id, predecessor_id) REFERENCES tasks(goal_id, id)
);

CREATE TABLE availability_days (
    local_date TEXT NOT NULL,
    timezone TEXT NOT NULL,
    available_minutes INTEGER NOT NULL CHECK (available_minutes BETWEEN 0 AND 1440),
    source TEXT NOT NULL,
    PRIMARY KEY (local_date, timezone)
);

CREATE TABLE plan_versions (
    id TEXT PRIMARY KEY,
    goal_id TEXT NOT NULL REFERENCES goals(id),
    version INTEGER NOT NULL CHECK (version > 0),
    parent_version_id TEXT,
    snapshot_json TEXT NOT NULL,
    reason TEXT NOT NULL,
    action_id TEXT NOT NULL REFERENCES actions(id),
    created_at TEXT NOT NULL,
    UNIQUE (goal_id, version),
    UNIQUE (goal_id, id),
    FOREIGN KEY (goal_id, parent_version_id) REFERENCES plan_versions(goal_id, id)
);
CREATE TRIGGER immutable_plan_update BEFORE UPDATE ON plan_versions
BEGIN SELECT RAISE(ABORT, 'Plan versions are immutable'); END;
CREATE TRIGGER immutable_plan_delete BEFORE DELETE ON plan_versions
BEGIN SELECT RAISE(ABORT, 'Plan versions are immutable'); END;

CREATE TABLE proposals (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN
        ('needs_input', 'pending', 'applied', 'rejected', 'superseded', 'expired')),
    base_revision INTEGER NOT NULL CHECK (base_revision >= 0),
    source_record_id TEXT,
    options_json TEXT NOT NULL,
    missing_fields_json TEXT NOT NULL,
    selected_option_id TEXT,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);
