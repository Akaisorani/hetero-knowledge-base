use std::{
    fs::{self, File, OpenOptions},
    io::Read,
    path::{Path, PathBuf},
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

use anyhow::{Context, Result, bail, ensure};
use reqwest::{RequestBuilder, StatusCode, Url, header::HeaderValue};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};

use super::{Client, Protocol, Settings, vault};

const CONFIG_ENV: &str = "KB_ENTERPRISE_MODEL_CONFIG";
const BUDGET: usize = 16 * 1024;

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Config {
    api_url: String,
    model: String,
    user_agent: Option<String>,
    #[serde(default)]
    stream: bool,
    auth: Auth,
}

#[derive(Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case", deny_unknown_fields)]
enum Auth {
    #[serde(rename = "oauth_device")]
    OAuthDevice {
        client_id: String,
        scope: String,
        device_url: String,
        token_url: String,
        revoke_url: String,
    },
    SessionExchange {
        exchange_url: String,
        refresh_url: String,
        revoke_url: String,
    },
}

#[derive(Serialize, Deserialize)]
struct Session {
    binding: String,
    access: String,
    refresh: String,
    expires_at: u64,
}

#[derive(Deserialize)]
struct Grant {
    access_token: String,
    refresh_token: Option<String>,
    expires_in: u64,
}

#[derive(Deserialize)]
struct Device {
    device_code: String,
    user_code: String,
    verification_uri: String,
    expires_in: u64,
    interval: Option<u64>,
}

fn now() -> Result<u64> {
    Ok(SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs())
}

fn endpoint(value: &str) -> Result<Url> {
    let url = Url::parse(value).context("invalid enterprise URL")?;
    let loopback = matches!(url.host_str(), Some("localhost" | "127.0.0.1" | "[::1]"));
    ensure!(
        url.host_str().is_some()
            && (url.scheme() == "https" || (url.scheme() == "http" && loopback))
            && url.username().is_empty()
            && url.password().is_none()
            && url.fragment().is_none()
            && url.query().is_none(),
        "enterprise endpoints require HTTPS, or loopback HTTP for tests, and no embedded credentials"
    );
    Ok(url)
}

fn secret(value: &str) -> Result<()> {
    ensure!(
        (1..=4096).contains(&value.len()) && value.bytes().all(|b| b.is_ascii_graphic()),
        "invalid enterprise credential format"
    );
    Ok(())
}

fn installed_root() -> Result<PathBuf> {
    let root = std::env::var_os("LOCALAPPDATA")
        .context("enterprise authentication requires Windows LOCALAPPDATA")?;
    let root = PathBuf::from(root);
    ensure!(root.is_absolute(), "LOCALAPPDATA must be absolute");
    Ok(root.join("com.heterokb.desktop"))
}

async fn lock(deadline: Instant) -> Result<File> {
    let root = installed_root()?;
    fs::create_dir_all(&root)?;
    let file = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(root.join("enterprise-model.lock"))?;
    loop {
        match file.try_lock() {
            Ok(()) => return Ok(file),
            Err(fs::TryLockError::WouldBlock) => {
                tokio::time::sleep(
                    deadline
                        .saturating_duration_since(Instant::now())
                        .min(Duration::from_millis(100)),
                )
                .await
            }
            Err(error) => return Err(error.into()),
        }
        ensure!(
            Instant::now() < deadline,
            "enterprise credential operation is busy"
        );
    }
}

impl Config {
    fn read(path: &Path) -> Result<Self> {
        let mut bytes = Vec::new();
        File::open(path)?
            .take(BUDGET as u64 + 1)
            .read_to_end(&mut bytes)?;
        ensure!(
            bytes.len() <= BUDGET,
            "enterprise model configuration is too large"
        );
        let config: Self =
            serde_json::from_slice(&bytes).context("invalid enterprise model configuration")?;
        config.validate()?;
        Ok(config)
    }

    fn validate(&self) -> Result<()> {
        self.settings().endpoint()?;
        if let Some(agent) = &self.user_agent {
            ensure!(
                !agent.trim().is_empty()
                    && agent.len() <= 128
                    && HeaderValue::from_str(agent).is_ok(),
                "invalid User-Agent"
            );
        }
        let (start, refresh, revoke) = match &self.auth {
            Auth::OAuthDevice {
                client_id,
                scope,
                device_url,
                token_url,
                revoke_url,
            } => {
                ensure!(
                    !client_id.trim().is_empty() && client_id.len() <= 256 && scope.len() <= 512,
                    "invalid OAuth client ID or scope"
                );
                (device_url, token_url, revoke_url)
            }
            Auth::SessionExchange {
                exchange_url,
                refresh_url,
                revoke_url,
            } => (exchange_url, refresh_url, revoke_url),
        };
        let origin = endpoint(start)?.origin();
        ensure!(
            endpoint(refresh)?.origin() == origin && endpoint(revoke)?.origin() == origin,
            "enterprise authentication endpoints must use one registered origin"
        );
        Ok(())
    }

    pub(super) fn selected() -> Result<Option<Self>> {
        if let Some(path) = std::env::var_os(CONFIG_ENV) {
            return Self::read(Path::new(&path)).map(Some);
        }
        let Ok(root) = installed_root() else {
            return Ok(None);
        };
        let path = root.join("enterprise-model.json");
        if path.try_exists()? {
            Self::read(&path).map(Some)
        } else {
            Ok(None)
        }
    }

    fn settings(&self) -> Settings {
        Settings {
            protocol: Protocol::ChatCompletions,
            api_url: self.api_url.clone(),
            model: self.model.clone(),
        }
    }

    fn binding(&self) -> Result<String> {
        Ok(format!("{:x}", Sha256::digest(serde_json::to_vec(self)?)))
    }

    pub(super) fn status(&self) -> Result<Value> {
        let binding = self.binding()?;
        Ok(json!({
            "api_url": self.api_url,
            "model": self.model,
            "protocol": "chat_completions",
            "endpoint": self.settings().endpoint()?.as_str(),
            "auth_mode": match self.auth { Auth::OAuthDevice { .. } => "oauth_device", _ => "session_exchange" },
            "stream": self.stream,
            "signed_in": vault::load_enterprise::<Session>()?.is_some_and(|s| s.binding == binding),
        }))
    }

    pub(super) fn model_client(self, timeout: u64) -> Result<Client> {
        let settings = self.settings();
        let endpoint = settings.endpoint()?;
        let mut client = Client::from_settings(settings, endpoint, String::new(), timeout)?;
        client.enterprise = Some(self);
        Ok(client)
    }

    fn request(&self, url: &str, deadline: Instant) -> Result<RequestBuilder> {
        let url = endpoint(url)?;
        let remaining = deadline.saturating_duration_since(Instant::now());
        ensure!(!remaining.is_zero(), "enterprise authentication timed out");
        let mut builder = reqwest::Client::builder().redirect(reqwest::redirect::Policy::none());
        if url.scheme() == "http" {
            builder = builder.no_proxy();
        } else {
            builder = builder.https_only(true);
        }
        Ok(self.agent(builder.build()?.post(url).timeout(remaining)))
    }

    fn agent(&self, request: RequestBuilder) -> RequestBuilder {
        match &self.user_agent {
            Some(agent) => request.header(reqwest::header::USER_AGENT, agent),
            None => request,
        }
    }

    pub(super) fn stream(&self) -> bool {
        self.stream
    }

    pub(super) fn authorize(&self, request: RequestBuilder, token: &str) -> Result<RequestBuilder> {
        let request = self.agent(request);
        match self.auth {
            Auth::OAuthDevice { .. } => Ok(request.bearer_auth(token)),
            Auth::SessionExchange { .. } => {
                let mut token = HeaderValue::from_str(token)
                    .map_err(|_| anyhow::anyhow!("invalid platform token"))?;
                token.set_sensitive(true);
                Ok(request.header("x-auth-token", token))
            }
        }
    }

    fn persist(&self, grant: Grant, previous: Option<String>) -> Result<Session> {
        secret(&grant.access_token)?;
        let refresh = grant
            .refresh_token
            .or(previous)
            .context("enterprise issuer did not return a refresh credential")?;
        secret(&refresh)?;
        ensure!(
            (1..=86_400).contains(&grant.expires_in),
            "invalid enterprise token lifetime"
        );
        let session = Session {
            binding: self.binding()?,
            access: grant.access_token,
            refresh,
            expires_at: now()? + grant.expires_in,
        };
        vault::save_enterprise(&session)?;
        Ok(session)
    }

    async fn login(&self, deadline: Instant) -> Result<Grant> {
        match &self.auth {
            Auth::SessionExchange { exchange_url, .. } => {
                let mut value = String::new();
                std::io::stdin()
                    .lock()
                    .take(4097)
                    .read_to_string(&mut value)
                    .context("read authorized SSO session")?;
                ensure!(value.len() <= 4096, "SSO session exceeds byte limit");
                let session = value.trim();
                secret(session)?;
                self.grant(self.request(exchange_url, deadline)?.json(&json!({
                    "session": session, "audience": self.settings().endpoint()?.as_str(),
                })))
                .await
            }
            Auth::OAuthDevice {
                client_id,
                scope,
                device_url,
                token_url,
                ..
            } => {
                let (status, body) = response(
                    self.request(device_url, deadline)?
                        .form(&[("client_id", client_id), ("scope", scope)]),
                )
                .await?;
                ensure!(
                    status.is_success(),
                    "OAuth device authorization failed with HTTP {status}"
                );
                let device: Device = serde_json::from_value(body)
                    .map_err(|_| anyhow::anyhow!("invalid device authorization"))?;
                secret(&device.device_code)?;
                secret(&device.user_code)?;
                ensure!(device.user_code.len() <= 128, "invalid device user code");
                let verification = endpoint(&device.verification_uri)?;
                ensure!(
                    verification.origin() == endpoint(device_url)?.origin(),
                    "unregistered verification origin"
                );
                ensure!(
                    (1..=900).contains(&device.expires_in),
                    "invalid device authorization lifetime"
                );
                let mut interval = device.interval.unwrap_or(5).max(1);
                let deadline =
                    deadline.min(Instant::now() + Duration::from_secs(device.expires_in));
                eprintln!("Open {verification} and enter code {}", device.user_code);
                loop {
                    let delay = Duration::from_secs(interval);
                    ensure!(
                        delay < deadline.saturating_duration_since(Instant::now()),
                        "device authorization expired"
                    );
                    tokio::time::sleep(delay).await;
                    let form = [
                        ("grant_type", "urn:ietf:params:oauth:grant-type:device_code"),
                        ("client_id", client_id),
                        ("device_code", &device.device_code),
                    ];
                    let (status, body) =
                        response(self.request(token_url, deadline)?.form(&form)).await?;
                    if status.is_success() {
                        return serde_json::from_value(body)
                            .map_err(|_| anyhow::anyhow!("invalid enterprise token response"));
                    }
                    match body["error"].as_str() {
                        Some("authorization_pending") => {}
                        Some("slow_down") => interval = interval.saturating_add(5),
                        _ => bail!("OAuth device token request rejected with HTTP {status}"),
                    }
                }
            }
        }
    }

    async fn grant(&self, request: RequestBuilder) -> Result<Grant> {
        let (status, body) = response(request).await?;
        ensure!(
            status.is_success(),
            "enterprise credential rejected with HTTP {status}; sign in again if revoked"
        );
        serde_json::from_value(body)
            .map_err(|_| anyhow::anyhow!("invalid enterprise token response"))
    }

    pub(super) async fn token(&self, rejected: Option<&str>, deadline: Instant) -> Result<String> {
        let _lock = lock(deadline).await?;
        let current = self.session()?;
        if current.expires_at > now()? && rejected != Some(current.access.as_str()) {
            return Ok(current.access);
        }
        let request = match &self.auth {
            Auth::OAuthDevice { token_url, client_id, .. } => self.request(token_url, deadline)?.form(&[
                ("grant_type", "refresh_token"), ("client_id", client_id), ("refresh_token", &current.refresh),
            ]),
            Auth::SessionExchange { refresh_url, .. } => self.request(refresh_url, deadline)?.json(&json!({
                "refresh_token": current.refresh, "audience": self.settings().endpoint()?.as_str(),
            })),
        };
        let grant = self.grant(request).await?;
        Ok(self.persist(grant, Some(current.refresh))?.access)
    }

    fn session(&self) -> Result<Session> {
        let current = vault::load_enterprise::<Session>()?
            .context("enterprise model requires kb llm-auth login")?;
        ensure!(
            current.binding == self.binding()?,
            "enterprise model configuration changed; log in again with the selected configuration"
        );
        Ok(current)
    }

    async fn revoke(&self, deadline: Instant) -> Result<()> {
        let current = self.session()?;
        let request = match &self.auth {
            Auth::OAuthDevice { revoke_url, client_id, .. } => self.request(revoke_url, deadline)?.form(&[
                ("token", current.refresh.as_str()), ("token_type_hint", "refresh_token"), ("client_id", client_id.as_str())
            ]),
            Auth::SessionExchange { revoke_url, .. } => self.request(revoke_url, deadline)?.json(&json!({
                "refresh_token": current.refresh, "audience": self.settings().endpoint()?.as_str(),
            })),
        };
        let reply = request
            .send()
            .await
            .map_err(|_| anyhow::anyhow!("enterprise revocation request failed"))?;
        ensure!(
            reply.status().is_success(),
            "enterprise revocation returned HTTP {}",
            reply.status()
        );
        vault::remove_enterprise()
    }
}

async fn response(request: RequestBuilder) -> Result<(StatusCode, Value)> {
    let mut reply = request
        .send()
        .await
        .map_err(|_| anyhow::anyhow!("enterprise authentication request failed"))?;
    let status = reply.status();
    let mut body = Vec::new();
    while let Some(chunk) = reply
        .chunk()
        .await
        .map_err(|_| anyhow::anyhow!("enterprise authentication response interrupted"))?
    {
        ensure!(
            body.len() + chunk.len() <= BUDGET,
            "enterprise authentication response exceeds byte limit"
        );
        body.extend(chunk);
    }
    let value = serde_json::from_slice(&body).unwrap_or(Value::Null);
    Ok((status, value))
}

pub(crate) async fn run(args: &[std::ffi::OsString]) -> Result<()> {
    ensure!(
        args.len() == 1,
        "kb llm-auth login|status|refresh|revoke|forget"
    );
    let operation = args[0].to_str().context("invalid enterprise operation")?;
    let deadline = Instant::now() + Duration::from_secs(300);
    if operation == "forget" {
        let _lock = lock(deadline).await?;
        vault::remove_enterprise()?;
        println!("{}", json!({"signed_in":false}));
        return Ok(());
    }
    let config = Config::selected()?.with_context(|| format!("configure {CONFIG_ENV} first"))?;
    match operation {
        "login" => {
            let _lock = lock(deadline).await?;
            let grant = config.login(deadline).await?;
            config.persist(grant, None)?;
        }
        "refresh" => {
            let current = config.session()?;
            config.token(Some(&current.access), deadline).await?;
        }
        "revoke" => {
            let _lock = lock(deadline).await?;
            config.revoke(deadline).await?;
        }
        "status" => {}
        _ => bail!("kb llm-auth login|status|refresh|revoke|forget"),
    }
    println!("{}", config.status()?);
    Ok(())
}
