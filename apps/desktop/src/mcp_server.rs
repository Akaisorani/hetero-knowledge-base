use std::{
    collections::BTreeSet,
    fs,
    io::ErrorKind,
    net::{Ipv4Addr, UdpSocket},
    path::{Path, PathBuf},
    process::Stdio,
    time::Duration,
};

use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use tauri::{AppHandle, State};
use tokio::{
    io::{AsyncBufReadExt, AsyncReadExt, BufReader},
    process::{Child, Command},
    sync::{Mutex, oneshot},
};

use crate::{app_data, message, run_worker, worker};

const HIDDEN: u32 = 0x08000000;

#[derive(Default)]
pub struct McpServer(Mutex<Option<Running>>);

struct Running {
    child: Child,
    addresses: Addresses,
}

#[derive(Deserialize, Serialize)]
struct Addresses {
    local: String,
    lan: Option<String>,
}

#[derive(Deserialize, Serialize)]
pub struct Network {
    port: u16,
    lan_ip: Option<Ipv4Addr>,
}

impl Default for Network {
    fn default() -> Self {
        Self {
            port: 8787,
            lan_ip: None,
        }
    }
}

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "snake_case")]
pub enum Request {
    Show,
    Start {
        network: Network,
    },
    Stop,
    Devices,
    Create {
        name: String,
        workspace: PathBuf,
        allow_write: bool,
        project: Option<Value>,
    },
    CloseProject {
        project_id: String,
        workspace: PathBuf,
    },
    TeamCall {
        project: Value,
        workspace: PathBuf,
        tool: String,
        arguments: Value,
    },
    Cleanup {
        device: String,
        confirmation: Option<String>,
    },
    Permission {
        device: String,
        allow_write: bool,
    },
    Revoke {
        device: String,
    },
    Credential {
        device: String,
    },
    Firewall,
}

#[tauri::command]
pub async fn mcp_server(
    app: AppHandle,
    state: State<'_, McpServer>,
    request: Request,
) -> Result<Value, String> {
    let directory = app_data(&app)?.join("mcp-server");
    let store = directory.join("access");
    let settings = directory.join("network.json");
    let executable = worker(&app)?;
    let mut running = state.0.lock().await;
    if let Some(process) = &mut *running
        && process.child.try_wait().map_err(message)?.is_some()
    {
        *running = None;
    }
    match request {
        Request::Show => {
            let network = read_network(&settings)?;
            let ips = local_ipv4().await;
            Ok(
                json!({"running":running.as_ref().map(|host| &host.addresses),
                "network":network,"ips":ips,"service_path":executable}),
            )
        }
        Request::Start { network } => {
            if let Some(process) = &*running {
                return Ok(json!({"running":process.addresses}));
            }
            if network.port < 1024
                || network
                    .lan_ip
                    .is_some_and(|ip| !ip.is_private() || UdpSocket::bind((ip, 0)).is_err())
            {
                return Err("请选择本机的专用局域网地址，端口需在 1024 到 65535 之间。".into());
            }
            fs::create_dir_all(&directory).map_err(message)?;
            let process = start(&executable, &store, &network).await?;
            let temporary = settings.with_extension("writing");
            fs::write(&temporary, serde_json::to_vec(&network).map_err(message)?)
                .map_err(message)?;
            fs::rename(&temporary, &settings).map_err(message)?;
            let result = json!({"running":process.addresses});
            *running = Some(process);
            Ok(result)
        }
        Request::Stop => {
            if let Some(mut process) = running.take() {
                // Closing the ownership pipe also stops the server if the app exits.
                drop(process.child.stdin.take());
                match tokio::time::timeout(Duration::from_secs(3), process.child.wait()).await {
                    Ok(result) => {
                        result.map_err(message)?;
                    }
                    Err(_) => process.child.kill().await.map_err(message)?,
                }
            }
            Ok(json!({"running":null}))
        }
        Request::Devices => manage(&executable, &store, json!({"action":"list"})).await,
        Request::CloseProject {project_id,workspace} => manage(&executable,&store,json!({
            "action":"close_project","project_id":project_id,"workspace":workspace
        })).await,
        Request::TeamCall {project,workspace,tool,arguments} => manage(&executable,&store,json!({
            "action":"team_call","project":project,"workspace":workspace,"tool":tool,"arguments":arguments
        })).await,
        Request::Create {
            name,
            workspace,
            allow_write,project,
        } => {
            manage(
                &executable,
                &store,
                json!({
                    "action":"create","name":name,"workspace":workspace,"allow_write":allow_write,"project":project
                }),
            )
            .await
        }
        Request::Permission {
            device,
            allow_write,
        } => {
            manage(
                &executable,
                &store,
                json!({
                    "action":"permission","device":device,"allow_write":allow_write
                }),
            )
            .await
        }
        Request::Cleanup {device,confirmation} => manage(&executable,&store,json!({
            "action":"cleanup","device":device,"confirmation":confirmation
        })).await,
        Request::Revoke { device } => {
            manage(
                &executable,
                &store,
                json!({"action":"revoke","device":device}),
            )
            .await
        }
        Request::Credential { device } => {
            manage(
                &executable,
                &store,
                json!({"action":"credential","device":device}),
            )
            .await
        }
        Request::Firewall => {
            Command::new(system_program("control.exe")?)
                .args(["/name", "Microsoft.WindowsFirewall"])
                .creation_flags(HIDDEN)
                .spawn()
                .map_err(message)?;
            Ok(Value::Null)
        }
    }
}

async fn manage(executable: &Path, store: &Path, data: Value) -> Result<Value, String> {
    let (_guard, receiver) = oneshot::channel();
    run_worker(
        executable,
        vec![
            "remote".into(),
            "desktop-mcp".into(),
            "--state".into(),
            store.into(),
        ],
        Some(data.to_string()),
        None,
        receiver,
    )
    .await
}

fn read_network(path: &Path) -> Result<Network, String> {
    match fs::read(path) {
        Ok(bytes) => serde_json::from_slice(&bytes).map_err(message),
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(Network::default()),
        Err(error) => Err(message(error)),
    }
}

async fn start(executable: &Path, store: &Path, network: &Network) -> Result<Running, String> {
    let address = format!("127.0.0.1:{}", network.port);
    let mut command = Command::new(executable);
    super::compute::configure(&mut command, "remote");
    command
        .args(["remote", "serve", "--state"])
        .arg(store)
        .args(["--listen", &address, "--lifetime", "stdin"])
        .current_dir(executable.parent().ok_or("缺少查询组件目录。")?);
    if let Some(ip) = network.lan_ip {
        command.arg("--lan").arg(ip.to_string());
    }
    let mut child = command
        .creation_flags(HIDDEN)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .kill_on_drop(true)
        .spawn()
        .map_err(message)?;
    let mut stdout = BufReader::new(child.stdout.take().ok_or("无法读取服务状态。")?);
    let mut line = String::new();
    let size = tokio::time::timeout(Duration::from_secs(10), stdout.read_line(&mut line))
        .await
        .map_err(|_| "MCP 服务启动超时。")?
        .map_err(message)?;
    if size == 0 {
        let mut reason = String::new();
        if let Some(stream) = child.stderr.take() {
            let _ = tokio::time::timeout(
                Duration::from_secs(2),
                stream.take(1024).read_to_string(&mut reason),
            )
            .await;
        }
        return Err(format!(
            "MCP 服务无法启动。请核对端口是否被占用。{}",
            reason.trim()
        ));
    }
    let addresses = serde_json::from_str(&line).map_err(message)?;
    Ok(Running { child, addresses })
}

fn system_program(name: &str) -> Result<PathBuf, String> {
    std::env::var_os("SystemRoot")
        .map(PathBuf::from)
        .map(|root| root.join("System32").join(name))
        .ok_or_else(|| "找不到 Windows 系统目录。".into())
}

async fn local_ipv4() -> Vec<Ipv4Addr> {
    let Ok(executable) = system_program("ipconfig.exe") else {
        return Vec::new();
    };
    let Ok(output) = Command::new(executable)
        .creation_flags(HIDDEN)
        .output()
        .await
    else {
        return Vec::new();
    };
    // Address syntax is stable across localized Windows output. A bind probe excludes gateways.
    let local: BTreeSet<_> = String::from_utf8_lossy(&output.stdout)
        .split(|ch: char| !ch.is_ascii_digit() && ch != '.')
        .filter_map(|value| value.parse::<Ipv4Addr>().ok())
        .filter(|ip| ip.is_private() && UdpSocket::bind((*ip, 0)).is_ok())
        .collect();
    // A UDP connect selects an interface without sending packets.
    let preferred = UdpSocket::bind("0.0.0.0:0").ok().and_then(|socket| {
        socket.connect("192.0.2.1:9").ok()?;
        match socket.local_addr().ok()?.ip() {
            std::net::IpAddr::V4(ip) if local.contains(&ip) => Some(ip),
            _ => None,
        }
    });
    preferred
        .into_iter()
        .chain(local.into_iter().filter(|ip| Some(*ip) != preferred))
        .collect()
}
