use super::{Peer, now, secret};
use crate::{Fault, Profile, call, list_tools};
use anyhow::{Context, Result, ensure};
use axum::{
    Json, Router,
    extract::{ConnectInfo, DefaultBodyLimit, Path as RoutePath, Request, State},
    http::{HeaderMap, StatusCode},
    response::{IntoResponse, Response},
    routing::{get, post},
};
use rusqlite::{Connection, OptionalExtension, TransactionBehavior, params};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    net::{Ipv4Addr, SocketAddr},
    path::{Path, PathBuf},
    sync::Arc,
    time::Duration,
};
pub(super) mod directory;
#[cfg(windows)]
mod managed;
mod mcp;
#[cfg(windows)]
pub(super) use managed::manage;

fn hash(s: &str) -> String {
    format!("{:x}", Sha256::digest(s.as_bytes()))
}
fn connection(dir: &Path) -> Result<Connection> {
    Ok(Connection::open_with_flags(
        dir.join("devices.sqlite3"),
        rusqlite::OpenFlags::SQLITE_OPEN_READ_WRITE,
    )?)
}
fn setup(dir: &Path) -> Result<(String, PathBuf)> {
    let new = !dir.exists();
    if new {
        std::fs::create_dir_all(dir)?;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if new {
            std::fs::set_permissions(dir, std::fs::Permissions::from_mode(0o700))?;
        }
        ensure!(
            std::fs::metadata(dir)?.permissions().mode() & 0o077 == 0,
            "host state requires owner-only permissions"
        );
    }
    let dir = dir.canonicalize()?;
    if !dir.join("devices.sqlite3").exists() {
        ensure!(
            std::fs::read_dir(&dir)?.next().is_none(),
            "choose an empty host state directory"
        );
    }
    let c = Connection::open(dir.join("devices.sqlite3"))?;
    c.execute_batch("CREATE TABLE IF NOT EXISTS hosts(id INTEGER PRIMARY KEY CHECK(id=1),identity TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS invites(digest TEXT PRIMARY KEY,profile TEXT NOT NULL,expires INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS devices(id TEXT PRIMARY KEY,digest TEXT UNIQUE NOT NULL,profile TEXT NOT NULL,can_write INTEGER NOT NULL DEFAULT 0,active INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS source_grants(workspace TEXT,scope TEXT,source TEXT,device TEXT NOT NULL, PRIMARY KEY(workspace,scope,source));")?;
    c.execute_batch(directory::SCHEMA)?;
    c.execute(
        "INSERT OR IGNORE INTO hosts VALUES(1,?1)",
        [uuid::Uuid::new_v4().to_string()],
    )?;
    Ok((
        c.query_row("SELECT identity FROM hosts WHERE id=1", [], |r| r.get(0))?,
        dir,
    ))
}
pub(super) fn invite(dir: &Path, profile: &Path) -> Result<Value> {
    let profile = profile.canonicalize()?;
    Profile::load(&profile)?;
    let (host, dir) = setup(dir)?;
    let code = secret();
    let expires = now()? + 300;
    let c = connection(&dir)?;
    c.execute("DELETE FROM invites WHERE expires<=?1", [now()?])?;
    c.execute(
        "INSERT INTO invites VALUES(?1,?2,?3)",
        params![
            hash(&code),
            profile.to_str().context("profile path must be UTF-8")?,
            expires
        ],
    )?;
    Ok(json!({"host_id":host,"code":code,"expires_at":expires}))
}
pub(super) fn grant_source(dir: &Path, device: &str, source: &str) -> Result<Value> {
    let c = connection(dir)?;
    let path: String = c.query_row(
        "SELECT profile FROM devices WHERE id=?1 AND active=1",
        [device],
        |r| r.get(0),
    )?;
    let p = Profile::load(Path::new(&path))?;
    ensure!(
        p.allow_write && p.snapshot_sources.iter().any(|id| id == source),
        "source not registered in the approved profile"
    );
    let changed=c.execute("INSERT INTO source_grants VALUES(?1,?2,?3,?4) ON CONFLICT(workspace,scope,source) DO UPDATE SET device=excluded.device WHERE device=excluded.device",params![p.workspace_id,p.scope_id,source,device])?;
    ensure!(
        changed == 1,
        "source already assigned to a different device"
    );
    Ok(json!({"status":"source_granted","source_id":source,"device_id":device}))
}
pub(super) fn source_allowed(peer: &Peer, p: &Profile, source: &str) -> Result<bool> {
    let c = connection(&peer.dir)?;
    Ok(c.query_row("SELECT EXISTS(SELECT 1 FROM source_grants WHERE workspace=?1 AND scope=?2 AND source=?3 AND device=?4)",params![p.workspace_id,p.scope_id,source,peer.device],|r|r.get(0))?)
}
pub(super) fn change_device(dir: &Path, device: &str, write: bool) -> Result<Value> {
    let c = connection(dir)?;
    let changed = if write {
        c.execute(
            "UPDATE devices SET can_write=1 WHERE id=?1 AND active=1",
            [device],
        )?
    } else {
        c.execute(
            "UPDATE devices SET active=0 WHERE id=?1 AND active=1",
            [device],
        )?
    };
    ensure!(changed == 1, "unknown or revoked device");
    Ok(json!({"device_id":device,"status":if write {"write_granted"} else {"revoked"}}))
}

#[derive(Clone)]
struct Host {
    dir: PathBuf,
    id: String,
    kb: Option<PathBuf>,
    slots: Arc<tokio::sync::Semaphore>,
}
struct ApiError(StatusCode, &'static str);
impl IntoResponse for ApiError {
    fn into_response(self) -> Response {
        (self.0, Json(json!({"error":self.1}))).into_response()
    }
}
impl From<anyhow::Error> for ApiError {
    fn from(e: anyhow::Error) -> Self {
        let c = e.downcast_ref::<Fault>().map_or("internal_error", |f| f.0);
        let status = match c {
            "permission_denied" => StatusCode::FORBIDDEN,
            "invalid_arguments" | "invalid_username" | "invalid_recovery_key" => StatusCode::BAD_REQUEST,
            "conflict" | "stale_evidence" => StatusCode::CONFLICT,
            "workspace_busy" => StatusCode::SERVICE_UNAVAILABLE,
            "evidence_unavailable" | "job_unavailable" => StatusCode::NOT_FOUND,
            "timeout" => StatusCode::REQUEST_TIMEOUT,
            "busy" => StatusCode::TOO_MANY_REQUESTS,
            "internal_error" => StatusCode::INTERNAL_SERVER_ERROR,
            _ => StatusCode::UNPROCESSABLE_ENTITY,
        };
        Self(status, c)
    }
}
type Reply = std::result::Result<Json<Value>, ApiError>;
fn version(host: &Host, headers: &HeaderMap) -> std::result::Result<(), ApiError> {
    if headers
        .get("x-heterokb-version")
        .and_then(|v| v.to_str().ok())
        != Some("1")
    {
        return Err(ApiError(StatusCode::BAD_REQUEST, "version_mismatch"));
    }
    if headers.get("x-heterokb-host").and_then(|v| v.to_str().ok()) != Some(host.id.as_str()) {
        return Err(ApiError(StatusCode::BAD_REQUEST, "wrong_host"));
    }
    Ok(())
}
pub(super) fn peer_check(peer: &Peer, path: &Path) -> Result<()> {
    let c = connection(&peer.dir)?;
    let valid:bool=c.query_row("SELECT EXISTS(SELECT 1 FROM devices WHERE id=?1 AND active=1 AND profile=?2 AND (?3=0 OR can_write=1))",
        params![peer.device,path.to_str(),peer.write],|r|r.get(0))?;
    if !valid {
        return Err(Fault("permission_denied").into());
    }
    Ok(())
}
struct Access {
    p: Profile,
    write: bool,
    id: String,
}
fn access(
    host: &Host,
    h: &HeaderMap,
    require_write: bool,
) -> std::result::Result<Access, ApiError> {
    version(host, h)?;
    let mut a = bearer_access(host, h)?;
    a.authorize(require_write)?;
    Ok(a)
}
fn bearer_access(host: &Host, h: &HeaderMap) -> std::result::Result<Access, ApiError> {
    let token = h
        .get("authorization")
        .and_then(|v| v.to_str().ok())
        .and_then(|s| {
            let (scheme, token) = s.split_once(' ')?;
            scheme.eq_ignore_ascii_case("Bearer").then_some(token)
        })
        .filter(|s| s.len() == 64)
        .ok_or(ApiError(StatusCode::UNAUTHORIZED, "invalid_device"))?;
    let c = connection(&host.dir)?;
    let row: Option<(String, String, bool)> = c
        .query_row(
            "SELECT id,profile,can_write FROM devices WHERE digest=?1 AND active=1",
            [hash(token)],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
        )
        .optional()
        .map_err(anyhow::Error::from)?;
    let (id, path, write) = row.ok_or(ApiError(StatusCode::UNAUTHORIZED, "invalid_device"))?;
    let mut p = Profile::load(Path::new(&path))
        .map_err(|_| ApiError(StatusCode::FORBIDDEN, "profile_unavailable"))?;
    if p.flat_share && p.scope_id!="personal" && !directory::available(&p.data_dir) {
        return Err(ApiError(StatusCode::FORBIDDEN, "library_unavailable"));
    }
    p.peer = Some(Peer {
        dir: host.dir.clone(),
        device: id.clone(),
        write: false,
    });
    Ok(Access { p, write, id })
}
impl Access {
    fn authorize(&mut self, require_write: bool) -> std::result::Result<(), ApiError> {
        if require_write && !self.write {
            return Err(ApiError(StatusCode::FORBIDDEN, "permission_denied"));
        }
        if let Some(peer) = &mut self.p.peer {
            peer.write = require_write;
        }
        Ok(())
    }
}

fn requires_write(name: &str) -> bool {
    matches!(
        name,
        "apply_knowledge_change"
            | "save_task_step"
            | "forget_task"
            | "report_retrieval_feedback"
            | "get_job"
            | "push_source_delta"
            | "push_binary_chunk"
            | "resume_source_index"
            | "publish_host_facts"
    )
}

fn exposed(a: &Access, name: &str) -> bool {
    if matches!(name, "push_source_delta" | "push_binary_chunk")
        && !a.p.snapshot_sources.iter().any(|s| {
            a.p.peer
                .as_ref()
                .is_some_and(|peer| source_allowed(peer, &a.p, s).unwrap_or(false))
        })
    {
        return false;
    }
    a.write || !requires_write(name)
}
async fn info(State(host): State<Host>, headers: HeaderMap) -> Reply {
    let mut v = json!({"api_version":1,"app_version":env!("CARGO_PKG_VERSION"),"host_id":host.id});
    if headers.contains_key("authorization") {
        let a = access(&host, &headers, false)?;
        v["workspace_id"] = json!(a.p.workspace_id);
        v["device_id"] = json!(a.id);
        v["tools"] = json!(
            list_tools(&a.p)
                .into_iter()
                .filter(|t| exposed(&a, t["name"].as_str().unwrap()))
                .collect::<Vec<_>>()
        );
    }
    Ok(Json(v))
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Pair {
    code: String,
}
async fn pair(State(host): State<Host>, h: HeaderMap, Json(req): Json<Pair>) -> Reply {
    version(&host, &h)?;
    if req.code.len() != 64 {
        return Err(ApiError(StatusCode::UNAUTHORIZED, "invalid_invitation"));
    }
    let mut c = connection(&host.dir)?;
    let tx = c
        .transaction_with_behavior(TransactionBehavior::Immediate)
        .map_err(anyhow::Error::from)?;
    let profile: Option<String> = tx
        .query_row(
            "DELETE FROM invites WHERE digest=?1 AND expires>?2 RETURNING profile",
            params![hash(&req.code), now()?],
            |r| r.get(0),
        )
        .optional()
        .map_err(anyhow::Error::from)?;
    let profile = profile.ok_or(ApiError(StatusCode::UNAUTHORIZED, "invalid_invitation"))?;
    Profile::load(Path::new(&profile))
        .map_err(|_| ApiError(StatusCode::FORBIDDEN, "profile_unavailable"))?;
    let device = uuid::Uuid::new_v4().to_string();
    let token = secret();
    tx.execute(
        "INSERT INTO devices(id,digest,profile) VALUES(?1,?2,?3)",
        params![device, hash(&token), profile],
    )
    .map_err(anyhow::Error::from)?;
    tx.commit().map_err(anyhow::Error::from)?;
    Ok(Json(
        json!({"api_version":1,"host_id":host.id,"device_id":device,"token":token}),
    ))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Query {
    mode: String,
    workspace_id: String,
    #[serde(default)]
    arguments: Value,
}
async fn invoke(host: &Host, h: &HeaderMap, name: &str, args: Value, write: bool) -> Reply {
    let a = access(host, h, write)?;
    Ok(Json(invoke_tool(host, &a, name, &args).await?))
}
async fn invoke_tool(host: &Host, a: &Access, name: &str, args: &Value) -> Result<Value> {
    if !exposed(a, name) {
        return Err(Fault("permission_denied").into());
    }
    let _permit = host.slots.try_acquire().map_err(|_| Fault("busy"))?;
    tokio::time::timeout(
        Duration::from_secs(30),
        call(&a.p, host.kb.as_deref(), name, args),
    )
    .await
    .map_err(|_| Fault("timeout"))?
}
async fn query(State(host): State<Host>, h: HeaderMap, Json(req): Json<Query>) -> Reply {
    let name = match req.mode.as_str() {
        "catalog" => "get_catalog",
        "save_task_step" => "save_task_step",
        "list_active_tasks" => "list_active_tasks",
        "forget_task" => "forget_task",
        "resume_task" => "resume_task",
        "feedback" => "report_retrieval_feedback",
        "search" => "search_knowledge",
        "impact" => "analyze_change",
        "derived" => "search_derived_knowledge",
        "related" => "search_related",
        "sql" => "query_sql",
        "ask" => "query_knowledge",
        "agent_task" => "prepare_agent_task",
        "memory" => "recall_memories",
        "memory_history" => "memory_history",
        "evidence" => "get_evidence",
        "claim_citations" => "check_claim_citations",
        _ => return Err(ApiError(StatusCode::BAD_REQUEST, "invalid_mode")),
    };
    let mut args = req.arguments;
    if args.is_null() {
        args = json!({});
    }
    let obj = args
        .as_object_mut()
        .ok_or(ApiError(StatusCode::BAD_REQUEST, "invalid_arguments"))?;
    if obj.contains_key("workspace_id") {
        return Err(ApiError(StatusCode::BAD_REQUEST, "duplicate_workspace"));
    }
    obj.insert("workspace_id".into(), json!(req.workspace_id));
    invoke(&host, &h, name, args, requires_write(name)).await
}
async fn changes(State(host): State<Host>, h: HeaderMap, Json(req): Json<Value>) -> Reply {
    if !req["workspace_id"].is_string() {
        return Err(ApiError(StatusCode::BAD_REQUEST, "workspace_required"));
    }
    if req["kind"] == "facts.publish" {
        let mut args = req;
        args.as_object_mut().unwrap().remove("kind");
        return invoke(&host, &h, "publish_host_facts", args, true).await;
    }
    if req["kind"] == "source.index.resume" {
        let mut args = req;
        args.as_object_mut().unwrap().remove("kind");
        return invoke(&host, &h, "resume_source_index", args, true).await;
    }
    if req["kind"] == "source.chunk" {
        let mut args = req;
        args.as_object_mut().unwrap().remove("kind");
        return invoke(&host, &h, "push_binary_chunk", args, true).await;
    }
    if req["kind"] == "source.delta" {
        let mut args = req;
        args.as_object_mut().unwrap().remove("kind");
        invoke(&host, &h, "push_source_delta", args, true).await
    } else {
        invoke(&host, &h, "apply_knowledge_change", req, true).await
    }
}
async fn job(State(host): State<Host>, h: HeaderMap, RoutePath(id): RoutePath<String>) -> Reply {
    invoke(&host, &h, "get_job", json!({"job_id":id}), true).await
}
pub(super) async fn resume_job(
    dir: &Path,
    device: &str,
    job: &str,
    kb: Option<&Path>,
) -> Result<Value> {
    let c = connection(dir)?;
    let path: String = c.query_row(
        "SELECT profile FROM devices WHERE id=?1 AND active=1 AND can_write=1",
        [device],
        |r| r.get(0),
    )?;
    let mut p = Profile::load(Path::new(&path))?;
    p.peer = Some(Peer {
        dir: dir.canonicalize()?,
        device: device.into(),
        write: true,
    });
    tokio::time::timeout(
        Duration::from_secs(900),
        call(&p, kb, "resume_source_index", &json!({"job_id":job})),
    )
    .await?
}
pub(super) async fn serve(
    dir: &Path,
    addr: SocketAddr,
    kb: Option<PathBuf>,
    lan: Option<Ipv4Addr>,
    managed: bool,
) -> Result<()> {
    ensure!(
        addr.ip().is_loopback(),
        "only loopback listeners are supported; use an authenticated tunnel"
    );
    ensure!(
        lan.is_none_or(|ip| ip.is_private()),
        "LAN requires a private IPv4 address"
    );
    let (id, dir) = setup(dir)?;
    let state = Host {
        dir,
        id,
        kb,
        slots: Arc::new(tokio::sync::Semaphore::new(8)),
    };
    let mcp_route = || post(mcp::post).get(mcp::no_stream).delete(mcp::no_stream);
    let routes = Router::new()
        .route("/v1/info", get(info))
        .route("/v1/workspaces", get(directory::list))
        .route("/v1/transfer", post(directory::transfer))
        .route("/v1/enroll", post(directory::enroll))
        .route("/v1/pair", post(pair))
        .route("/v1/query", post(query))
        .route("/v1/changes", post(changes))
        .route("/v1/jobs/{id}", get(job))
        .route("/mcp", mcp_route())
        .layer(DefaultBodyLimit::max(65_536))
        .with_state(state.clone());
    let listener = tokio::net::TcpListener::bind(addr).await?;
    let local = listener.local_addr()?;
    let lan_listener = if let Some(ip) = lan {
        Some(tokio::net::TcpListener::bind((ip, local.port())).await?)
    } else {
        None
    };
    eprintln!("HeteroKB listening on {local}");
    if managed {
        println!(
            "{}",
            json!({"local":local.to_string(),
            "lan":lan.map(|ip| SocketAddr::new(ip.into(), local.port()).to_string())})
        );
    }
    let serve = async move {
        if let Some(lan_listener) = lan_listener {
            // The additional listener accepts the authenticated MCP protocol only.
            let lan_routes = Router::new()
                .route("/mcp", mcp_route())
                .layer(DefaultBodyLimit::max(65_536))
                .layer(axum::middleware::from_fn(private_peer))
                .with_state(state);
            tokio::try_join!(async { axum::serve(listener, routes).await }, async {
                axum::serve(
                    lan_listener,
                    lan_routes.into_make_service_with_connect_info::<SocketAddr>(),
                )
                .await
            },)?;
        } else {
            axum::serve(listener, routes).await?;
        }
        Ok::<_, anyhow::Error>(())
    };
    if managed {
        use tokio::io::AsyncReadExt;
        let mut stdin = tokio::io::stdin();
        let mut stop = [0u8];
        tokio::select! {
            result = serve => result?,
            result = stdin.read(&mut stop) => { result?; }
        }
    } else {
        serve.await?;
    }
    Ok(())
}

async fn private_peer(request: Request, next: axum::middleware::Next) -> Response {
    let private = request
        .extensions()
        .get::<ConnectInfo<SocketAddr>>()
        .is_some_and(|peer| matches!(peer.0.ip(), std::net::IpAddr::V4(ip) if ip.is_private()));
    if !private {
        return StatusCode::FORBIDDEN.into_response();
    }
    next.run(request).await
}
