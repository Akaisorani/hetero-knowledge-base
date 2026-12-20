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
}
#[derive(Serialize, Deserialize, Default)]
struct Run {
    steps: Vec<Step>,
    state: String,
    family: String,
    revision: i64,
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
    tx.execute("DELETE FROM runs WHERE rowid IN (SELECT rowid FROM runs WHERE scope=? AND state!='active' ORDER BY updated DESC,rowid DESC LIMIT -1 OFFSET 200)",[scope])?;
    ensure!(
        tx.query_row(
            "SELECT count(*) FROM runs WHERE scope=? AND state='active'",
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
// A recent failed run is a barrier. Never share the earlier task's facts,
// identifiers or text with a new task, only a verified sequence of route names.
async fn strategy(
    p: &Profile,
    kb: Option<&Path>,
    view: &ReadView,
    scope: &str,
    family: &str,
    seen: &mut Verified,
) -> Result<Value> {
    let bodies = {
        let Some(db) = open(p, false)? else {
            return Ok(Value::Null);
        };
        let mut stmt=db.prepare("SELECT body FROM runs WHERE scope=? AND family=? AND state!='active' AND updated>unixepoch()-7776000 ORDER BY updated DESC,rowid DESC LIMIT 6")?;
        stmt.query_map(params![scope, family], |r| r.get::<_, String>(0))?
            .collect::<rusqlite::Result<Vec<_>>>()?
    };
    let mut counts = std::collections::BTreeMap::new();
    for body in bodies {
        let run: Run = serde_json::from_str(&body)?;
        if run.state != "success" {
            break;
        }
        if run.steps.len() < 2 || valid(p, kb, view, &run.steps, seen).await != run.steps.len() {
            continue;
        }
        let routes = run.steps.into_iter().map(|s| s.route).collect::<Vec<_>>();
        let n = counts.entry(routes.clone()).or_insert(0);
        *n += 1;
        if *n >= 2 {
            return Ok(json!({"routes":routes,"verified_tasks":*n,"requires_new_evidence":true}));
        }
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
    let good = valid(p, kb, view, &run.steps, &mut seen).await;
    if !write {
        let stale = good < run.steps.len();
        let recipe = if !stale && (run.state == "active" || run.revision == 0) {
            strategy(p, kb, view, &scope, &family, &mut seen).await?
        } else {
            Value::Null
        };
        view.recheck(p)?;
        p.check_grant()?;
        return Ok(json!({"task_id":id,"family":family,"revision":run.revision,
          "state":if stale{"recheck"}else if run.revision==0{"new"}else{run.state.as_str()},
          "steps":&run.steps[..good],"resume_at":good+1,"strategy":recipe}));
    }
    ensure!(
        a["expected_revision"].as_i64() == Some(run.revision),
        Fault("revision_conflict")
    );
    let state = query_text(a, "state", 12)?;
    ensure!(
        matches!(state, "active" | "success" | "failed"),
        Fault("invalid_arguments")
    );
    if good < run.steps.len() {
        ensure!(
            a["replace_from"].as_u64() == Some(good as u64 + 1),
            Fault("stale_evidence")
        );
        run.steps.truncate(good);
    } else {
        ensure!(
            a.get("replace_from").is_none() && (run.revision == 0 || run.state == "active"),
            Fault("revision_conflict")
        );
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
            && run.steps.len() < 32
            && refs
                .iter()
                .all(|r| r.object_id.len() <= 160 && r.file_version > 0),
        Fault("invalid_arguments")
    );
    let next = if state == "active" {
        query_text(a, "next", 320)?
    } else {
        ""
    };
    let step = Step {
        route: route.to_owned(),
        summary: query_text(a, "summary", 512)?.to_owned(),
        next: next.to_owned(),
        evidence: refs,
    };
    ensure!(
        valid(p, kb, view, std::slice::from_ref(&step), &mut seen).await == 1,
        Fault("stale_evidence")
    );
    run.steps.push(step);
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
    let mut stmt=db.prepare("SELECT id,family,revision,updated FROM runs WHERE scope=? AND state='active' ORDER BY updated DESC,rowid DESC LIMIT 128")?;
    let rows = stmt
        .query_map([scope], |r| {
            Ok(
                json!({"task_id":r.get::<_,String>(0)?,"family":r.get::<_,String>(1)?,
         "revision":r.get::<_,i64>(2)?,"updated":r.get::<_,i64>(3)?}),
            )
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    Ok(json!({"tasks":rows}))
}
