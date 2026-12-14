//! Durable results for individual, decoded speech windows.
use std::{fs, path::Path, time::Duration};

use anyhow::{Context, Result, ensure};
use rusqlite::{Connection, OptionalExtension, params};

use crate::{
    ingestion::is_link,
    media::Cue,
    model::{FileRecord, hash},
};

const FILE: &str = "speech-windows.sqlite3";
const SCHEMA: &str = "CREATE TABLE IF NOT EXISTS windows(
    source TEXT NOT NULL,
    recording TEXT NOT NULL,
    start_ms INTEGER NOT NULL,
    length_ms INTEGER NOT NULL,
    decoder TEXT NOT NULL,
    pcm TEXT NOT NULL,
    cues TEXT NOT NULL,
    PRIMARY KEY(source,recording,start_ms)
);";

pub(crate) struct Checkpoints {
    db: Connection,
    source: String,
}

impl Checkpoints {
    pub(crate) fn open(root: &Path, source: &str, create: bool) -> Result<Option<Self>> {
        let path = root.join(FILE);
        if path.try_exists()? {
            ensure!(
                !is_link(&fs::symlink_metadata(&path)?),
                "invalid speech checkpoint file"
            );
        } else if !create {
            return Ok(None);
        }
        let db = Connection::open(path)?;
        db.busy_timeout(Duration::from_secs(5))?;
        db.pragma_update(None, "journal_mode", "WAL")?;
        db.pragma_update(None, "synchronous", "FULL")?;
        db.pragma_update(None, "secure_delete", true)?;
        db.execute_batch(SCHEMA)?;
        Ok(Some(Self {
            db,
            source: source.into(),
        }))
    }

    pub(crate) fn recording(path: &Path) -> Result<String> {
        Ok(hash(
            path.to_str()
                .context("non-Unicode recording path")?
                .as_bytes(),
        ))
    }

    pub(crate) fn get(
        &self,
        recording: &str,
        start: u64,
        length: u64,
        decoder: &str,
        pcm: &str,
    ) -> Result<Option<Vec<Cue>>> {
        let cues=self.db.query_row("SELECT cues FROM windows
            WHERE source=?1 AND recording=?2 AND start_ms=?3 AND length_ms=?4 AND decoder=?5 AND pcm=?6",
            params![self.source,recording,start as i64,length as i64,decoder,pcm], |row|row.get::<_,String>(0)).optional()?;
        Ok(cues
            .and_then(|body| serde_json::from_str::<Vec<Cue>>(&body).ok())
            .filter(|items| {
                items.iter().all(|cue| {
                    cue.start >= start && cue.end > cue.start && cue.end <= start + length
                })
            }))
    }

    pub(crate) fn put(
        &self,
        recording: &str,
        start: u64,
        length: u64,
        decoder: &str,
        pcm: &str,
        cues: &[Cue],
    ) -> Result<()> {
        let body = serde_json::to_string(cues)?;
        ensure!(
            body.len() <= 768 * 1024,
            "speech checkpoint exceeds text budget"
        );
        self.db.execute(
            "INSERT OR REPLACE INTO windows VALUES (?1,?2,?3,?4,?5,?6,?7)",
            params![
                self.source,
                recording,
                start as i64,
                length as i64,
                decoder,
                pcm,
                body
            ],
        )?;
        Ok(())
    }

    pub(crate) fn trim(&self, recording: &str, duration: u64) -> Result<()> {
        self.db.execute(
            "DELETE FROM windows WHERE source=?1 AND recording=?2 AND start_ms>=?3",
            params![self.source, recording, duration as i64],
        )?;
        Ok(())
    }

    pub(crate) fn retain(mut self, files: &[FileRecord]) -> Result<()> {
        let tx = self.db.transaction()?;
        tx.execute_batch("CREATE TEMP TABLE present(recording TEXT PRIMARY KEY)")?;
        {
            let mut insert = tx.prepare("INSERT OR IGNORE INTO present VALUES (?1)")?;
            for file in files {
                let path = Path::new(&file.path);
                if crate::media::format(path).is_some() {
                    insert.execute([Self::recording(path)?])?;
                }
            }
        }
        tx.execute("DELETE FROM windows WHERE source=?1 AND recording NOT IN (SELECT recording FROM present)",[&self.source])?;
        tx.commit()?;
        Ok(())
    }
}

pub(crate) fn forget(root: &Path, source: &str) -> Result<()> {
    if let Some(cache) = Checkpoints::open(root, source, false)? {
        cache
            .db
            .execute("DELETE FROM windows WHERE source=?1", [source])?;
        cache.db.execute_batch("PRAGMA wal_checkpoint(TRUNCATE)")?;
    }
    Ok(())
}
