use anyhow::{Context, Result, ensure};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{ffi::OsString, io::Read, path::Path};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Query {
    sql: String,
    params: Vec<Value>,
    plan: bool,
    #[serde(default)]
    remote: bool,
    #[serde(default)]
    local_feedback: bool,
    memories: Option<Vec<Value>>,
}

/// Dedicated worker accepts SQL via stdin and uses the Agent's restricted
/// planner. The bridge can stop a blocked native worker by dropping the child.
pub(crate) async fn run(args: &[OsString], ask: bool) -> Result<()> {
    ensure!(args.len() == 1, "expected workspace path");
    let mut bytes = Vec::new();
    std::io::stdin()
        .lock()
        .take(4_194_305)
        .read_to_end(&mut bytes)?;
    ensure!(bytes.len() <= 4_194_304, "query input too large");
    if ask {
        #[derive(Deserialize)]
        #[serde(deny_unknown_fields)]
        struct Question {
            question: String,
        }
        let query: Question = serde_json::from_slice(&bytes)?;
        let client = crate::llm::Client::new(Default::default(), 25_000)?;
        let answer = crate::agent::ask_scoped(
            &client,
            Path::new(&args[0]),
            None,
            &query.question,
            false,
            true,
        )
        .await?;
        println!("{}", serde_json::to_string(&answer)?);
        return Ok(());
    }
    let request: Query = serde_json::from_slice(&bytes).context("invalid query request")?;
    let prepared = if let Some(memories) = &request.memories {
        ensure!(memories.len() <= 100, "too many memory rows");
        kb_core::unified::prepare_agent_memory_view(
            Path::new(&args[0]),
            &request.sql,
            25_000,
            &request.params,
            memories,
        )
        .await?
    } else if request.remote {
        kb_core::unified::prepare_agent_remote(
            Path::new(&args[0]),
            &request.sql,
            25_000,
            &request.params,
        )
        .await?
    } else if request.local_feedback {
        // Only a local whole-workspace write grant may update cost history.
        kb_core::unified::prepare_costed_agent(
            Path::new(&args[0]),
            None,
            &request.sql,
            25_000,
            &request.params,
        )
        .await?
        .0
    } else {
        kb_core::unified::prepare_agent(
            Path::new(&args[0]),
            None,
            &request.sql,
            25_000,
            &request.params,
        )
        .await?
    };
    let report = if request.plan {
        json!({"plan": prepared.plan()})
    } else {
        let result = prepared.execute(100).await?;
        json!({"columns":result.columns,"rows":result.rows})
    };
    println!("{}", serde_json::to_string(&report)?);
    Ok(())
}

pub(crate) async fn view(args: &[OsString]) -> Result<()> {
    ensure!(
        args.len() == 2 || (args.len() == 3 && args[2] == "--proactive"),
        "expected parent workspace and private destination"
    );
    let mut bytes = Vec::new();
    std::io::stdin()
        .lock()
        .take(65_537)
        .read_to_end(&mut bytes)?;
    ensure!(bytes.len() <= 65_536, "grant input too large");
    let grants: Vec<kb_core::scoped::NativeReadGrant> = serde_json::from_slice(&bytes)?;
    let generation = kb_core::scoped::create_read_view_with_claims(
        Path::new(&args[0]),
        Path::new(&args[1]),
        &grants,
        args.len() == 3,
    )
    .await?;
    println!("{}", json!({"generation":generation}));
    Ok(())
}

pub(crate) fn host_facts(args: &[OsString]) -> Result<()> {
    use kb_core::facts::{self, ObjectDraft};
    use std::collections::BTreeMap;
    ensure!(args.len() == 1, "expected workspace path");
    let mut bytes = Vec::new();
    std::io::stdin()
        .lock()
        .take(65_537)
        .read_to_end(&mut bytes)?;
    ensure!(bytes.len() <= 65_536, "host analysis exceeds input budget");
    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Publication {
        refs: BTreeMap<String, i64>,
        drafts: Vec<ObjectDraft>,
    }
    let request: Publication = serde_json::from_slice(&bytes)?;
    let data = Path::new(&args[0]);
    let batch = facts::prepare_selected(data, &request.refs)?;
    let report = facts::publish(data, &batch, "host-model", &request.drafts)?;
    if report.claims > 0 {
        kb_core::proactive::refresh(data)?;
    }
    println!("{}", serde_json::to_string(&report)?);
    Ok(())
}

pub(crate) async fn memory_score(args: &[OsString]) -> Result<()> {
    ensure!(args.len() == 1, "expected workspace path");
    let mut bytes = Vec::new();
    std::io::stdin()
        .lock()
        .take(4_194_305)
        .read_to_end(&mut bytes)?;
    ensure!(
        bytes.len() <= 4_194_304,
        "memory score input exceeds budget"
    );
    #[derive(Deserialize)]
    struct Input {
        query: String,
        texts: Vec<String>,
        #[serde(default)]
        cached: Vec<Option<kb_core::MemoryVector>>,
    }
    let mut input: Input = serde_json::from_slice(&bytes)?;
    ensure!(
        input.texts.len() <= 100 && input.query.len() <= 4096,
        "memory score input exceeds budget"
    );
    if input.cached.is_empty() {
        input.cached.resize_with(input.texts.len(), || None);
    }
    let scores =
        kb_core::score_memory_texts(Path::new(&args[0]), input.query, input.texts, input.cached)
            .await?;
    println!("{}", serde_json::to_string(&scores)?);
    Ok(())
}
