-- A source owns at most one current scan. Generation publication and its
-- success timestamp commit together. Legacy sources start without a history.
CREATE TABLE IF NOT EXISTS source_activity (
    source_id TEXT PRIMARY KEY NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
    phase TEXT NOT NULL CHECK (phase IN ('scanning','building','failed','succeeded')),
    last_attempt_utc TEXT NOT NULL,
    last_success_utc TEXT,
    last_success_generation INTEGER,
    pending_generation INTEGER,
    last_error TEXT
);
