use crate::Fault;
use anyhow::{Context, Result, bail, ensure};
use reqwest::{Method, Url};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::BTreeMap,
    ffi::OsString,
    io::Read,
    net::IpAddr,
    path::{Path, PathBuf},
    time::{Duration, SystemTime, UNIX_EPOCH},
};

mod credential;
mod host;
mod push;

pub const HELP: &str = "Remote access over HTTPS or loopback:
kb remote share --state DIR --data-dir DIR --workspace-id ID --name LABEL --write yes|no
kb remote unshare --state DIR --workspace-id ID
kb remote devices --state DIR\nkb remote join-code --state DIR  (rotates the join secret)
kb remote serve --state DIR --listen 127.0.0.1:PORT [--kb PATH] [--lan PRIVATE_IPV4]
kb remote workspaces --url ORIGIN --host-id UUID (join code on stdin)
kb remote enroll --url ORIGIN --host-id UUID --workspace-id ID --username NAME --credential PATH (JSON on stdin)
kb remote invite --state DIR --profile PATH
kb remote grant-write|revoke --state DIR --device DEVICE_ID
kb remote pair --url http://127.0.0.1:PORT --host-id UUID --credential PATH  (invite code on stdin)
kb remote resume-index --state DIR --device ID --job JOB [--kb PATH]
kb remote grant-source --state DIR --device ID --source-id SOURCE
kb remote push --credential PATH --source-id SOURCE --root DIR --manifest PATH --expected-revision N --key KEY
kb remote info --credential PATH
kb remote mcp-token --credential PATH  (returns the device Bearer token)
kb remote call --credential PATH --tool NAME  (JSON arguments on stdin)
kb mcp --remote PATH  (paired device credential)";

#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct Peer {
    dir: PathBuf,
    pub(crate) device: String,
    write: bool,
}
impl Peer {
    pub(crate) fn check_source(&self, p: &crate::Profile, id: &str) -> Result<()> {
        if host::source_allowed(self, p, id)? {
            Ok(())
        } else {
            Err(Fault("permission_denied").into())
        }
    }
    pub(crate) fn check(&self, path: &Path) -> Result<()> {
        host::peer_check(self, path)
    }
}

fn secret() -> String {
    format!(
        "{}{}",
        uuid::Uuid::new_v4().simple(),
        uuid::Uuid::new_v4().simple()
    )
}
fn now() -> Result<i64> {
    Ok(SystemTime::now()
        .duration_since(UNIX_EPOCH)?
        .as_secs()
        .try_into()?)
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Credential {
    url: String,
    host_id: String,
    device_id: String,
    token: String,
}

pub(crate) struct Client {
    url: Url,
    http: reqwest::Client,
    cred: Credential,
}
fn endpoint(value: &str) -> Result<Url> {
    let url = Url::parse(value)?;
    let ip = url
        .host_str()
        .and_then(|h| h.trim_matches(['[', ']']).parse::<IpAddr>().ok());
    ensure!(
        ((url.scheme() == "https" && url.host().is_some())
            || (url.scheme() == "http"
                && ip.is_some_and(|i| i.is_loopback())
                && url.port().is_some()))
            && url.username().is_empty()
            && url.password().is_none()
            && url.query().is_none()
            && url.fragment().is_none()
            && url.path() == "/",
        "expected HTTPS origin or numeric loopback HTTP origin with port"
    );
    Ok(url)
}
fn http() -> Result<reqwest::Client> {
    Ok(reqwest::Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(32))
        .build()?)
}
async fn response(mut r: reqwest::Response) -> Result<Value> {
    let status = r.status();
    let mut buf = Vec::new();
    while let Some(chunk) = r.chunk().await? {
        ensure!(
            buf.len() + chunk.len() <= 256 * 1024,
            "remote response too large"
        );
        buf.extend_from_slice(&chunk);
    }
    let v: Value = serde_json::from_slice(&buf).context("invalid host response")?;
    if !status.is_success() {
        let code = match v["error"].as_str() {
            Some("invalid_device" | "permission_denied" | "profile_unavailable") => {
                "permission_denied"
            }
            Some("conflict") => "conflict",
            Some("model_unavailable") => "model_unavailable",
            Some("previous_index_pending") => "previous_index_pending",
            Some("source_too_large") => "source_too_large",
            Some("result_too_large") => "result_too_large",
            Some("stale_evidence") => "stale_evidence",
            Some("job_unavailable") => "job_unavailable",
            Some("workspace_busy") => "workspace_busy",
            Some("evidence_unavailable") => "evidence_unavailable",
            Some("invalid_arguments") => "invalid_arguments",
            Some("query_failed") => "query_failed",
            Some("timeout") => "timeout",
            Some("invalid_invitation") => "invalid_invitation",
            Some("wrong_host") => "wrong_host",
            Some("version_mismatch") => "version_mismatch",
            _ => "remote_failure",
        };
        return Err(Fault(code).into());
    }
    Ok(v)
}
impl Client {
    pub(crate) fn load(path: &Path) -> Result<Self> {
        let cred = credential::read(path)?;
        ensure!(
            cred.token.len() == 64 && uuid::Uuid::parse_str(&cred.host_id).is_ok(),
            "invalid device credential"
        );
        Ok(Self {
            url: endpoint(&cred.url)?,
            http: http()?,
            cred,
        })
    }
    async fn request(&self, method: Method, path: &str, body: Option<&Value>) -> Result<Value> {
        let req = self
            .http
            .request(method, self.url.join(path)?)
            .bearer_auth(&self.cred.token)
            .header("x-heterokb-host", &self.cred.host_id)
            .header("x-heterokb-version", "1");
        let req = if let Some(body) = body {
            req.json(body)
        } else {
            req
        };
        response(
            req.send()
                .await
                .context("connect to the paired workspace host")?,
        )
        .await
    }
    async fn info(&self) -> Result<Value> {
        let v = self.request(Method::GET, "/v1/info", None).await?;
        ensure!(
            v["host_id"] == self.cred.host_id
                && v["device_id"] == self.cred.device_id
                && v["api_version"] == 1,
            "paired host identity or version mismatch"
        );
        Ok(v)
    }
    pub(crate) async fn tools(&self) -> Result<Vec<Value>> {
        self.info().await?["tools"]
            .as_array()
            .cloned()
            .context("host returned no capabilities")
    }
    pub(crate) async fn call(&self, name: &str, arguments: &Value) -> Result<Value> {
        let info = self.info().await?;
        let tools = info["tools"]
            .as_array()
            .context("host returned no capabilities")?;
        if !tools.iter().any(|t| t["name"] == name) {
            return Err(Fault("permission_denied").into());
        }
        let mut args = arguments
            .as_object()
            .cloned()
            .ok_or(Fault("invalid_arguments"))?;
        if args
            .remove("workspace_id")
            .is_some_and(|id| id != info["workspace_id"])
        {
            return Err(Fault("permission_denied").into());
        }
        match name {
            "apply_knowledge_change"
            | "push_source_delta"
            | "push_binary_chunk"
            | "resume_source_index"
            | "publish_host_facts" => {
                if name == "publish_host_facts" {
                    args.insert("kind".into(), json!("facts.publish"));
                }
                if name == "resume_source_index" {
                    args.insert("kind".into(), json!("source.index.resume"));
                }
                if name == "push_binary_chunk" {
                    args.insert("kind".into(), json!("source.chunk"));
                }
                if name == "push_source_delta" {
                    args.insert("kind".into(), json!("source.delta"));
                }
                args.insert("workspace_id".into(), info["workspace_id"].clone());
                self.request(Method::POST, "/v1/changes", Some(&Value::Object(args)))
                    .await
            }
            "get_job" => {
                let id = args
                    .get("job_id")
                    .and_then(Value::as_str)
                    .filter(|s| uuid::Uuid::parse_str(s).is_ok())
                    .ok_or(Fault("invalid_arguments"))?;
                if args.len() != 1 {
                    return Err(Fault("invalid_arguments").into());
                }
                self.request(Method::GET, &format!("/v1/jobs/{id}"), None)
                    .await
            }
            _ => {
                let mode = match name {
                    "list_active_tasks" => "list_active_tasks",
                    "forget_task" => "forget_task",
                    "resume_task" => "resume_task",
                    "save_task_step" => "save_task_step",
                    "report_retrieval_feedback" => "feedback",
                    "search_knowledge" => "search",
                    "analyze_change" => "impact",
                    "search_derived_knowledge" => "derived",
                    "search_related" => "related",
                    "query_knowledge" => "ask",
                    "get_evidence" => "evidence",
                    "check_claim_citations" => "claim_citations",
                    "get_catalog" => "catalog",
                    "query_sql" => "sql",
                    "prepare_agent_task" => "agent_task",
                    "recall_memories" => "memory",
                    "memory_history" => "memory_history",
                    _ => return Err(Fault("permission_denied").into()),
                };
                self.request(
                    Method::POST,
                    "/v1/query",
                    Some(
                        &json!({"mode":mode,"workspace_id":info["workspace_id"],"arguments":args}),
                    ),
                )
                .await
            }
        }
    }
}
fn stdin(limit: u64) -> Result<Vec<u8>> {
    let mut bytes = Vec::new();
    std::io::stdin()
        .lock()
        .take(limit + 1)
        .read_to_end(&mut bytes)?;
    ensure!(bytes.len() as u64 <= limit, "stdin exceeded input budget");
    Ok(bytes)
}
async fn pair(url: &str, host_id: &str, path: &Path) -> Result<Value> {
    let url = endpoint(url)?;
    ensure!(
        uuid::Uuid::parse_str(host_id).is_ok(),
        "invalid expected host identity"
    );
    ensure!(!path.try_exists()?, "choose a new device credential file");
    let http = http()?;
    let info = response(http.get(url.join("/v1/info")?).send().await?).await?;
    ensure!(
        info["host_id"] == host_id && info["api_version"] == 1,
        "host identity or protocol version mismatch"
    );
    let bytes = stdin(256)?;
    let code = std::str::from_utf8(&bytes)?.trim();
    ensure!(code.len() == 64, "expected a one-time invitation on stdin");
    let v = response(
        http.post(url.join("/v1/pair")?)
            .header("x-heterokb-host", host_id)
            .header("x-heterokb-version", "1")
            .json(&json!({"code":code}))
            .send()
            .await?,
    )
    .await?;
    ensure!(
        v["host_id"] == host_id && v["api_version"] == 1,
        "paired host identity or protocol version mismatch"
    );
    let device = v["device_id"].as_str().context("missing device identity")?;
    let token = v["token"]
        .as_str()
        .filter(|v| v.len() == 64)
        .context("invalid device credential")?;
    credential::save(
        path,
        &Credential {
            url: url.to_string(),
            host_id: host_id.into(),
            device_id: device.into(),
            token: token.into(),
        },
    )?;
    Ok(json!({"host_id":host_id,"device_id":device,"status":"paired"}))
}
pub async fn run(args: &[OsString], kb: Option<PathBuf>) -> Result<()> {
    let args = args
        .iter()
        .map(|v| v.to_str().context("argument must be UTF-8"))
        .collect::<Result<Vec<_>>>()?;
    let Some((&command, rest)) = args.split_first() else {
        bail!("{HELP}")
    };
    let allowed: &[&str] = match command {
        "serve" => &["--state", "--listen", "--kb", "--lan", "--lifetime"],
        #[cfg(windows)]
        "desktop-mcp" => &["--state"],
        "share" => &[
            "--state",
            "--data-dir",
            "--workspace-id",
            "--name",
            "--write",
        ],
        "rename-share" => &["--state","--data-dir","--workspace-id","--name"],
        "unshare" => &["--state", "--workspace-id"],
        "devices" | "join-code" => &["--state"],
        "invite" => &["--state", "--profile"],
        "resume-index" => &["--state", "--device", "--job", "--kb"],
        "grant-source" => &["--state", "--device", "--source-id"],
        "push" => &[
            "--credential",
            "--source-id",
            "--root",
            "--manifest",
            "--expected-revision",
            "--key",
        ],
        "grant-write" | "revoke" => &["--state", "--device"],
        "workspaces" => &["--url", "--host-id"],
        "enroll" => &[
            "--url",
            "--host-id",
            "--workspace-id",
            "--username",
            "--credential",
        ],
        "pair" => &["--url", "--host-id", "--credential"],
        "info" | "mcp-token" => &["--credential"],
        "call" => &["--credential", "--tool"],
        "--help" | "-h" => {
            println!("{HELP}");
            return Ok(());
        }
        _ => bail!("{HELP}"),
    };
    ensure!(rest.len().is_multiple_of(2), "{HELP}");
    let mut opts = BTreeMap::new();
    for opt in rest.chunks_exact(2) {
        ensure!(
            allowed.contains(&opt[0]) && opts.insert(opt[0], opt[1]).is_none(),
            "unknown or duplicate option"
        );
    }
    let get = |key: &str| {
        opts.get(key)
            .copied()
            .with_context(|| format!("missing {key}"))
    };
    let path = |key: &str| get(key).map(Path::new);
    let output = match command {
        "serve" => {
            ensure!(
                opts.get("--lifetime").is_none_or(|value| *value == "stdin"),
                "invalid server lifetime"
            );
            return host::serve(
                path("--state")?,
                get("--listen")?.parse()?,
                opts.get("--kb").map(PathBuf::from).or(kb),
                opts.get("--lan").map(|ip| ip.parse()).transpose()?,
                opts.contains_key("--lifetime"),
            )
            .await;
        }
        #[cfg(windows)]
        "desktop-mcp" => host::manage(path("--state")?, &stdin(32_768)?).await?,
        "share" => host::directory::share(
            path("--state")?,
            path("--data-dir")?,
            get("--workspace-id")?,
            get("--name")?,
            get("--write")?,
        )?,
        "rename-share" => host::directory::rename(path("--state")?,path("--data-dir")?,get("--workspace-id")?,get("--name")?)?,
        "unshare" => host::directory::unshare(path("--state")?, get("--workspace-id")?)?,
        "devices" => host::directory::devices(path("--state")?)?,
        "join-code" => host::directory::rotate(path("--state")?)?,
        "invite" => host::invite(path("--state")?, path("--profile")?)?,
        "resume-index" => {
            host::resume_job(
                path("--state")?,
                get("--device")?,
                get("--job")?,
                opts.get("--kb").map(Path::new).or(kb.as_deref()),
            )
            .await?
        }
        "grant-source" => {
            host::grant_source(path("--state")?, get("--device")?, get("--source-id")?)?
        }
        "push" => {
            let client = Client::load(path("--credential")?)?;
            let entries = push::entries(
                &client,
                get("--source-id")?,
                get("--key")?,
                path("--root")?,
                path("--manifest")?,
            )
            .await?;
            let args = json!({"entries":entries,"expected_revision":get("--expected-revision")?.parse::<i64>()?,"idempotency_key":get("--key")?,"source_id":get("--source-id")?});
            client.call("push_source_delta", &args).await?
        }
        "grant-write" | "revoke" => {
            host::change_device(path("--state")?, get("--device")?, command == "grant-write")?
        }
        "workspaces" | "enroll" => {
            let url = endpoint(get("--url")?)?;
            let id = get("--host-id")?;
            ensure!(uuid::Uuid::parse_str(id).is_ok(), "invalid host identity");
            let input = stdin(1024)?;
            let http = http()?;
            let request = |method, route: &str| -> Result<_> {
                Ok(http
                    .request(method, url.join(route)?)
                    .header("x-heterokb-host", id)
                    .header("x-heterokb-version", "1"))
            };
            if command == "workspaces" {
                let code = std::str::from_utf8(&input)?.trim();
                response(
                    request(Method::GET, "/v1/workspaces")?
                        .bearer_auth(code)
                        .send()
                        .await?,
                )
                .await?
            } else {
                let file = path("--credential")?;
                ensure!(!file.try_exists()?, "choose a new credential file");
                let args: Value = serde_json::from_slice(&input)?;
                let code = args["join_code"].as_str().context("expected join_code")?;
                let v=response(request(Method::POST,"/v1/enroll")?.bearer_auth(code)
                    .json(&json!({"username":get("--username")?,"workspace_id":get("--workspace-id")?,"recovery_key":args["recovery_key"],"transfer_code":args["transfer_code"]}))
                    .send().await?).await?;
                ensure!(
                    v["host_id"] == id && v["api_version"] == 1,
                    "unexpected server"
                );
                credential::save(
                    file,
                    &Credential {
                        url: url.to_string(),
                        host_id: id.into(),
                        device_id: v["device_id"].as_str().context("missing device")?.into(),
                        token: v["token"]
                            .as_str()
                            .filter(|s| s.len() == 64)
                            .context("invalid token")?
                            .into(),
                    },
                )?;
                json!({"device_id":v["device_id"],"workspace_id":v["workspace_id"],"recovery_key":v["recovery_key"]})
            }
        }
        "pair" => pair(get("--url")?, get("--host-id")?, path("--credential")?).await?,
        "info" => Client::load(path("--credential")?)?.info().await?,
        "mcp-token" => {
            let credential = credential::read(path("--credential")?)?;
            println!("{}", credential.token);
            return Ok(());
        }
        "call" => {
            Client::load(path("--credential")?)?
                .call(get("--tool")?, &serde_json::from_slice(&stdin(65_536)?)?)
                .await?
        }
        _ => unreachable!(),
    };
    println!("{}", serde_json::to_string(&output)?);
    Ok(())
}
