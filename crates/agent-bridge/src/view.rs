use crate::{Fault, Profile, backend::worker, is_id};
use anyhow::{Result, ensure};
use rusqlite::{Connection, OpenFlags};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{collections::HashSet, path::Path};

#[derive(Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub(super) struct NativeGrant {
    pub(super) source_id: String,
    conversation_ids: Option<Vec<String>>,
    #[serde(default, skip_serializing)]
    pub(super) whole_source: bool,
}

pub(super) fn validate(p: &Profile) -> Result<()> {
    ensure!(
        p.native_grants.len() <= 32 && (!p.whole_workspace || p.native_grants.is_empty()),
        "choose one native read scope"
    );
    let mut seen = HashSet::new();
    for grant in &p.native_grants {
        ensure!(
            is_id(&grant.source_id) && seen.insert(&grant.source_id),
            "invalid or duplicate native source"
        );
        ensure!(
            grant.whole_source != grant.conversation_ids.is_some(),
            "provide conversation_ids or explicitly set whole_source=true"
        );
        if let Some(convs) = &grant.conversation_ids {
            ensure!(
                !convs.is_empty()
                    && convs.len() <= 128
                    && convs
                        .iter()
                        .all(|s| s.starts_with("im-conversation-") && is_id(s)),
                "expected namespaced IM selection IDs"
            );
        }
    }
    Ok(())
}

pub(super) struct ReadView {
    temp: Option<tempfile::TempDir>,
    pub generation: Option<i64>,
}

impl ReadView {
    pub async fn open(p: &Profile, kb: Option<&Path>, tool: &str, args: &Value) -> Result<Self> {
        let native_ref = |id: &str| !id.contains(':');
        let native = match tool {
            "query_sql" => args["mode"] != "plan",
            "query_knowledge"
            | "search_knowledge"
            | "analyze_change"
            | "resume_task" | "save_task_step"
            | "report_retrieval_feedback"
            | "search_related"
            | "search_derived_knowledge"
            | "check_claim_citations" => true,
            "recall_memories" => true,
            "get_evidence" => args["object_id"]
                .as_str()
                .is_some_and(|id| native_ref(id) || id.starts_with("memory:")),
            "apply_knowledge_change" | "prepare_agent_task" => {
                args["evidence"].as_array().is_some_and(|refs| {
                    refs.iter()
                        .any(|r| r["object_id"].as_str().is_some_and(native_ref))
                })
            }
            _ => false,
        };
        if !native || p.native_grants.is_empty() {
            return Ok(Self {
                temp: None,
                generation: None,
            });
        }
        let mut builder = tempfile::Builder::new();
        builder.prefix("heterokb-read-");
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            builder.permissions(std::fs::Permissions::from_mode(0o700));
        }
        let temp = builder.tempdir()?;
        let path = temp.path().join("view");
        let mut args = vec![
            "__mcp-view".into(),
            p.data_dir.to_string_lossy().into_owned(),
            path.to_string_lossy().into_owned(),
        ];
        if tool == "search_derived_knowledge" {
            args.push("--proactive".into());
        }
        let built = worker(p, kb, args, Some(&json!(&p.native_grants))).await?;
        let generation = built["generation"]
            .as_i64()
            .ok_or(Fault("invalid_engine_result"))?;
        Ok(Self {
            temp: Some(temp),
            generation: Some(generation),
        })
    }
    pub fn directory(&self, p: &Profile) -> String {
        self.temp
            .as_ref()
            .map(|d| d.path().join("view"))
            .unwrap_or_else(|| p.data_dir.clone())
            .to_string_lossy()
            .into_owned()
    }
    pub fn recheck(&self, p: &Profile) -> Result<()> {
        if let Some(expected) = self.generation {
            let db = Connection::open_with_flags(
                p.data_dir.join("catalog.db"),
                OpenFlags::SQLITE_OPEN_READ_ONLY,
            )
            .map_err(|_| Fault("scope_changed"))?;
            let current=db.query_row("SELECT CAST(value AS INTEGER) FROM knowledge_state WHERE key='active_generation'",[],|r|r.get::<_,i64>(0)).map_err(|_|Fault("scope_changed"))?;
            if current != expected {
                return Err(Fault("scope_changed").into());
            }
        }
        Ok(())
    }
}
