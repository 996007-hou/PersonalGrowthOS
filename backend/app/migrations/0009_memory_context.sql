ALTER TABLE memories ADD COLUMN disabled INTEGER NOT NULL DEFAULT 0 CHECK (disabled IN (0,1));
ALTER TABLE memory_versions ADD COLUMN original_misunderstanding TEXT;
