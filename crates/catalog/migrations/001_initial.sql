CREATE TABLE sources (
    source_id TEXT PRIMARY KEY NOT NULL,
    kind TEXT NOT NULL,
    root_uri TEXT NOT NULL UNIQUE,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1))
);

CREATE TABLE files (
    file_id TEXT PRIMARY KEY NOT NULL,
    source_id TEXT NOT NULL REFERENCES sources(source_id),
    path TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version > 0),
    status TEXT NOT NULL CHECK (status IN ('pending', 'ready', 'deleted', 'failed')),
    UNIQUE (source_id, path)
);

CREATE TABLE documents (
    doc_id TEXT PRIMARY KEY NOT NULL,
    file_id TEXT NOT NULL REFERENCES files(file_id) ON DELETE CASCADE,
    document_type TEXT NOT NULL,
    title TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version > 0)
);

CREATE TABLE chunks (
    chunk_id TEXT PRIMARY KEY NOT NULL,
    doc_id TEXT NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
    start_line INTEGER NOT NULL CHECK (start_line > 0),
    end_line INTEGER NOT NULL CHECK (end_line >= start_line),
    text_hash TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version > 0),
    UNIQUE (doc_id, ordinal)
);

-- object_id is a stable application ID. It intentionally has no engine-internal FK.
-- Jobs survive catalog object deletion so that derived indexes can be reclaimed.
CREATE TABLE index_jobs (
    job_id TEXT PRIMARY KEY NOT NULL,
    object_id TEXT NOT NULL,
    target_engine TEXT NOT NULL,
    operation TEXT NOT NULL CHECK (operation IN ('upsert', 'delete')),
    version INTEGER NOT NULL CHECK (version > 0),
    state TEXT NOT NULL CHECK (state IN ('pending', 'running', 'succeeded', 'failed')),
    retries INTEGER NOT NULL DEFAULT 0 CHECK (retries >= 0),
    error TEXT,
    UNIQUE (object_id, target_engine, operation, version)
);

CREATE TABLE index_versions (
    engine TEXT PRIMARY KEY NOT NULL,
    active_generation INTEGER NOT NULL CHECK (active_generation >= 0),
    status TEXT NOT NULL CHECK (status IN ('building', 'ready', 'failed'))
);

CREATE INDEX files_by_source ON files(source_id);
CREATE INDEX documents_by_file ON documents(file_id);
CREATE INDEX chunks_by_document ON chunks(doc_id);
CREATE INDEX jobs_by_state ON index_jobs(state, target_engine);
