//! Local bounded, versioned physical-plan observations. Neither SQL nor
//! results are stored. Ineligible plans never become eligible through learning.
use super::*;
use rusqlite::{Connection, OpenFlags, params};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::path::PathBuf;
use std::sync::{Mutex, OnceLock};

#[derive(Default, Clone, Copy, Debug, serde::Serialize)]
struct History {
    samples: usize,
    median_us: u64,
    median_rows: u64,
    median_boundary_us: u64,
}
impl History {
    fn predict(&self, prior: u64) -> u64 {
        if self.samples < 3 {
            return prior;
        }
        // Limit influence of stalls and stale observations.
        self.median_us
            .clamp(prior / 8, prior.saturating_mul(8).max(1000))
    }
}
pub(super) struct Trial {
    path: PathBuf,
    id: String,
    warm: bool,
}

fn recent() -> &'static Mutex<BTreeSet<String>> {
    static SEEN: OnceLock<Mutex<BTreeSet<String>>> = OnceLock::new();
    SEEN.get_or_init(Default::default)
}
impl Trial {
    pub(super) fn new(
        data: &Path,
        sql: &str,
        params: &[Value],
        plan: &SqlPlan,
        estimate: &impl serde::Serialize,
    ) -> Option<Self> {
        if std::env::var("KB_SQL_LEARNING").as_deref() == Ok("off")
            || !data.join(".knowledge-workspace").is_file()
        {
            return None;
        }
        let mut h = Sha256::new();
        for s in [
            env!("CARGO_PKG_VERSION"),
            data.to_str()?,
            sql,
            &serde_json::to_string(params).ok()?,
            &plan.physical_text,
            &serde_json::to_string(estimate).ok()?,
        ] {
            h.update((s.len() as u64).to_le_bytes());
            h.update(s);
        }
        let id = format!("{:x}", h.finalize());
        let warm = recent().lock().ok()?.contains(&id);
        Some(Self {
            path: data.join("plan-feedback.sqlite3"),
            id,
            warm,
        })
    }
    fn open(&self, write: bool) -> Result<Connection> {
        let flags = if write {
            OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_CREATE
        } else {
            OpenFlags::SQLITE_OPEN_READ_ONLY
        };
        let db = Connection::open_with_flags(&self.path, flags | OpenFlags::SQLITE_OPEN_NOFOLLOW)?;
        db.busy_timeout(Duration::from_millis(5))?;
        Ok(db)
    }
    fn history(&self) -> Result<History> {
        let db = self.open(false)?;
        let mut stmt=db.prepare("SELECT elapsed,output,boundary FROM observations WHERE plan=? AND warm=? AND seen>unixepoch()-604800 ORDER BY seq DESC LIMIT 9")?;
        let points = stmt
            .query_map(params![self.id, self.warm], |r| {
                Ok([
                    r.get::<_, i64>(0)? as u64,
                    r.get::<_, i64>(1)? as u64,
                    r.get::<_, i64>(2)? as u64,
                ])
            })?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        let median = |i: usize| {
            let mut xs = points.iter().map(|v| v[i]).collect::<Vec<_>>();
            xs.sort_unstable();
            xs.get(xs.len() / 2).copied().unwrap_or_default()
        };
        Ok(History {
            samples: points.len(),
            median_us: median(0),
            median_rows: median(1),
            median_boundary_us: median(2),
        })
    }
    pub(super) fn record(&self, us: u64, rows: usize, boundary_us: u64) -> Result<()> {
        if let Ok(mut s) = recent().lock() {
            if s.len() >= 512 {
                s.clear()
            }
            s.insert(self.id.clone());
        }
        let mut db = self.open(true)?;
        let tx = db.transaction()?;
        tx.execute_batch("CREATE TABLE IF NOT EXISTS observations(seq INTEGER PRIMARY KEY,plan TEXT,warm INTEGER,elapsed INTEGER,output INTEGER,boundary INTEGER,seen INTEGER);
        CREATE INDEX IF NOT EXISTS recent ON observations(plan,warm,seq);")?;
        tx.execute("INSERT INTO observations(plan,warm,elapsed,output,boundary,seen) VALUES(?,?,?,?,?,unixepoch())",params![self.id,self.warm,us as i64,rows as i64,boundary_us as i64])?;
        tx.execute("DELETE FROM observations WHERE seq<=(SELECT max(seq)-4096 FROM observations) OR seen<=unixepoch()-604800",[])?;
        tx.commit()?;
        Ok(())
    }
}
pub(super) fn prediction(
    plan: &PreparedAgentQuery,
    estimate: u64,
    report: &mut Value,
) -> (u64, usize) {
    let Some(t) = &plan.trial else {
        return (estimate, 0);
    };
    let history = t.history().unwrap_or_default();
    let score = history.predict(estimate);
    report["feedback"] = json!({"history":history,"process_repeat":t.warm,"predicted_us":score});
    (score, history.samples)
}
pub(super) fn alternative(a: (u64, usize), b: (u64, usize)) -> bool {
    if a.1 < 3 && b.1 < 3 {
        return b.0 < a.0;
    }
    // Require a meaningful margin once empirical timing is used.
    (b.0 as f64) * 1.15 < a.0 as f64
}

#[test]
fn bounded_private_history() {
    let tmp = tempfile::tempdir().unwrap();
    let mut t = Trial {
        path: tmp.path().join("test.db"),
        id: "abc".into(),
        warm: false,
    };
    for v in [50, 55] {
        t.record(v, 7, 12).unwrap()
    }
    assert_eq!(t.history().unwrap().predict(200), 200);
    t.record(100000, 8, 10).unwrap();
    assert_eq!(t.history().unwrap().predict(200), 55);
    assert!(alternative((200, 0), (55, 3)));
    assert!(!alternative((60, 3), (55, 3)));
    t.warm = true;
    assert_eq!(t.history().unwrap().samples, 0);
    t.record(2, 2, 1).unwrap();
    t.open(true)
        .unwrap()
        .execute("UPDATE observations SET seen=0", [])
        .unwrap();
    assert_eq!(t.history().unwrap().samples, 0);
}
