CREATE TABLE accounts (id BIGINT PRIMARY KEY, category BIGINT);
CREATE TABLE events (owner_id BIGINT NOT NULL REFERENCES accounts, amount BIGINT);

INSERT INTO accounts
SELECT id, id % 2 FROM generate_series(1, 8192) AS ids(id);

INSERT INTO events
SELECT id, CASE WHEN id % 5 = 0 THEN NULL ELSE id % 100 END
FROM generate_series(1, 8192) AS ids(id);
