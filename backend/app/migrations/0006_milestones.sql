CREATE TABLE milestones (
    id TEXT PRIMARY KEY,
    goal_id TEXT NOT NULL REFERENCES goals(id),
    title TEXT NOT NULL CHECK (length(trim(title)) > 0),
    expected_outcome TEXT NOT NULL CHECK (length(trim(expected_outcome)) > 0),
    acceptance_criteria TEXT NOT NULL CHECK (length(trim(acceptance_criteria)) > 0),
    due_on TEXT,
    status TEXT NOT NULL CHECK (status IN ('open', 'accepted')),
    latest_review_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (id, latest_review_id) REFERENCES milestone_reviews(milestone_id, id)
        DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX milestones_goal ON milestones(goal_id, created_at, id);

CREATE TABLE milestone_evidence (
    milestone_id TEXT NOT NULL REFERENCES milestones(id),
    fact_id TEXT NOT NULL REFERENCES fact_events(id),
    achievement TEXT NOT NULL CHECK (length(trim(achievement)) > 0),
    unfinished TEXT NOT NULL,
    active INTEGER NOT NULL CHECK (active IN (0, 1)),
    action_id TEXT NOT NULL REFERENCES actions(id),
    PRIMARY KEY (milestone_id, fact_id)
);

CREATE TABLE milestone_reviews (
    id TEXT PRIMARY KEY,
    milestone_id TEXT NOT NULL REFERENCES milestones(id),
    decision TEXT NOT NULL CHECK (decision IN ('accepted', 'reopened')),
    note TEXT NOT NULL CHECK (length(trim(note)) > 0),
    snapshot_json TEXT NOT NULL,
    action_id TEXT NOT NULL REFERENCES actions(id),
    created_at TEXT NOT NULL,
    UNIQUE (milestone_id, id)
);
CREATE INDEX milestone_review_history ON milestone_reviews(milestone_id, created_at DESC, id);
