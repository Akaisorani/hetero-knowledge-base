//! Trusted local control pipe, independent of model loading and cold storage I/O.
mod cold;
mod sync;
use anyhow::{Result, ensure};
use rusqlite::{Connection, OpenFlags, params, params_from_iter, types::Value as Param};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    io::{self, BufRead, Read, Write},
    path::{Path, PathBuf},
    time::Duration,
};

#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
enum Request {
    Object {
        store: cold::Store,
        action: cold::Object,
    },
    Sync {
        path: PathBuf,
        stream: bool,
        action: sync::Action,
    },
    Grant {
        home: PathBuf,
        token: String,
    },
    Shares {
        home: PathBuf,
    },
    Active {
        home: PathBuf,
        device: String,
    },
    Contribute {
        home: PathBuf,
        scope: String,
        author: String,
        args: Note,
    },
    Notes {
        home: PathBuf,
        scope: String,
        filter: Filter,
    },
    Validate {
        store: cold::Store,
    },
    Block {
        store: cold::Store,
        key: String,
        data: Option<String>,
    },
}
#[derive(Deserialize)]
struct Note {
    title: String,
    text: String,
    relation: String,
    target: String,
    object_id: String,
    file_version: i64,
    request_id: uuid::Uuid,
}
#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum Filter {
    Id(String),
    Refs(Vec<(String, String, i64)>),
    Words(Vec<String>),
}

fn read_only(path: &Path) -> Result<Connection> {
    Ok(Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
    )?)
}
fn auth(home: &Path) -> Result<Connection> {
    read_only(&home.join("mcp-server/access/devices.sqlite3"))
}
fn contribute(home: &Path, scope: &str, author: &str, args: Note) -> Result<Value> {
    let title = args.title.trim();
    let text = args.text.trim();
    ensure!(
        (1..=200).contains(&title.chars().count()) && (1..=12000).contains(&text.chars().count()),
        "bad note"
    );
    ensure!(
        matches!(
            args.relation.as_str(),
            "cite" | "supplement" | "correct" | "verify" | "conflict" | "supersede"
        ),
        "bad relation"
    );
    ensure!(
        args.target
            .strip_prefix("fed-")
            .is_some_and(|s| s.len() == 40
                && s.bytes()
                    .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase())),
        "bad target"
    );
    ensure!(
        (1..=160).contains(&args.object_id.chars().count())
            && args
                .object_id
                .chars()
                .all(|c| c == '_' || c == '-' || c.is_alphanumeric())
            && args.file_version > 0,
        "bad reference"
    );
    let id = format!("memory:link-{}", args.request_id);
    let value = json!({"title":title,"text":text,"author":author,"relation":args.relation,
        "reference":{"workspace_id":args.target,"object_id":args.object_id,"file_version":args.file_version},
        "object_id":id,"file_version":1,"visibility":if scope.starts_with("private:"){"private"}else{"project"}});
    let mut c = Connection::open(home.join("federation/contributions.sqlite"))?;
    let tx = c.transaction()?;
    tx.execute_batch(
        "CREATE TABLE IF NOT EXISTS notes(scope TEXT,id TEXT,target TEXT,oid TEXT,version INTEGER,
            created INTEGER,value TEXT,PRIMARY KEY(scope,id));
        CREATE INDEX IF NOT EXISTS target ON notes(scope,target,oid,version);",
    )?;
    tx.execute(
        "INSERT OR IGNORE INTO notes VALUES(?,?,?,?,?,unixepoch(),?)",
        params![
            scope,
            id,
            args.target,
            args.object_id,
            args.file_version,
            value.to_string()
        ],
    )?;
    let stored: String = tx.query_row(
        "SELECT value FROM notes WHERE scope=? AND id=?",
        params![scope, id],
        |r| r.get(0),
    )?;
    // Legacy Python inserts used a different JSON key order.
    ensure!(
        serde_json::from_str::<Value>(&stored)? == value,
        "conflicting request id"
    );
    tx.commit()?;
    Ok(json!({"object_id":id,"revision":1}))
}
fn notes(home: &Path, scope: String, filter: Filter) -> Result<Value> {
    let path = home.join("federation/contributions.sqlite");
    if !path.try_exists()? {
        return Ok(json!([]));
    }
    let c = read_only(&path)?;
    let mut args = vec![Param::Text(scope)];
    let clause = match filter {
        Filter::Id(id) => {
            args.push(id.into());
            "id=?".to_owned()
        }
        Filter::Refs(refs) => {
            ensure!((1..=64).contains(&refs.len()), "bad refs");
            let keys = vec!["(?,?,?)"; refs.len()].join(",");
            for (target, oid, version) in refs {
                args.extend([target.into(), oid.into(), version.into()]);
            }
            format!("(target,oid,version) IN ({keys})")
        }
        Filter::Words(words) => {
            ensure!((1..=24).contains(&words.len()), "bad terms");
            let clause = vec![
                "instr(lower(json_extract(value,'$.title')||' '||json_extract(value,'$.text')),?)";
                words.len()
            ]
            .join(" OR ");
            args.extend(words.into_iter().map(Param::Text));
            clause
        }
    };
    let mut stmt=c.prepare(&format!("SELECT created,value FROM notes WHERE scope=? AND ({clause}) ORDER BY created DESC LIMIT 30"))?;
    let mut rows = stmt.query(params_from_iter(args))?;
    let mut result = vec![];
    while let Some(row) = rows.next()? {
        let mut value: Value = serde_json::from_str(&row.get::<_, String>(1)?)?;
        value["created"] = json!(row.get::<_, i64>(0)?);
        result.push(value);
    }
    Ok(Value::Array(result))
}
fn client() -> Result<reqwest::Client> {
    Ok(reqwest::Client::builder()
        .redirect(reqwest::redirect::Policy::none())
        .retry(reqwest::retry::never())
        .connect_timeout(Duration::from_secs(10))
        .timeout(Duration::from_secs(60))
        .build()?)
}
async fn handle(
    req: Request,
    writer: &mut Option<sync::Writer>,
    http: &mut Option<reqwest::Client>,
) -> Result<Value> {
    match req {
        Request::Sync {
            path,
            stream,
            action,
        } => sync::run(writer, path, stream, action),
        Request::Grant { home, token } => {
            ensure!(token.len() == 64, "invalid token");
            let digest = format!("{:x}", Sha256::digest(token.as_bytes()));
            Ok(auth(&home)?.query_row(
                "SELECT d.id,e.share,e.principal,m.name,d.can_write,h.identity
                FROM devices d JOIN enrollments e ON d.id=e.device
                JOIN members m ON e.principal=m.principal CROSS JOIN hosts h
                WHERE d.active=1 AND d.digest=?",
                [digest],
                |r| {
                    Ok(json!([
                        r.get::<_, String>(0)?,
                        r.get::<_, String>(1)?,
                        r.get::<_, String>(2)?,
                        r.get::<_, String>(3)?,
                        r.get::<_, i64>(4)?,
                        r.get::<_, String>(5)?
                    ]))
                },
            )?)
        }
        Request::Active { home, device } => {
            auth(&home)?.query_row(
                "SELECT 1 FROM devices WHERE id=? AND active=1",
                [device],
                |_| Ok(()),
            )?;
            Ok(Value::Null)
        }
        Request::Shares { home } => {
            let conn = auth(&home)?;
            let mut stmt = conn.prepare("SELECT id,label,root FROM shares")?;
            let rows = stmt.query_map([], |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, String>(1)?,
                    r.get::<_, String>(2)?,
                ))
            })?;
            Ok(json!(rows.collect::<rusqlite::Result<Vec<_>>>()?))
        }
        Request::Contribute {
            home,
            scope,
            author,
            args,
        } => contribute(&home, &scope, &author, args),
        Request::Notes {
            home,
            scope,
            filter,
        } => notes(&home, scope, filter),
        Request::Validate { store } => {
            store.validate()?;
            Ok(Value::Null)
        }
        Request::Object { store, action } => {
            if http.is_none() {
                *http = Some(client()?);
            }
            store.object(http.as_ref().unwrap(), action).await
        }
        Request::Block { store, key, data } => {
            if http.is_none() {
                *http = Some(client()?);
            }
            store.run(http.as_ref().unwrap(), &key, data).await
        }
    }
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    let mut http = None;
    let mut writer = None;
    loop {
        let mut line = Vec::new();
        if io::stdin()
            .lock()
            .take(90 << 20) // base64 of a 64 MiB snapshot manifest plus headers
            .read_until(b'\n', &mut line)?
            == 0
        {
            return Ok(());
        }
        ensure!(line.last() == Some(&b'\n'), "oversize local request");
        // Avoid leaking keys, bearer tokens, URLs or note contents in diagnostics.
        let msg = match serde_json::from_slice::<Request>(&line) {
            Ok(req) => {
                let sync_request = matches!(req, Request::Sync { .. });
                let storage_request =
                    matches!(req, Request::Block { .. } | Request::Validate { .. });
                match handle(req, &mut writer, &mut http).await {
                    Ok(v) => json!({"result":v}),
                    Err(e) if sync_request => {
                        json!({"error":"rejected","reason":sync::diagnostic(&e)})
                    }
                    Err(e) if storage_request => {
                        json!({"error":"rejected","reason":cold::diagnostic(&e)})
                    }
                    Err(_) => json!({"error":"rejected"}),
                }
            }
            Err(_) => json!({"error":"rejected"}),
        };
        let mut out = io::stdout().lock();
        serde_json::to_writer(&mut out, &msg)?;
        out.write_all(b"\n")?;
        out.flush()?;
    }
}
