//! Private, version-checked handoffs. Routes are data, never executable instructions.
use super::*;
use crate::view::ReadView;
use anyhow::ensure;
use rusqlite::{Connection, OpenFlags, OptionalExtension, params};
use serde::{Deserialize, Serialize};

#[derive(Serialize, Deserialize, Clone)]
#[serde(deny_unknown_fields)]
struct Reference {
    object_id: String,
    file_version: i64,
}
#[derive(Serialize, Deserialize, Clone)]
struct Step {
    route: String,
    summary: String,
    next: String,
    evidence: Vec<Reference>,
    #[serde(default)]
    blocked: bool,
}
#[derive(Serialize, Deserialize, Default)]
struct Run {
    steps: Vec<Step>,
    state: String,
    family: String,
    revision: i64,
    // A cancellation is a stop signal, not the next milestone. Its proof can
    // supersede invalidated steps, even when the 32-step journal is full.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    cancellation: Option<Step>,
}

fn open(p: &Profile, write: bool) -> Result<Option<Connection>> {
    let path = p.data_dir.join("task-progress.sqlite3");
    if !write && !path.try_exists()? {
        return Ok(None);
    }
    let flags = if write {
        OpenFlags::SQLITE_OPEN_CREATE | OpenFlags::SQLITE_OPEN_READ_WRITE
    } else {
        OpenFlags::SQLITE_OPEN_READ_ONLY
    };
    let db = Connection::open_with_flags(path, flags | OpenFlags::SQLITE_OPEN_NOFOLLOW)?;
    db.busy_timeout(std::time::Duration::from_millis(250))?;
    if write {
        db.execute_batch("CREATE TABLE IF NOT EXISTS runs(scope TEXT NOT NULL,id TEXT NOT NULL,revision INTEGER NOT NULL,family TEXT NOT NULL,state TEXT NOT NULL,body TEXT NOT NULL,updated INTEGER NOT NULL,PRIMARY KEY(scope,id));
      CREATE INDEX IF NOT EXISTS recipes ON runs(scope,family,updated DESC);")?;
    }
    Ok(Some(db))
}

fn load(p: &Profile, scope: &str, id: &str) -> Result<Run> {
    let Some(db) = open(p, false)? else {
        return Ok(Run::default());
    };
    let body: Option<String> = db
        .query_row(
            "SELECT body FROM runs WHERE scope=? AND id=?",
            params![scope, id],
            |r| r.get(0),
        )
        .optional()?;
    Ok(match body {
        Some(s) => serde_json::from_str(&s)?,
        None => Run::default(),
    })
}
fn save(p: &Profile, scope: &str, id: &str, run: &Run) -> Result<()> {
    let mut db = open(p, true)?.unwrap();
    let tx = db.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
    let rev: i64 = tx
        .query_row(
            "SELECT revision FROM runs WHERE scope=? AND id=?",
            params![scope, id],
            |r| r.get(0),
        )
        .optional()?
        .unwrap_or(0);
    ensure!(rev == run.revision - 1, Fault("revision_conflict"));
    tx.execute(
        "INSERT OR REPLACE INTO runs VALUES(?,?,?,?,?,?,unixepoch())",
        params![
            scope,
            id,
            run.revision,
            run.family,
            run.state,
            serde_json::to_string(run)?
        ],
    )?;
    // Never evict an unfinished task to make space for a new task.
    tx.execute("DELETE FROM runs WHERE rowid IN (SELECT rowid FROM runs WHERE scope=? AND state NOT IN ('active','blocked') ORDER BY updated DESC,rowid DESC LIMIT -1 OFFSET 200)",[scope])?;
    ensure!(
        tx.query_row(
            "SELECT count(*) FROM runs WHERE scope=? AND state IN ('active','blocked')",
            [scope],
            |r| r.get::<_, i64>(0)
        )? <= 128,
        Fault("task_limit")
    );
    tx.commit()?;
    Ok(())
}
type Verified = BTreeSet<(String, i64)>;
async fn valid(
    p: &Profile,
    kb: Option<&Path>,
    view: &ReadView,
    steps: &[Step],
    seen: &mut Verified,
) -> usize {
    for (i, step) in steps.iter().enumerate() {
        for r in &step.evidence {
            let key = (r.object_id.clone(), r.file_version);
            if !seen.contains(&key) {
                if evidence(p, kb, view, &r.object_id, r.file_version)
                    .await
                    .is_err()
                {
                    return i;
                }
                seen.insert(key);
            }
        }
    }
    steps.len()
}
// A recent failed or cancelled run is a barrier. Never share the earlier task's facts,
// identifiers or text with a new task, only a verified sequence of route names.
async fn strategy(
    p: &Profile,
    kb: Option<&Path>,
    view: &ReadView,
    scope: &str,
    family: &str,
    progress: &[Step],
    seen: &mut Verified,
) -> Result<Value> {
    let bodies = {
        let Some(db) = open(p, false)? else {
            return Ok(Value::Null);
        };
        let mut stmt=db.prepare("SELECT body FROM runs WHERE scope=? AND family=? AND state NOT IN ('active','blocked') AND updated>unixepoch()-7776000 ORDER BY updated DESC,rowid DESC LIMIT 6")?;
        stmt.query_map(params![scope, family], |r| r.get::<_, String>(0))?
            .collect::<rusqlite::Result<Vec<_>>>()?
    };
    let completed = progress
        .iter()
        .filter(|s| !s.blocked)
        .map(|s| s.route.clone())
        .collect::<Vec<_>>();
    let mut recent = None;
    for body in bodies {
        let run: Run = serde_json::from_str(&body)?;
        if run.state != "success" {
            break;
        }
        let routes = run
            .steps
            .iter()
            .filter(|s| !s.blocked)
            .map(|s| s.route.clone())
            .collect::<Vec<_>>();
        if !routes.starts_with(&completed)
            || valid(p, kb, view, &run.steps, seen).await != run.steps.len()
        {
            continue;
        }
        // Don't let an older majority override a changed workflow. Even a
        // shorter, already completed path can mean the next step is obsolete.
        if routes.len() < 2 || routes.len() <= completed.len() {
            break;
        }
        if let Some(previous) = recent {
            if previous != routes {
                break;
            }
            return Ok(
                json!({"routes":routes,"remaining_routes":&routes[completed.len()..],
                "verified_tasks":2,"requires_new_evidence":true}),
            );
        }
        recent = Some(routes);
    }
    Ok(Value::Null)
}

pub(super) async fn dispatch(
    p: &Profile,
    kb: Option<&Path>,
    view: &ReadView,
    a: &Value,
    write: bool,
) -> Result<Value> {
    ensure!(
        p.allow_memory && p.allow_excerpts && (!write || p.allow_write),
        Fault("permission_denied")
    );
    let scope = crate::feedback::scope(p);
    let id = query_text(a, "task_id", 96)?;
    ensure!(crate::is_id(id), Fault("invalid_arguments"));
    let mut run = load(p, &scope, id)?;
    let family = a["family"].as_str().unwrap_or(&run.family).to_owned();
    ensure!(
        crate::is_id(&family) && (run.revision == 0 || run.family == family),
        Fault("invalid_arguments")
    );
    let mut seen = Verified::new();
    if run.state == "cancelled" {
        // Losing access to the withdrawal notice must never revive a cancelled
        // action or reveal earlier payment / booking instructions.
        ensure!(!write, Fault("revision_conflict"));
        let proof = run.cancellation.as_slice();
        let current = !proof.is_empty() && valid(p, kb, view, proof, &mut seen).await == 1;
        view.recheck(p)?;
        p.check_grant()?;
        return Ok(json!({"task_id":id,"family":family,"revision":run.revision,
          "state":"cancelled","steps":[],"resume_at":null,"next":null,"strategy":null,
          "cancellation":if current {run.cancellation.as_ref()} else {None}}));
    }
    let unfinished = matches!(run.state.as_str(), "active" | "blocked");
    if !write {
        let good = valid(p, kb, view, &run.steps, &mut seen).await;
        let stale = good < run.steps.len();
        let recipe = if !stale && (run.state == "active" || run.revision == 0) {
            strategy(p, kb, view, &scope, &family, &run.steps, &mut seen).await?
        } else {
            Value::Null
        };
        view.recheck(p)?;
        p.check_grant()?;
        // A still-valid milestone does not make its old proposed action current.
        // Preserve verified summaries but never hand off superseded instructions.
        for (i, step) in run.steps[..good].iter_mut().enumerate() {
            if stale || !unfinished || i + 1 != good {
                step.next.clear();
            }
        }
        let next = if unfinished && !stale {
            run.steps.last().map(|s| &s.next)
        } else {
            None
        };
        return Ok(json!({"task_id":id,"family":family,"revision":run.revision,
          "state":if stale{"recheck"}else if run.revision==0{"new"}else{run.state.as_str()},
          "steps":&run.steps[..good],"resume_at":good+1,"next":next,"strategy":recipe}));
    }
    ensure!(
        a["expected_revision"].as_i64() == Some(run.revision),
        Fault("revision_conflict")
    );
    let state = query_text(a, "state", 12)?;
    ensure!(
        matches!(
            state,
            "active" | "blocked" | "cancelled" | "success" | "failed"
        ),
        Fault("invalid_arguments")
    );
    if state == "cancelled" {
        ensure!(unfinished, Fault("revision_conflict"));
        ensure!(a.get("replace_from").is_none(), Fault("invalid_arguments"));
    } else {
        let good = valid(p, kb, view, &run.steps, &mut seen).await;
        if good < run.steps.len() {
            ensure!(
                a["replace_from"].as_u64() == Some(good as u64 + 1),
                Fault("stale_evidence")
            );
            run.steps.truncate(good);
        } else {
            ensure!(run.revision == 0 || unfinished, Fault("revision_conflict"));
            // A correction may invalidate downstream conclusions even when
            // the original receipt hasn't changed. Replace the whole suffix.
            if let Some(pos) = a.get("replace_from") {
                let pos = pos.as_u64().ok_or(Fault("invalid_arguments"))?;
                ensure!((1..=good as u64).contains(&pos), Fault("invalid_arguments"));
                run.steps.truncate(pos as usize - 1);
            }
        }
        ensure!(run.steps.len() < 32, Fault("invalid_arguments"));
    }
    let route = query_text(a, "route", 24)?;
    ensure!(
        matches!(
            route,
            "sql"
                | "vector"
                | "lexical"
                | "hybrid"
                | "prepared"
                | "contextual"
                | "graph"
                | "media"
                | "verify"
        ),
        Fault("invalid_arguments")
    );
    let refs: Vec<Reference> =
        serde_json::from_value(a["evidence"].clone()).map_err(|_| Fault("invalid_arguments"))?;
    ensure!(
        !refs.is_empty()
            && refs.len() <= 4
            && refs
                .iter()
                .all(|r| r.object_id.len() <= 160 && r.file_version > 0),
        Fault("invalid_arguments")
    );
    let next = if matches!(state, "active" | "blocked") {
        query_text(a, "next", 320)?
    } else {
        ""
    };
    let step = Step {
        route: route.to_owned(),
        summary: query_text(a, "summary", 512)?.to_owned(),
        next: next.to_owned(),
        evidence: refs,
        blocked: state == "blocked",
    };
    ensure!(
        valid(p, kb, view, std::slice::from_ref(&step), &mut seen).await == 1,
        Fault("stale_evidence")
    );
    if state == "cancelled" {
        run.cancellation = Some(step);
    } else {
        run.steps.push(step);
    }
    run.state = state.to_owned();
    run.family = family;
    run.revision += 1;
    view.recheck(p)?;
    p.check_grant()?;
    save(p, &scope, id, &run)?;
    Ok(json!({"revision":run.revision,"state":state,"steps_saved":run.steps.len()}))
}

pub(super) fn manage(p: &Profile, name: &str, a: &Value) -> Result<Value> {
    ensure!(
        p.allow_memory && p.allow_excerpts,
        Fault("permission_denied")
    );
    let scope = crate::feedback::scope(p);
    if name == "forget_task" {
        ensure!(p.allow_write, Fault("permission_denied"));
        let id = query_text(a, "task_id", 96)?;
        let rev = a["expected_revision"]
            .as_i64()
            .ok_or(Fault("invalid_arguments"))?;
        p.check_grant()?;
        let n = open(p, true)?.unwrap().execute(
            "DELETE FROM runs WHERE scope=? AND id=? AND revision=?",
            params![scope, id, rev],
        )?;
        ensure!(n == 1, Fault("revision_conflict"));
        return Ok(json!({"removed":true}));
    }
    let Some(db) = open(p, false)? else {
        return Ok(json!({"tasks":[]}));
    };
    let mut stmt=db.prepare("SELECT id,family,revision,updated,state FROM runs WHERE scope=? AND state IN ('active','blocked') ORDER BY updated DESC,rowid DESC LIMIT 128")?;
    let rows = stmt
        .query_map([scope], |r| {
            Ok(
                json!({"task_id":r.get::<_,String>(0)?,"family":r.get::<_,String>(1)?,
         "revision":r.get::<_,i64>(2)?,"updated":r.get::<_,i64>(3)?,"state":r.get::<_,String>(4)?}),
            )
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    Ok(json!({"tasks":rows}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn read_progress_from_before_blocked_and_cancelled_states() {
        let run: Run = serde_json::from_value(json!({
            "family":"old","revision":1,"state":"active",
            "steps":[{"route":"verify","summary":"receipt","next":"check policy",
                "evidence":[{"object_id":"synthetic","file_version":2}]}]
        }))
        .unwrap();
        assert!(!run.steps[0].blocked);
        assert!(run.cancellation.is_none());
    }

    #[test]
    fn blocked_tasks_share_unfinished_quota_and_survive_history_rotation() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let p: Profile = serde_json::from_value(json!({
            "version":1,"workspace_id":"travel","scope_id":"office","principal_id":"owner",
            "data_dir":dir.path(),"allow_memory":true,"allow_excerpts":true
        }))?;
        let scope = crate::feedback::scope(&p);
        let mut run = Run {
            state: "blocked".into(),
            family: "invoice".into(),
            revision: 1,
            ..Run::default()
        };
        save(&p, &scope, "waiting", &run)?;
        let db = open(&p, true)?.unwrap();
        // Complete enough tasks to rotate the terminal history, then fill the
        // rest of the unfinished slots. Force “waiting” to be the oldest row.
        db.execute("UPDATE runs SET updated=0", [])?;
        for (state, n) in [("success", 200), ("active", 127)] {
            db.execute(
                "WITH RECURSIVE seq(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM seq WHERE i<?)
                 INSERT INTO runs SELECT ?,?||i,1,'invoice',?,'{}',i FROM seq",
                params![n, scope, state, state],
            )?;
        }
        run.state = "success".into();
        save(&p, &scope, "completed", &run)?;
        assert_eq!(load(&p, &scope, "waiting")?.state, "blocked");
        let count: i64 = db.query_row("SELECT count(*) FROM runs", [], |row| row.get(0))?;
        assert_eq!(count, 328);
        for state in ["blocked", "active"] {
            run.state = state.into();
            assert_eq!(
                save(&p, &scope, "extra", &run).unwrap_err().to_string(),
                "task_limit"
            );
            assert_eq!(load(&p, &scope, "extra")?.revision, 0);
        }
        Ok(())
    }
}
