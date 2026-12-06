ALTER TABLE records ADD COLUMN supersedes_record_id TEXT REFERENCES records(id);
ALTER TABLE records ADD COLUMN revision_action_id TEXT REFERENCES actions(id);
CREATE UNIQUE INDEX records_one_successor ON records(supersedes_record_id)
    WHERE supersedes_record_id IS NOT NULL;
