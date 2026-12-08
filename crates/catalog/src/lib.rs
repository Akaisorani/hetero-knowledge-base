use std::{path::Path, time::Duration};

use anyhow::{Result, bail};
use rusqlite::Connection;

pub const SCHEMA_VERSION: i64 = 3;
const INITIAL_SCHEMA: &str = include_str!("../migrations/001_initial.sql");

/// Open the authoritative local catalog and apply atomic, versioned migrations.
pub fn open(path: &Path) -> Result<Connection> {
    let mut connection = Connection::open(path)?;
    connection.busy_timeout(Duration::from_secs(5))?;
    connection.pragma_update(None, "foreign_keys", "ON")?;
    let version: i64 = connection.pragma_query_value(None, "user_version", |r| r.get(0))?;
    if version > SCHEMA_VERSION {
        bail!("catalog schema {version} is newer than supported schema {SCHEMA_VERSION}");
    }
    if version == 0 {
        let transaction = connection.transaction()?;
        transaction.execute_batch(INITIAL_SCHEMA)?;
        transaction.pragma_update(None, "user_version", 1)?;
        transaction.commit()?;
    }
    if version < 2 {
        let transaction = connection.transaction()?;
        transaction.execute_batch(include_str!("../migrations/002_knowledge.sql"))?;
        transaction.pragma_update(None, "user_version", 2)?;
        transaction.commit()?;
    }
    if version < 3 {
        let transaction = connection.transaction()?;
        transaction.execute_batch(include_str!("../migrations/003_source_activity.sql"))?;
        transaction.pragma_update(None, "user_version", 3)?;
        transaction.commit()?;
    }
    connection.pragma_update(None, "journal_mode", "WAL")?;
    Ok(connection)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn upgrade_v1_preserves_existing_catalog_data() -> Result<()> {
        let directory = tempfile::tempdir()?;
        let path = directory.path().join("catalog.db");
        {
            let connection = Connection::open(&path)?;
            connection.execute_batch(INITIAL_SCHEMA)?;
            connection.execute(
                "INSERT INTO sources VALUES ('existing','fixture','fixture://old',1)",
                [],
            )?;
            connection.pragma_update(None, "user_version", 1)?;
        }
        let connection = open(&path)?;
        assert_eq!(
            connection.query_row("SELECT source_id FROM sources", [], |r| r
                .get::<_, String>(0))?,
            "existing"
        );
        assert_eq!(
            connection.query_row("SELECT count(*) FROM knowledge_generations", [], |r| r
                .get::<_, i64>(0))?,
            0
        );
        Ok(())
    }

    #[test]
    fn restart_preserves_records_and_schema() -> Result<()> {
        let directory = tempfile::tempdir()?;
        let path = directory.path().join("catalog.db");
        {
            let db = open(&path)?;
            db.execute(
                "INSERT INTO sources VALUES ('S1', 'fixture', 'fixture://test', 1)",
                [],
            )?;
        }
        let db = open(&path)?;
        let id: String = db.query_row("SELECT source_id FROM sources", [], |r| r.get(0))?;
        assert_eq!(id, "S1");
        assert_eq!(
            db.pragma_query_value(None, "user_version", |r| r.get::<_, i64>(0))?,
            SCHEMA_VERSION
        );
        Ok(())
    }

    #[test]
    fn newer_catalog_is_rejected_without_downgrade() -> Result<()> {
        let directory = tempfile::tempdir()?;
        let path = directory.path().join("catalog.db");
        {
            let db = Connection::open(&path)?;
            db.pragma_update(None, "user_version", 999)?;
        }
        assert!(open(&path).is_err());
        let db = Connection::open(&path)?;
        assert_eq!(
            db.pragma_query_value(None, "user_version", |r| r.get::<_, i64>(0))?,
            999
        );
        Ok(())
    }

    #[test]
    fn failed_initial_migration_leaves_no_partial_tables() -> Result<()> {
        let directory = tempfile::tempdir()?;
        let path = directory.path().join("catalog.db");
        {
            let db = Connection::open(&path)?;
            // Simulate an unversioned, incompatible database. The migration creates
            // sources before failing on files; the transaction must undo sources.
            db.execute("CREATE TABLE files (legacy_id INTEGER)", [])?;
        }
        assert!(open(&path).is_err());
        let db = Connection::open(&path)?;
        let sources: i64 = db.query_row(
            "SELECT count(*) FROM sqlite_master WHERE name = 'sources'",
            [],
            |row| row.get(0),
        )?;
        assert_eq!(sources, 0);
        assert_eq!(
            db.pragma_query_value(None, "user_version", |row| row.get::<_, i64>(0))?,
            0
        );
        Ok(())
    }
}
