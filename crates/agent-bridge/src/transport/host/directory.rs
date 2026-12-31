//! Opt-in, flat shares. The join code is never a device or user credential.
use super::*;

pub(super) const SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS join_secret (id INTEGER PRIMARY KEY CHECK(id=1), digest TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS join_expiry(id INTEGER PRIMARY KEY CHECK(id=1),expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS shares (id TEXT PRIMARY KEY,label TEXT NOT NULL,root TEXT UNIQUE NOT NULL,writable INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS handoffs (digest TEXT PRIMARY KEY,device TEXT NOT NULL,expires INTEGER NOT NULL);

CREATE TABLE IF NOT EXISTS members (name TEXT PRIMARY KEY,principal TEXT UNIQUE NOT NULL,recovery TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS enrollments (device TEXT PRIMARY KEY,share TEXT NOT NULL,principal TEXT NOT NULL);
";

pub(in crate::transport) fn rotate(dir: &Path) -> Result<Value> {
    let (host, dir) = setup(dir)?;
    let random = hash(&secret());
    let alphabet = b"23456789ABCDEFGHJKLMNPQRSTUVWXYZ";
    let code: String = (0..16)
        .map(|i| {
            let byte = u8::from_str_radix(&random[2 * i..2 * i + 2], 16).unwrap();
            alphabet[usize::from(byte & 31)] as char
        })
        .collect();
    // Only newly issued invitations are permanent. Preserve old deadlines.
    let expires: i64 = -1;
    let mut c = connection(&dir)?;
    let tx = c.transaction_with_behavior(TransactionBehavior::Immediate)?;
    tx.execute(
        "INSERT OR REPLACE INTO join_secret VALUES(1,?1)",
        [hash(&code)],
    )?;
    tx.execute("INSERT OR REPLACE INTO join_expiry VALUES(1,?1)", [expires])?;
    tx.commit()?;
    Ok(json!({"host_id":host,"join_code":code,"expires":expires}))
}

pub(super) fn available(root: &Path) -> bool {
    let marker = root.join(".knowledge-workspace");
    let catalog = root.join("catalog.db");
    root.canonicalize().is_ok_and(|p| p == root)
        && marker
            .symlink_metadata()
            .is_ok_and(|m| m.is_file() && m.len() <= 64)
        && std::fs::read(marker).is_ok_and(|b| b == b"hetero-knowledge-base/workspace-v1\n")
        && catalog
            .symlink_metadata()
            .is_ok_and(|m| m.is_file() && m.len() > 0)
}

pub(in crate::transport) fn rename(
    dir: &Path,
    root: &Path,
    id: &str,
    label: &str,
) -> Result<Value> {
    ensure!(
        !label.trim().is_empty() && label.len() <= 160 && !label.chars().any(char::is_control),
        "invalid name"
    );
    let (_, dir) = setup(dir)?;
    let path = root.canonicalize()?;
    ensure!(available(&path), "library unavailable");
    ensure!(
        connection(&dir)?.execute(
            "UPDATE shares SET label=?1 WHERE id=?2 AND root=?3",
            params![label, id, path.to_str().context("invalid path")?]
        )? == 1,
        "share changed"
    );
    Ok(json!({"ok":true}))
}

pub(in crate::transport) fn share(
    dir: &Path,
    root: &Path,
    id: &str,
    label: &str,
    mode: &str,
) -> Result<Value> {
    ensure!(
        crate::is_id(id)
            && !label.trim().is_empty()
            && label.len() <= 128
            && !label.chars().any(char::is_control),
        "invalid workspace id or name"
    );
    ensure!(matches!(mode, "yes" | "no"), "use --write yes or no");
    let root = root.canonicalize()?;
    ensure!(
        std::fs::read(root.join(".knowledge-workspace"))?
            == b"hetero-knowledge-base/workspace-v1\n",
        "ingest workspace first"
    );
    ensure!(available(&root), "invalid or missing library catalog");
    let (host, dir) = setup(dir)?;
    ensure!(
        !dir.starts_with(&root) && !root.starts_with(&dir),
        "keep host state outside shared workspaces"
    );
    connection(&dir)?
        .execute(
            "INSERT INTO shares VALUES(?1,?2,?3,?4)",
            params![
                id,
                label,
                root.to_str().context("invalid path")?,
                mode == "yes"
            ],
        )
        .context("unshare existing workspace before changing its grant")?;
    Ok(json!({"host_id":host,"workspace_id":id,"write":mode=="yes"}))
}

pub(in crate::transport) fn unshare(dir: &Path, id: &str) -> Result<Value> {
    let (_, dir) = setup(dir)?;
    let mut c = connection(&dir)?;
    let tx = c.transaction_with_behavior(TransactionBehavior::Immediate)?;
    ensure!(
        tx.execute("DELETE FROM shares WHERE id=?1", [id])? == 1,
        "unknown share"
    );
    let revoked=tx.execute("UPDATE devices SET active=0 WHERE active=1 AND id IN (SELECT device FROM enrollments WHERE share=?1)",[id])?;
    tx.commit()?;
    Ok(json!({"workspace_id":id,"revoked":revoked}))
}

fn check(c: &Connection, h: &HeaderMap) -> Result<()> {
    let code = h
        .get("authorization")
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.strip_prefix("Bearer "))
        .filter(|v| v.len() == 16)
        .ok_or(Fault("permission_denied"))?;
    ensure!(
        c.query_row(
            "SELECT EXISTS(SELECT 1 FROM join_secret JOIN join_expiry USING(id) WHERE digest=?1 AND (expires=-1 OR expires>?2))",
            params![hash(code),now()?],
            |r| r.get::<_, bool>(0)
        )?,
        Fault("permission_denied")
    );
    Ok(())
}
fn catalog(host: &Host, h: &HeaderMap) -> Result<Value> {
    let c = connection(&host.dir)?;
    check(&c, h)?;
    let mut stmt = c.prepare("SELECT id,label,writable,root FROM shares ORDER BY id")?;
    let list=stmt.query_map([],|r| Ok((r.get::<_,String>(3)?,json!({"workspace_id":r.get::<_,String>(0)?,"name":r.get::<_,String>(1)?,"write":r.get::<_,bool>(2)?}))))?.collect::<rusqlite::Result<Vec<_>>>()?.into_iter().filter_map(|(root,row)|available(Path::new(&root)).then_some(row)).collect::<Vec<_>>();
    Ok(json!({"host_id":host.id,"workspaces":list}))
}
pub(super) async fn list(State(host): State<Host>, h: HeaderMap) -> Reply {
    version(&host, &h)?;
    Ok(Json(catalog(&host, &h)?))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Enrollment {
    username: String,
    workspace_id: String,
    recovery_key: Option<String>,
    transfer_code: Option<String>,
    #[serde(default)]
    additional: Vec<String>,
}
fn register(host: &Host, h: &HeaderMap, req: Enrollment) -> Result<Value> {
    let mut c = connection(&host.dir)?;
    let tx = c.transaction_with_behavior(TransactionBehavior::Immediate)?;
    check(&tx, h)?;
    let id = req.workspace_id;
    let name = req.username.trim().to_lowercase();
    ensure!(
        (1..=48).contains(&name.chars().count())
            && name
                .chars()
                .all(|c| c.is_alphanumeric() || "-_. ".contains(c)),
        Fault("invalid_username")
    );
    let (root, write): (String, bool) = tx
        .query_row("SELECT root,writable FROM shares WHERE id=?1", [&id], |r| {
            Ok((r.get(0)?, r.get(1)?))
        })
        .optional()?
        .ok_or(Fault("permission_denied"))?;
    ensure!(req.additional.len() < 32, Fault("invalid_arguments"));
    let mut grants = vec![(id.clone(), root, write)];
    for other in req.additional {
        ensure!(
            !grants.iter().any(|(i, _, _)| i == &other),
            Fault("invalid_arguments")
        );
        let (path, writable) = tx
            .query_row(
                "SELECT root,writable FROM shares WHERE id=?1",
                [&other],
                |r| Ok((r.get::<_, String>(0)?, r.get::<_, bool>(1)?)),
            )
            .optional()?
            .ok_or(Fault("permission_denied"))?;
        grants.push((other, path, writable));
    }
    ensure!(
        grants.iter().all(|(_, root, _)| available(Path::new(root))),
        Fault("permission_denied")
    );
    let mut new_key = None;
    let principal = if let Some(code) = req.transfer_code {
        ensure!(req.recovery_key.is_none(), Fault("invalid_arguments"));
        let principal=tx.query_row("SELECT m.principal FROM handoffs h JOIN devices d ON d.id=h.device JOIN enrollments e ON e.device=d.id JOIN members m ON m.principal=e.principal WHERE h.digest=?1 AND d.active=1 AND e.share=?2 AND m.name=?3 AND h.expires>?4",params![hash(&code),id,name,now()?], |r|r.get::<_,String>(0)).optional()?.ok_or(Fault("permission_denied"))?;
        tx.execute("DELETE FROM handoffs WHERE digest=?1", [hash(&code)])?;
        principal
    } else if let Some(key) = req.recovery_key {
        ensure!(key.len() == 64, Fault("invalid_recovery_key"));
        tx.query_row(
            "SELECT principal FROM members WHERE name=?1 AND recovery=?2",
            params![name, hash(&key)],
            |r| r.get::<_, String>(0),
        )
        .optional()?
        .ok_or(Fault("permission_denied"))?
    } else {
        let key = secret();
        let principal = format!("user-{}", uuid::Uuid::new_v4());
        ensure!(
            tx.execute(
                "INSERT OR IGNORE INTO members VALUES(?1,?2,?3)",
                params![name, principal, hash(&key)]
            )? == 1,
            Fault("conflict")
        );
        new_key = Some(key);
        principal
    };
    // Bound disk usage even for a leaked join code.
    ensure!(
        tx.query_row("SELECT COUNT(*) FROM enrollments", [], |r| r
            .get::<_, i64>(0))?
            < 10000,
        Fault("busy")
    );
    // One private memory store per server identity, outside every shared document root.
    let personal = host.dir.join("personal").join(&principal);
    std::fs::create_dir_all(&personal)?;
    let marker = personal.join(".knowledge-workspace");
    if !marker.exists() {
        std::fs::write(marker, b"hetero-knowledge-base/workspace-v1\n")?;
    }
    grants.push((
        format!("private:{principal}"),
        personal.to_str().context("invalid path")?.into(),
        true,
    ));
    let mut libraries = Vec::new();
    let mut paths = Vec::new();
    for (space, root, writable) in grants {
        let private = space.starts_with("private:");
        let device = uuid::Uuid::new_v4().to_string();
        let token = secret();
        let profile = json!({"version":1,"workspace_id":if private{"personal"}else{&space},
            "scope_id":if private{"personal"}else{"shared"},"principal_id":principal,
            "data_dir":root,"flat_share":true,"whole_workspace":!private,"allow_excerpts":true,
            "allow_write":writable,"allow_memory":true});
        let mut file = tempfile::NamedTempFile::new_in(&host.dir)?;
        serde_json::to_writer(file.as_file_mut(), &profile)?;
        let path = file.into_temp_path();
        Profile::load(&path)?;
        tx.execute(
            "INSERT INTO devices(id,digest,profile,can_write) VALUES(?1,?2,?3,?4)",
            params![
                device,
                hash(&token),
                path.to_str().context("invalid path")?,
                writable
            ],
        )?;
        tx.execute(
            "INSERT INTO enrollments VALUES(?1,?2,?3)",
            params![device, space, principal],
        )?;
        paths.push(path);
        libraries.push(json!({"workspace_id":space,"personal":private,"device_id":device,"token":token,"write":writable}));
    }
    for path in paths {
        path.keep()?;
    }
    tx.commit()?;
    Ok(
        json!({"api_version":1,"host_id":host.id,"workspace_id":id,"username":name,
         "device_id":libraries[0]["device_id"],"token":libraries[0]["token"],"recovery_key":new_key,"libraries":libraries}),
    )
}
pub(super) async fn enroll(
    State(host): State<Host>,
    h: HeaderMap,
    Json(req): Json<Enrollment>,
) -> Reply {
    version(&host, &h)?;
    Ok(Json(register(&host, &h, req)?))
}

pub(in crate::transport) fn devices(dir: &Path) -> Result<Value> {
    let (id, dir) = setup(dir)?;
    let c = connection(&dir)?;
    let mut list=c.prepare("SELECT d.id,m.name,e.share,d.can_write FROM devices d JOIN enrollments e ON e.device=d.id JOIN members m ON m.principal=e.principal WHERE d.active=1 ORDER BY m.name,e.share")?;
    let devices=list.query_map([],|r|Ok(json!({"device_id":r.get::<_,String>(0)?,"username":r.get::<_,String>(1)?,"workspace_id":r.get::<_,String>(2)?,"write":r.get::<_,bool>(3)?})))?.collect::<rusqlite::Result<Vec<_>>>()?;
    let mut list = c.prepare("SELECT id,label,writable,root FROM shares ORDER BY label")?;
    let spaces=list.query_map([],|r|{
        let root=r.get::<_,String>(3)?;
        Ok(json!({"workspace_id":r.get::<_,String>(0)?,"name":r.get::<_,String>(1)?,"write":r.get::<_,bool>(2)?,"available":available(Path::new(&root)),"path":root}))
    })?.collect::<rusqlite::Result<Vec<_>>>()?;
    Ok(json!({"host_id":id,"devices":devices,"workspaces":spaces}))
}

fn issue(host: &Host, device: &str) -> Result<Value> {
    let mut c = connection(&host.dir)?;
    let tx = c.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let code = secret();
    let expires = now()? + 300;
    tx.execute(
        "DELETE FROM handoffs WHERE expires<=?1 OR device=?2",
        params![now()?, device],
    )?;
    ensure!(tx.execute("INSERT INTO handoffs SELECT ?1,d.id,?2 FROM devices d JOIN enrollments e ON d.id=e.device WHERE d.id=?3 AND d.active=1",params![hash(&code),expires,device])?==1,Fault("permission_denied"));
    tx.commit()?;
    Ok(json!({"transfer_code":code,"expires":expires}))
}

pub(super) async fn transfer(State(host): State<Host>, h: HeaderMap) -> Reply {
    let a = access(&host, &h, false)?;
    Ok(Json(issue(&host, &a.id)?))
}
