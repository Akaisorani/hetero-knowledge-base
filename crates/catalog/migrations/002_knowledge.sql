CREATE TABLE knowledge_generations (
    generation INTEGER PRIMARY KEY CHECK (generation > 0),
    state TEXT NOT NULL CHECK (state IN ('building', 'ready', 'failed')),
    snapshot TEXT NOT NULL,
    error TEXT
);
CREATE TABLE knowledge_state (
    key TEXT PRIMARY KEY NOT NULL,
    value TEXT NOT NULL
);
CREATE TABLE knowledge_objects (
    generation INTEGER NOT NULL REFERENCES knowledge_generations(generation),
    object_id TEXT NOT NULL,
    source_id TEXT NOT NULL REFERENCES sources(source_id),
    object_json TEXT NOT NULL,
    PRIMARY KEY (generation, object_id)
);
CREATE TABLE conversations (
    conv_id TEXT PRIMARY KEY NOT NULL,
    file_id TEXT NOT NULL REFERENCES files(file_id) ON DELETE CASCADE,
    title TEXT NOT NULL
);
CREATE TABLE messages (
    message_id TEXT PRIMARY KEY NOT NULL,
    conv_id TEXT NOT NULL REFERENCES conversations(conv_id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT,
    source_ref TEXT NOT NULL
);
CREATE INDEX knowledge_by_source ON knowledge_objects(source_id, generation);
