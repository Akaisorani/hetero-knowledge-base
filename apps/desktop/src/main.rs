#![cfg_attr(target_os = "windows", windows_subsystem = "windows")]

use std::{
    ffi::OsString,
    fs,
    io::{ErrorKind, Write},
    path::{Path, PathBuf},
    sync::Mutex,
};

use serde::{Deserialize, Serialize};
use tauri::{AppHandle, Manager, State};
use tauri_plugin_dialog::DialogExt;
use tokio::sync::oneshot;

mod model_provider;
mod agent_setup;
mod updates;
mod background_scan;
mod connectors;
mod cloud;
mod mcp_server;
mod links;
mod source_watch;
mod scheduler;
mod library_ui;
mod resident;
mod process_worker;
use process_worker::{run_worker,WorkerOptions};
mod compute;
mod local_models;
mod tray;

#[derive(Serialize)]
struct Defaults {
    local_models: serde_json::Value,
    version: &'static str,
    workspace: PathBuf,
    example_workspace: PathBuf,
    fraud: PathBuf,
    model: Option<PathBuf>,
    demo_sql: &'static str,
    hybrid_sql: &'static str,
    multimodal_sql: &'static str,
}

#[tauri::command]
fn defaults(app: AppHandle) -> Result<Defaults, String> {
    compute::initialize(&app)?;
    app_defaults(&app)
}

fn example_directory(app: &AppHandle) -> Result<PathBuf, String> {
    if let Some(project) = std::env::var_os("KB_DESKTOP_PROJECT") {
        return Ok(PathBuf::from(project).join(".local/desktop-examples"));
    }
    Ok(app_data(app)?.join("examples"))
}

fn app_data(app: &AppHandle) -> Result<PathBuf, String> {
    if let Some(local) = std::env::var_os("LOCALAPPDATA")
        .map(PathBuf::from)
        .filter(|path| path.is_absolute())
    {
        return Ok(local.join(&app.config().identifier));
    }
    app.path().app_local_data_dir().map_err(message)
}

fn app_defaults(app: &AppHandle) -> Result<Defaults, String> {
    let app_data = app_data(app)?;
    let project = std::env::var_os("KB_DESKTOP_PROJECT").map(PathBuf::from);
    let fraud = project
        .as_ref()
        .map(|path| path.join(".local/fraud-v02"))
        .filter(|path| path.join(".fraud-fixture").is_file())
        .unwrap_or_else(|| app_data.join("fraud-demo"));
    let model = project
        .map(|path| path.join(".local/models/multilingual-e5-small"))
        .filter(|path| path.join("model.onnx").is_file())
        .or_else(|| {
            let runtime = worker(app).ok()?;
            let model = runtime.parent()?.join("model");
            model.join("model.onnx").is_file().then_some(model)
        });
    Ok(Defaults {
        local_models: local_models::preferences(&app_data.join("models")),
        version: env!("CARGO_PKG_VERSION"),
        workspace: app_data.join("knowledge"),
        example_workspace: example_directory(app)?.join("knowledge-v1"),
        fraud,
        model,
        demo_sql: include_str!("../../../fixtures/fraud/fraud.sql"),
        hybrid_sql: include_str!("../../../fixtures/fraud/fraud-hybrid.sql"),
        multimodal_sql: include_str!("../../../fixtures/fraud/fraud-multimodal.sql"),
    })
}

#[tauri::command]
async fn choose_folder(app: AppHandle) -> Result<Option<PathBuf>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        app.dialog()
            .file()
            .blocking_pick_folder()
            .map(|path| path.into_path().map_err(message))
            .transpose()
    })
    .await
    .map_err(message)?
}

#[tauri::command]
async fn choose_file(app: AppHandle) -> Result<Option<PathBuf>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        app.dialog()
            .file()
            .blocking_pick_file()
            .map(|path| path.into_path().map_err(message))
            .transpose()
    })
    .await
    .map_err(message)?
}

#[tauri::command]
fn locate_file(path: PathBuf) -> Result<(), String> {
    if !path.is_file() {
        return Err("找不到原始文件。请检查文件是否已移动。".into());
    }
    let explorer = std::env::var_os("SystemRoot")
        .map(PathBuf::from)
        .ok_or("无法定位 Windows 资源管理器")?
        .join("explorer.exe");
    std::process::Command::new(explorer)
        .arg("/select,")
        .arg(path)
        .spawn()
        .map_err(message)?;
    Ok(())
}

#[tauri::command]
fn open_workspace_folder(path: PathBuf) -> Result<(), String> {
    if !path.is_absolute() || !path.is_dir() {
        return Err("知识库目录尚未创建。完成首次索引后可打开。".into());
    }
    let explorer = std::env::var_os("SystemRoot")
        .map(PathBuf::from)
        .ok_or("无法定位 Windows 资源管理器")?
        .join("explorer.exe");
    std::process::Command::new(explorer)
        .arg(path)
        .spawn()
        .map_err(message)?;
    Ok(())
}

#[derive(Default)]
struct Enrichment {
    active: Mutex<Option<Job>>,
}

#[tauri::command]
async fn enrich_source(
    app: AppHandle,
    state: State<'_, Enrichment>,
    workspace: PathBuf,
    root: PathBuf,
    slides: Option<bool>,
) -> Result<serde_json::Value, String> {
    let executable = worker(&app)?;
    let (sender, receiver) = oneshot::channel();
    {
        let mut active = state.active.lock().map_err(message)?;
        if active.is_some() {
            return Err("已有主动维护任务。".into());
        }
        *active = Some(Job {
            cancellable: true,
            cancel: Some(sender),
        });
    }
    let result = run_worker(
        &executable,
        vec![if slides.unwrap_or(false) { "__maintain-slides" } else { "__maintain-facts" }.into(), workspace.into(), root.into()],
        None,
        Some(WorkerOptions { manifests: None, progress: None, background: true, parser: false }),
        receiver,
    )
    .await;
    *state.active.lock().map_err(message)? = None;
    result
}

#[tauri::command]
fn cancel_enrichment(state: State<'_, Enrichment>) -> Result<(), String> {
    if let Some(sender) = state
        .active
        .lock()
        .map_err(message)?
        .as_mut()
        .and_then(|job| job.cancel.take())
    {
        let _ = sender.send(());
    }
    Ok(())
}

#[tauri::command]
async fn pair_workspace(
    app: AppHandle,
    url: String,
    host_id: String,
    code: String,
) -> Result<String, String> {
    let data = app_data(&app)?.join("devices");
    std::fs::create_dir_all(&data).map_err(message)?;
    let credential = (0..1024)
        .map(|index| data.join(format!("device-{index}.credential")))
        .find(|path| !path.exists())
        .ok_or("本机设备档案过多。")?;
    let (_guard, receiver) = oneshot::channel();
    run_worker(
        &worker(&app)?,
        vec![
            "remote".into(),
            "pair".into(),
            "--url".into(),
            url.into(),
            "--host-id".into(),
            host_id.into(),
            "--credential".into(),
            credential.clone().into(),
        ],
        Some(code),
        None,
        receiver,
    )
    .await?;
    Ok(credential.to_string_lossy().into_owned())
}

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "snake_case")]
enum Request {
    Insights {workspace:PathBuf,table:String,dimension:String,period:String,metric:String,label:String},
    Sql {
        sql: String,
        #[serde(default)]
        params: Vec<serde_json::Value>,
        workspace: PathBuf,
        fraud: Option<PathBuf>,
        plan: bool,
        timeout: u64,
    },
    Catalog {
        workspace: PathBuf,
        fraud: Option<PathBuf>,
    },
    Dossier {
        workspace: PathBuf,
        sources: Vec<String>,
        query: String,
        repo: Option<PathBuf>,
        revision: Option<String>,
    },
    Methods {
        workspace: PathBuf,
        sources: Vec<String>,
        withdraw: Option<String>,
        revision: Option<i64>,
    },
    GroundedAnswer {
        question: String,
        workspace: PathBuf,
        sources: Vec<String>,
        learn: bool,
        use_procedures: bool,
        #[serde(default)]
        hits: Vec<(String, i64)>,
    },
    Ask {
        question: String,
        workspace: PathBuf,
        fraud: Option<PathBuf>,
    },
    LlmConfig {
        mode: ConfigMode,
        protocol: Option<String>,
        api_url: Option<String>,
        model: Option<String>,
        api_key: Option<String>,
        key_file: Option<PathBuf>,
    },
    AgentContext {
        workspace: PathBuf,
        text: Option<String>,
    },
    Market {
        operation: MarketOperation,
    },
    Remote {
        credential: PathBuf,
        tool: Option<RemoteTool>,
        arguments: Option<serde_json::Value>,
    },
    RemotePush {
        credential: PathBuf,
        source_id: String,
        root: PathBuf,
        manifest_file: PathBuf,
        expected_revision: u64,
        key: String,
    },
    Search {
        query: String,
        workspace: PathBuf,
        top_k: usize,
        hops: usize,
        source_id: Option<String>,
        retrieval_mode: Option<String>,
        focus_object: Option<String>,
    },
    Related {
        query: String,
        workspace: PathBuf,
        threshold: f64,
        top_k: u64,
        page_size: u64,
        retrieval_mode: String,
        cursor: Option<String>,
    },
    Proactive {
        workspace: PathBuf,
        query: String,
        graph: bool,
        limit: u64,
    },
    ModelPrepare {
        workspace: Option<PathBuf>,
        model: Option<PathBuf>,
        for_index: bool,
    },
    Preview {
        root: PathBuf,
        extensions: Option<String>,
    },
    ImPreview {
        file: PathBuf,
    },
    Sources {
        workspace: PathBuf,
    },
    LargeSources {
        workspace: PathBuf,
    },
    LargeRegister {
        workspace: PathBuf,
        root: PathBuf,
        extensions: Option<String>,
        model: Option<PathBuf>,
        test_model: bool,
    },
    WorkspaceCopy {
        workspace: PathBuf,
        backup_dir: PathBuf,
        restore: bool,
    },
    WorkspaceMigrate {
        workspace: PathBuf,
        destination: PathBuf,
    },
    WorkspaceSize {
        workspace: PathBuf,
    },
    SourceSet {
        workspace: PathBuf,
        source_id: String,
        enabled: bool,
    },
    SourceRemove {
        workspace: PathBuf,
        source_id: String,
    },
    Evidence {
        #[serde(default)]
        pictures: bool,
        workspace: PathBuf,
        object_id: String,
        file_version: i64,
    },
    VisualEvidence {
        workspace: PathBuf,
        object_id: String,
        file_version: i64,
        question: Option<String>,
    },
    AudioEvidence {
        workspace: PathBuf,
        object_id: String,
        file_version: i64,
    },
    SpeechPrepare,
    Vision {
        workspace: PathBuf,
        query: Option<String>,
        source_id: Option<String>,
    },
    MultimodalSearch {
        workspace: PathBuf,
        query: String,
        source_id: Option<String>,
        graph: String,
        llm: String,
    },
    VisualAsk {
        workspace: PathBuf,
        question: String,
        references: Vec<(String, i64)>,
    },
    Ingest {
        workspace: PathBuf,
        root: PathBuf,
        #[serde(default)]
        file: bool,
        extensions: Option<String>,
        model: Option<PathBuf>,
        test_model: bool,
        im_conversations: Option<Vec<String>>,
        expected_source_id: Option<String>,
    },
    IndexAgent {
        role: IndexRole,
        instruction: String,
        plan: bool,
        workspace: PathBuf,
        root: Option<PathBuf>,
        extensions: Option<String>,
        model: Option<PathBuf>,
        test_model: bool,
        share_excerpts: bool,
        expect_action: Option<String>,
    },
    Status {
        workspace: PathBuf,
    },
    Repair {
        workspace: PathBuf,
    },
    Reembed {
        workspace: PathBuf,
        model: PathBuf,
    },
    InitDemo {
        fraud: PathBuf,
    },
    InitKnowledgeExample {
        model: Option<PathBuf>,
    },
}

#[derive(Deserialize, PartialEq)]
#[serde(rename_all = "snake_case")]
enum IndexRole {
    Ingest,
    Build,
    Maintain,
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum RemoteTool {
    SearchKnowledge,
    SearchDerivedKnowledge,
    RecallMemories,
    MemoryHistory,
    GetEvidence,
    ApplyKnowledgeChange,
    GetJob,
}

impl RemoteTool {
    fn name(self) -> &'static str {
        match self {
            Self::SearchKnowledge => "search_knowledge",
            Self::SearchDerivedKnowledge => "search_derived_knowledge",
            Self::RecallMemories => "recall_memories",
            Self::MemoryHistory => "memory_history",
            Self::GetEvidence => "get_evidence",
            Self::ApplyKnowledgeChange => "apply_knowledge_change",
            Self::GetJob => "get_job",
        }
    }
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum ConfigMode {
    Show,
    Save,
    Test,
}

#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
enum MarketOperation {
    Search {
        catalog: String,
        query: String,
    },
    List,
    InstallLocal { path: PathBuf },
    Uninstall { id: String },
    Install {
        catalog: String,
        id: String,
        version: String,
        digest: String,
    },
    Authorize {
        id: String,
        workspace: PathBuf,
        trusted: bool,
    },
    Revoke {
        id: String,
        workspace: PathBuf,
    },
    Rollback {
        id: String,
    },
}

fn market_args(app: &AppHandle, operation: MarketOperation) -> Result<Vec<OsString>, String> {
    let home = app_data(app)?.join("plugins");
    let args = match operation {
        MarketOperation::Search { catalog, query } => {
            vec!["search".into(), catalog.into(), query.into()]
        }
        MarketOperation::InstallLocal { path } => vec!["install-local".into(), home.into(), path.into()],
        MarketOperation::Uninstall { id } => vec!["uninstall".into(), home.into(), id.into()],
        MarketOperation::List => vec!["list".into(), home.into()],
        MarketOperation::Install {
            catalog,
            id,
            version,
            digest,
        } => {
            vec![
                "install".into(),
                home.into(),
                catalog.into(),
                id.into(),
                version.into(),
                digest.into(),
            ]
        }
        MarketOperation::Authorize {
            id,
            workspace,
            trusted: true,
        } => {
            vec![
                "authorize".into(),
                home.into(),
                id.into(),
                workspace.into(),
                "--trust-current-user".into(),
            ]
        }
        MarketOperation::Authorize { .. } => {
            return Err("需明确授权插件以当前用户权限运行。".into());
        }
        MarketOperation::Revoke { id, workspace } => {
            vec!["revoke".into(), home.into(), id.into(), workspace.into()]
        }
        MarketOperation::Rollback { id } => vec!["rollback".into(), home.into(), id.into()],
    };
    Ok(std::iter::once("plugin".into()).chain(args).collect())
}

impl ConfigMode {
    fn arg(&self) -> &'static str {
        match self {
            Self::Show => "show",
            Self::Save => "save",
            Self::Test => "test",
        }
    }
}

impl Request {
    fn args(self) -> Result<(Vec<OsString>, bool), String> {
        let args = match self {
            Self::Sql {
                sql,
                params,
                workspace,
                fraud,
                plan,
                timeout,
            } => {
                let mut args = vec![
                    "sql".into(),
                    "--query".into(),
                    sql.into(),
                    "--data-dir".into(),
                    workspace.into(),
                    "--timeout-ms".into(),
                    timeout.to_string().into(),
                    "--mode".into(),
                    if plan { "plan" } else { "analyzed" }.into(),
                ];
                if !params.is_empty() {
                    args.extend([
                        "--params".into(),
                        serde_json::to_string(&params).map_err(message)?.into(),
                    ]);
                }
                if let Some(dir) = fraud {
                    args.extend(["--fraud-dir".into(), dir.into()]);
                }
                return Ok((args, true));
            }
            Self::Insights{workspace,table,dimension,period,metric,label}=>{
                return Ok((vec!["insights".into(),"--managed".into(),"yes".into(),"--data-dir".into(),workspace.into(),
                    "--table".into(),table.into(),"--dimension".into(),dimension.into(),"--period".into(),period.into(),
                    "--metric".into(),metric.into(),"--label".into(),label.into()],true));
            }
            Self::Catalog { workspace, fraud } => {
                let mut args = vec!["catalog".into(), "--data-dir".into(), workspace.into()];
                if let Some(dir) = fraud {
                    args.extend(["--fraud-dir".into(), dir.into()]);
                }
                return Ok((args, true));
            }
            Self::Dossier { workspace, sources, query, repo, revision } => {
                let mut args: Vec<OsString> = vec![
                    "dossier".into(), "--data-dir".into(), workspace.into(),
                    "--query".into(), query.into(),
                ];
                for id in sources {
                    args.extend(["--source".into(), id.into()]);
                }
                if let Some(root) = repo {
                    args.extend(["--git".into(), root.into()]);
                    if let Some(name) = revision {
                        args.extend(["--ref".into(), name.into()]);
                    }
                }
                return Ok((args, true));
            }
            Self::Methods { workspace, sources, withdraw, revision } => {
                let mut args: Vec<OsString> = vec!["methods".into(), "--data-dir".into(), workspace.into()];
                for source in sources {
                    args.extend(["--source".into(), source.into()]);
                }
                if let (Some(id), Some(expected)) = (withdraw, revision) {
                    args.extend(["--withdraw".into(), id.into(), "--revision".into(), expected.to_string().into()]);
                }
                return Ok((args, true));
            }
            Self::GroundedAnswer {question,workspace,sources,learn,use_procedures,hits} => {
                let mut args: Vec<OsString> = vec!["answer".into(),"--question".into(),question.into(),"--data-dir".into(),workspace.into()];
                for source in sources { args.extend(["--source".into(),source.into()]); }
                if !hits.is_empty() {
                    if hits.len()>24 {return Err("Too many answer references".into());}
                    args.extend(["--hits".into(),serde_json::to_string(&hits).map_err(message)?.into()]);
                }
                if learn { args.push("--learn".into()); }
                if !use_procedures { args.push("--no-procedures".into()); }
                return Ok((args,true));
            }
            Self::Ask {
                question,
                workspace,
                fraud,
            } => {
                let mut args = vec![
                    "ask".into(),
                    "--question".into(),
                    question.into(),
                    "--data-dir".into(),
                    workspace.into(),
                ];
                if let Some(dir) = fraud {
                    args.extend(["--fraud-dir".into(), dir.into()]);
                }
                return Ok((args, true));
            }
            Self::Search {
                query,
                workspace,
                top_k,
                hops,
                source_id,
                retrieval_mode,
                focus_object,
            } => {
                let mut args = vec![
                    "search".into(),
                    query.into(),
                    "--data-dir".into(),
                    workspace.into(),
                    "--top-k".into(),
                    top_k.to_string().into(),
                    "--hops".into(),
                    hops.to_string().into(),
                ];
                if let Some(source_id) = source_id {
                    args.extend(["--source-id".into(), source_id.into()]);
                }
                if let Some(mode) = retrieval_mode {
                    args.extend(["--retrieval-mode".into(), mode.into()]);
                }
                if let Some(id) = focus_object {
                    args.extend(["--focus-object".into(), id.into()]);
                }
                return Ok((args, true));
            }
            Self::Related {
                query,
                workspace,
                threshold,
                top_k,
                page_size,
                retrieval_mode,
                cursor,
            } => {
                let mut args = vec![
                    "related".into(),
                    query.into(),
                    "--data-dir".into(),
                    workspace.into(),
                    "--threshold".into(),
                    threshold.to_string().into(),
                    "--top-k".into(),
                    top_k.to_string().into(),
                    "--direct-limit".into(),
                    "8".into(),
                    "--page-size".into(),
                    page_size.to_string().into(),
                    "--retrieval-mode".into(),
                    retrieval_mode.into(),
                ];
                if let Some(token) = cursor {
                    args.extend(["--cursor".into(), token.into()]);
                }
                return Ok((args, true));
            }
            Self::Proactive {
                workspace,
                query,
                graph,
                limit,
            } => {
                return Ok((
                    vec![
                        "proactive".into(),
                        query.into(),
                        "--data-dir".into(),
                        workspace.into(),
                        "--graph".into(),
                        if graph { "on" } else { "off" }.into(),
                        "--limit".into(),
                        limit.to_string().into(),
                    ],
                    true,
                ));
            }
            Self::Preview { root, extensions } => {
                let mut args = vec!["preview".into(), "--root".into(), root.into()];
                if let Some(types) = extensions {
                    args.extend(["--extensions".into(), types.into()]);
                }
                args
            }
            Self::ModelPrepare {
                workspace,
                model,
                for_index,
            } => {
                let mut args = vec!["model-prepare".into()];
                if let Some(workspace) = workspace {
                    args.extend(["--data-dir".into(), workspace.into()]);
                }
                if let Some(model) = model {
                    args.extend(["--model-dir".into(), model.into()]);
                }
                if for_index {
                    args.push("--for-index".into());
                }
                args
            }
            Self::ImPreview { file } => vec!["im-preview".into(), "--file".into(), file.into()],
            Self::Sources { workspace } => {
                vec!["sources".into(), "--data-dir".into(), workspace.into()]
            }
            Self::LargeSources { workspace } => {
                vec!["large-source".into(), "list".into(), workspace.into()]
            }
            Self::LargeRegister {
                workspace,
                root,
                extensions,
                model,
                test_model,
            } => vec![
                "large-source".into(),
                "register".into(),
                workspace.into(),
                root.into(),
                extensions.unwrap_or_else(|| "all".into()).into(),
                if test_model {
                    "test".into()
                } else {
                    model
                        .map(|p| p.into_os_string())
                        .unwrap_or_else(|| "auto".into())
                },
            ],
            Self::WorkspaceCopy {
                workspace,
                backup_dir,
                restore,
            } => vec![
                if restore { "restore" } else { "backup" }.into(),
                "--data-dir".into(),
                workspace.into(),
                "--backup-dir".into(),
                backup_dir.into(),
            ],
            Self::WorkspaceMigrate {
                workspace,
                destination,
            } => vec![
                "workspace-migrate".into(),
                "--data-dir".into(),
                workspace.into(),
                "--destination".into(),
                destination.into(),
            ],
            Self::WorkspaceSize { workspace } => vec![
                "workspace-size".into(),
                "--data-dir".into(),
                workspace.into(),
            ],
            Self::RemotePush {
                credential,
                source_id,
                root,
                manifest_file,
                expected_revision,
                key,
            } => vec![
                "remote".into(),
                "push".into(),
                "--credential".into(),
                credential.into(),
                "--source-id".into(),
                source_id.into(),
                "--root".into(),
                root.into(),
                "--manifest".into(),
                manifest_file.into(),
                "--expected-revision".into(),
                expected_revision.to_string().into(),
                "--key".into(),
                key.into(),
            ],
            Self::SourceSet {
                workspace,
                source_id,
                enabled,
            } => vec![
                "source-set".into(),
                "--data-dir".into(),
                workspace.into(),
                "--source-id".into(),
                source_id.into(),
                "--enabled".into(),
                if enabled { "yes" } else { "no" }.into(),
            ],
            Self::SourceRemove {
                workspace,
                source_id,
            } => vec![
                "source-remove".into(),
                "--data-dir".into(),
                workspace.into(),
                "--source-id".into(),
                source_id.into(),
            ],
            Self::Evidence {
                pictures,
                workspace,
                object_id,
                file_version,
            } => vec![
                "evidence".into(),
                "--slide-images".into(), (if pictures {"yes"} else {"no"}).into(),
                "--data-dir".into(),
                workspace.into(),
                "--object-id".into(),
                object_id.into(),
                "--file-version".into(),
                file_version.to_string().into(),
            ],
            Self::VisualEvidence { workspace, object_id, file_version, question } => {
                let mut args = vec![
                    if question.is_some() { "visual-answer" } else { "visual-evidence" }.into(),
                    "--data-dir".into(), workspace.into(), "--object-id".into(), object_id.into(),
                    "--file-version".into(), file_version.to_string().into(),
                ];
                if let Some(question) = question {
                    args.extend(["--question".into(), question.into(), "--share-visual".into(), "yes".into()]);
                }
                return Ok((args, true));
            }
            Self::AudioEvidence {workspace,object_id,file_version} => {
                return Ok((vec!["audio-evidence".into(),"--data-dir".into(),workspace.into(),
                    "--object-id".into(),object_id.into(),"--file-version".into(),file_version.to_string().into()],true));
            }
            Self::SpeechPrepare => return Ok((vec!["speech-prepare".into()],true)),
            Self::Vision {workspace,query,source_id} => {
                let mut args=vec![if query.is_some() {"vision-search"} else {"vision-index"}.into(),
                    "--data-dir".into(),workspace.into()];
                if let Some(query)=query { args.extend(["--query".into(),query.into()]); }
                if let Some(source)=source_id { args.extend(["--source-id".into(),source.into()]); }
                return Ok((args,true));
            }
            Self::MultimodalSearch { workspace, query, source_id, graph, llm } => {
                let mut args = vec!["multimodal-search".into(), "--data-dir".into(), workspace.into(),
                    "--query".into(), query.into(), "--graph".into(), graph.into(), "--llm".into(), llm.into()];
                if let Some(source) = source_id { args.extend(["--source-id".into(), source.into()]); }
                return Ok((args, true));
            }
            Self::VisualAsk {workspace,question,references} => {
                return Ok((vec!["visual-answer".into(),"--data-dir".into(),workspace.into(),
                    "--question".into(),question.into(),"--share-visual".into(),"yes".into(),
                    "--references".into(),serde_json::to_string(&references).map_err(message)?.into()],true));
            }
            Self::Ingest {
                workspace,
                root,
                file,
                extensions,
                model,
                test_model,
                im_conversations,
                expected_source_id,
            } => {
                if file && !root.is_file() {
                    return Err("请选择可读取的聊天记录文件。".into());
                }
                if !file && !root.is_dir() {
                    return Err("请选择可读取的目录。".into());
                }
                let mut args = vec![
                    "ingest".into(),
                    "--data-dir".into(),
                    workspace.into(),
                    "--root".into(),
                    root.into(),
                ];
                if let Some(types) = extensions {
                    args.extend(["--extensions".into(), types.into()]);
                }
                if let Some(id) = expected_source_id {
                    args.extend(["--expected-source-id".into(), id.into()]);
                }
                if let Some(ids) = im_conversations {
                    if ids.is_empty() {
                        return Err("请至少选择一个要导入的会话。".into());
                    }
                    args.extend(["--im-conversations".into(), ids.join(",").into()]);
                }
                if let Some(model) = model {
                    args.extend(["--model-dir".into(), model.into()]);
                } else if test_model {
                    args.extend(["--embedding".into(), "test".into()]);
                }
                args
            }
            Self::Status { workspace } => {
                vec!["status".into(), "--data-dir".into(), workspace.into()]
            }
            Self::IndexAgent {
                role,
                instruction,
                plan,
                workspace,
                root,
                extensions,
                model,
                test_model,
                share_excerpts,
                expect_action,
            } => {
                let role_name = match role {
                    IndexRole::Ingest => "ingest",
                    IndexRole::Build => "build",
                    IndexRole::Maintain => "maintain",
                };
                if share_excerpts && (plan || role != IndexRole::Build) {
                    return Err("仅构建 Agent 执行提取时可发送文档节选。".into());
                }
                let mut args = vec![
                    "index-agent".into(),
                    "--role".into(),
                    role_name.into(),
                    "--instruction".into(),
                    instruction.into(),
                    "--data-dir".into(),
                    workspace.into(),
                    "--mode".into(),
                    if plan { "plan" } else { "run" }.into(),
                ];
                if let Some(root) = root {
                    args.extend(["--root".into(), root.into()]);
                }
                if let Some(types) = extensions {
                    args.extend(["--extensions".into(), types.into()]);
                }
                if let Some(model) = model {
                    args.extend(["--model-dir".into(), model.into()]);
                } else if test_model && role != IndexRole::Build {
                    args.extend(["--embedding".into(), "test".into()]);
                }
                if share_excerpts {
                    args.extend(["--share-excerpts".into(), "yes".into()]);
                }
                if let Some(action) = expect_action {
                    args.extend(["--expect-action".into(), action.into()]);
                }
                args
            }
            Self::Repair { workspace } => {
                vec!["repair".into(), "--data-dir".into(), workspace.into()]
            }
            Self::Reembed { workspace, model } => vec![
                "reembed".into(),
                "--data-dir".into(),
                workspace.into(),
                "--model-dir".into(),
                model.into(),
            ],
            Self::InitDemo { fraud } => vec![
                "fraud-init".into(),
                "--fraud-dir".into(),
                fraud.into(),
                "--users".into(),
                "8192".into(),
            ],
            Self::InitKnowledgeExample { .. }
            | Self::LlmConfig { .. }
            | Self::Remote { .. }
            | Self::AgentContext { .. }
            | Self::Market { .. } => {
                unreachable!("request has its own dispatcher")
            }
        };
        Ok((args, false))
    }
}

#[derive(Default)]
struct Running(Mutex<Option<Job>>, Mutex<Option<Job>>, Mutex<Option<Job>>);
struct Job {
    cancellable: bool,
    cancel: Option<oneshot::Sender<()>>,
}

fn message(error: impl std::fmt::Display) -> String {
    error.to_string()
}

fn worker(app: &AppHandle) -> Result<PathBuf, String> {
    let directory = if let Some(path) = std::env::var_os("KB_DESKTOP_RUNTIME") {
        PathBuf::from(path)
    } else {
        app.path().resource_dir().map_err(message)?.join("runtime")
    };
    let path = directory.join("kb.exe");
    if !path.is_file() {
        return Err(format!("找不到本地查询组件：{}", path.display()));
    }
    Ok(path)
}

#[tauri::command]
async fn perform(
    app: AppHandle,
    state: State<'_, Running>,
    request: Request,
    manifests: Option<Vec<PathBuf>>,
    scan_progress: Option<bool>,
    desktop_projects: Option<Vec<cloud::Project>>,
    scan_exclude: Option<String>,
) -> Result<serde_json::Value, String> {
    if scan_exclude.as_ref().is_some_and(|pattern| pattern.len() > 8192 || pattern.contains('\0')) {
        return Err("排除规则过长或含空字符".into());
    }
    let backup = match &request {
        Request::WorkspaceCopy { backup_dir, restore: false, .. } => Some(backup_dir.clone()),
        _ => None,
    };
    let restored = match &request {
        Request::WorkspaceCopy { backup_dir, restore: true, .. } => Some(cloud::read_projects(backup_dir)?),
        _ => None,
    };
    if let Request::InitDemo { fraud } = &request
        && fraud.join(".fraud-fixture").is_file()
    {
        return Ok(serde_json::json!({"ready":true}));
    }
    let executable = worker(&app)?;
    let manifests = manifests
        .map(|paths| {
            if paths.len() > 32 {
                return Err("最多可启用 32 份数据库清单。");
            }
            paths
                .into_iter()
                .map(|path| {
                    let path = path
                        .canonicalize()
                        .map_err(|_| "找不到外部引擎清单文件。")?;
                    if !path.is_file() {
                        return Err("请选择外部引擎清单文件。");
                    }
                    Ok(path)
                })
                .collect::<Result<Vec<_>, _>>()
        })
        .transpose()?;
    let filterable=matches!(&request,Request::Ingest{..}|Request::Preview{..}|Request::LargeRegister{..});
    let query = matches!(&request, Request::Search { .. } | Request::Related { .. });
    // The webview supplies references only. Resolve the link catalog relative
    // to the application, never from a path supplied with a search hit.
    let link_home = match &request {
        Request::GroundedAnswer { hits, .. } if hits.iter().any(|(id, _)| id.starts_with("linked:")) => {
            Some(app_data(&app)?)
        }
        _ => None,
    };
    let maintenance = matches!(
        &request,
        Request::Ingest { .. } | Request::Insights { .. }
            | Request::Preview { .. }
            | Request::SpeechPrepare
            | Request::ImPreview { .. }
            | Request::Vision { query: None, .. }
            | Request::IndexAgent { .. }
            | Request::ModelPrepare { for_index: true, .. }
            | Request::LargeRegister { .. }
            | Request::Repair { .. }
            | Request::Reembed { .. }
            | Request::Status { .. }
            | Request::Sources { .. }
            | Request::LargeSources { .. }
    );
    // Vision writes a separate, versioned side index under reader leases.
    // Its download/inference must not reserve the folder maintenance slot.
    let slot = if matches!(&request, Request::Vision { query: None, .. }) {
        &state.2
    } else if maintenance {
        &state.1
    } else {
        &state.0
    };
    let cancellable = matches!(
        &request,
        Request::Sql { .. }
            | Request::Search { .. }
            | Request::MultimodalSearch { .. }
            | Request::Related { .. }
            | Request::Proactive { .. }
            | Request::Dossier { .. }
            | Request::GroundedAnswer { .. }
            | Request::Ask { .. }
            | Request::IndexAgent { .. }
            | Request::ModelPrepare { .. }
    );
    let (sender, receiver) = oneshot::channel();
    {
        let mut active = slot.lock().map_err(message)?;
        if active.is_some() {
            return Err("本地任务正在运行，请稍后重试。".into());
        }
        *active = Some(Job {
            cancellable,
            cancel: Some(sender),
        });
    }
    let result = match request {
        Request::Remote {
            credential,
            tool,
            arguments,
        } => {
            let mut args = vec![
                "remote".into(),
                if tool.is_some() { "call" } else { "info" }.into(),
                "--credential".into(),
                credential.into(),
            ];
            if let Some(tool) = tool {
                args.extend(["--tool".into(), tool.name().into()]);
            }
            run_worker(
                &executable,
                args,
                arguments.map(|args| args.to_string()),
                None,
                receiver,
            )
            .await
        }
        Request::InitKnowledgeExample { model } => {
            prepare_knowledge_example(&app, &executable, model, receiver).await
        }
        Request::LlmConfig {
            mode,
            protocol,
            api_url,
            model,
            api_key,
            key_file,
        } => {
            let mut args = vec!["llm-config".into(), "--mode".into(), mode.arg().into()];
            for (flag, value) in [
                ("--protocol", protocol),
                ("--api-url", api_url),
                ("--model", model),
            ] {
                if let Some(value) = value {
                    args.extend([flag.into(), value.into()]);
                }
            }
            if let Some(path) = key_file {
                args.extend(["--key-file".into(), path.into()]);
            }
            if api_key.is_some() {
                args.extend(["--key-stdin".into(), "yes".into()]);
            }
            run_worker(&executable, args, api_key, None, receiver).await
        }
        Request::AgentContext { workspace, text } => {
            let mode = if text.is_some() { "save" } else { "show" };
            let args = vec![
                "agent-context".into(),
                "--data-dir".into(),
                workspace.into(),
                "--mode".into(),
                mode.into(),
            ];
            run_worker(&executable, args, text, None, receiver).await
        }
        Request::Market { operation } => {
            match &operation {
                MarketOperation::InstallLocal { .. } => model_provider::stop(None).await,
                MarketOperation::Uninstall {id} | MarketOperation::Revoke {id,..}
                | MarketOperation::Rollback {id} | MarketOperation::Install {id,..} =>
                    model_provider::stop(Some(id)).await,
                _ => {}
            }
            match market_args(&app, operation) {
                Ok(args) => run_worker(&executable, args, None, None, receiver).await,
                Err(error) => Err(error),
            }
        },
        other => match other.args() {
            Ok((args, _)) if query => resident::search(&executable, args, receiver).await,
            Ok((mut args, _)) => {
                if let Some(home) = link_home {
                    args.extend(["--links-home".into(), home.into()]);
                }
                if filterable && let Some(pattern)=scan_exclude.filter(|s|!s.trim().is_empty()) {
                    args.extend(["--exclude".into(),pattern.into()]);
                }
                let opts = WorkerOptions {
                    manifests: manifests.as_deref(),
                    progress: (scan_progress.unwrap_or(false) || matches!(args.first().and_then(|v|v.to_str()),Some("model-prepare"|"ingest"|"vision-index"))).then_some(&app),
                    background: maintenance,
                    parser: false,
                };
                run_worker(&executable, args, None, Some(opts), receiver).await
            }
            Err(error) => Err(error),
        },
    };
    *slot.lock().map_err(message)? = None;
    let mut value = result?;
    if let (Some(path),Some(projects))=(backup,desktop_projects) {
        cloud::save_projects(&path,&projects)?;
    }
    if let Some(projects)=restored {
        value["desktop_projects"]=serde_json::json!(projects);
    }
    Ok(value)
}

async fn prepare_knowledge_example(
    app: &AppHandle,
    executable: &Path,
    model: Option<PathBuf>,
    receiver: oneshot::Receiver<()>,
) -> Result<serde_json::Value, String> {
    const DOCUMENTS: &[(&str, &str)] = &[
        (
            "case-121.txt",
            include_str!("../../../fixtures/fraud/support-cases/case-121.txt"),
        ),
        (
            "case-1281.txt",
            include_str!("../../../fixtures/fraud/support-cases/case-1281.txt"),
        ),
        (
            "case-1284.txt",
            include_str!("../../../fixtures/fraud/support-cases/case-1284.txt"),
        ),
        (
            "case-1287.txt",
            include_str!("../../../fixtures/fraud/support-cases/case-1287.txt"),
        ),
        (
            "case-77.txt",
            include_str!("../../../fixtures/fraud/support-cases/case-77.txt"),
        ),
        (
            "case-91.txt",
            include_str!("../../../fixtures/fraud/support-cases/case-91.txt"),
        ),
        (
            "case-94.txt",
            include_str!("../../../fixtures/fraud/support-cases/case-94.txt"),
        ),
        (
            "sql-server.md",
            include_str!("../../../fixtures/desktop-example/sql-server.md"),
        ),
        (
            "optimizer.rs",
            include_str!("../../../fixtures/desktop-example/optimizer.rs"),
        ),
    ];
    let root = example_directory(app)?;
    let workspace = root.join("knowledge-v1");
    if workspace.join(".knowledge-workspace").is_file() {
        let (_sender, status_receiver) = oneshot::channel();
        let (args, _) = Request::Status {
            workspace: workspace.clone(),
        }
        .args()?;
        let status = run_worker(executable, args, None, None, status_receiver).await?;
        if status["active_generation"].is_number() {
            return Ok(status);
        }
    }
    let model = model
        .or(app_defaults(app)?.model)
        .ok_or("示例需要本地 E5 模型。请在「索引管理」里选择 E5 模型目录。")?;
    let source = root.join("documents-v1");
    fs::create_dir_all(&source).map_err(message)?;
    for &(name, content) in DOCUMENTS {
        let path = source.join(name);
        match fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&path)
        {
            Ok(mut file) => file.write_all(content.as_bytes()).map_err(message)?,
            Err(error) if error.kind() == ErrorKind::AlreadyExists => {
                if fs::read(&path).map_err(message)? != content.as_bytes() {
                    return Err(format!("示例文件有本地改动：{}", path.display()));
                }
            }
            Err(error) => return Err(message(error)),
        }
    }
    let (args, _) = Request::Ingest {
        workspace,
        root: source,
        file: false,
        extensions: Some("md,rs,txt".into()),
        model: Some(model),
        test_model: false,
        im_conversations: None,
        expected_source_id: None,
    }
    .args()?;
    run_worker(executable, args, None, None, receiver).await?;
    Ok(serde_json::json!({"ready":true}))
}

#[tauri::command]
fn cancel_query(state: State<'_, Running>) -> Result<bool, String> {
    let mut active = state.0.lock().map_err(message)?;
    if active.is_none() {
        active = state.1.lock().map_err(message)?;
    }
    Ok(active
        .as_mut()
        .filter(|job| job.cancellable)
        .and_then(|job| job.cancel.take())
        .is_some_and(|sender| sender.send(()).is_ok()))
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .manage(Running::default())
        .manage(cloud::Cloud::default())
        .manage(Enrichment::default())
        .manage(mcp_server::McpServer::default())
        .manage(links::Links::default())
        .manage(source_watch::SourceWatches::default())
        .manage(background_scan::BackgroundScan::default())
        .manage(connectors::Connectors::default())
        .invoke_handler(tauri::generate_handler![
            tray::minimize_to_tray,
            connectors::connector,
            defaults,
            model_provider::model_provider,
            local_models::prepare_local_model,
            local_models::set_local_model_enabled,
            updates::software_update,
            scheduler::resource_policy,
            compute::compute_device,
            library_ui::activity_options,
            library_ui::library_action,
            library_ui::open_original,
            library_ui::explorer_menu,
            library_ui::explorer_target,
            resident::release_reader,
            cloud::object_storage,
            choose_folder,
            choose_file,
            locate_file,
            open_workspace_folder,
            enrich_source,
            cancel_enrichment,
            pair_workspace,
            agent_setup::agent_connection,
            agent_setup::project_memory,
            mcp_server::mcp_server,
            links::knowledge_links,
            source_watch::observe_sources,
            background_scan::scan_large_source,
            background_scan::cancel_large_scan,
            perform,
            cancel_query
        ])
        .run(tauri::generate_context!())
        .expect("start Hetero KB desktop");
}
