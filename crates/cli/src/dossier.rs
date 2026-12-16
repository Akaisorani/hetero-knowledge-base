//! Local, read-only, scoped evidence collection. Adapters annotate evidence,
//! not conclusions: a mention is not a verified test or a supersession.
use anyhow::{Context, Result, bail, ensure};
use kb_core::{RetrievalMode, SearchOptions};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    ffi::OsString,
    path::{Path, PathBuf},
    process::Command,
};

const HELP: &str = "kb dossier --data-dir DIR --source ID [--source ID ...] --query IDENTIFIER [--query TERM ...] [--git ROOT [--ref REF]] [--markdown]";

struct Revision {
    root: PathBuf,
    commit: String,
}
fn git(root: &Path, args: &[&str]) -> Result<String> {
    let mut command = Command::new("git");
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x08000000);
    }
    let out = command
        .arg("-C")
        .arg(root)
        .args([
            "--no-optional-locks",
            "--no-replace-objects",
            "-c",
            "core.fsmonitor=false",
        ])
        .args(args)
        .env("GIT_TERMINAL_PROMPT", "0")
        .env("GIT_NO_LAZY_FETCH", "1")
        .env_remove("GIT_DIR")
        .env_remove("GIT_WORK_TREE")
        .env_remove("GIT_INDEX_FILE")
        .output()
        .context("run local Git")?;
    ensure!(out.status.success(), "local Git lookup failed");
    Ok(String::from_utf8(out.stdout)?.trim().to_string())
}
fn resolve(root: &Path, name: &str) -> Result<Revision> {
    let root = root.canonicalize()?;
    ensure!(
        root.join(".git").exists()
            && !name.starts_with('-')
            && name.len() <= 160
            && name
                .chars()
                .all(|c| c.is_ascii_alphanumeric() || "/._-".contains(c)),
        "pass a repository root and branch/tag or object id"
    );
    let commit = git(
        &root,
        &[
            "rev-parse",
            "--verify",
            "--end-of-options",
            &format!("{name}^{{commit}}"),
        ],
    )?;
    ensure!(
        matches!(commit.len(), 40 | 64) && commit.bytes().all(|c| c.is_ascii_hexdigit()),
        "invalid commit"
    );
    Ok(Revision { root, commit })
}
// Show the current checkout separately from the chosen evidence revision.
fn checkout(root: &Path) -> Result<Value> {
    let head = resolve(root, "HEAD")?.commit;
    let branch = git(root, &["symbolic-ref", "-q", "--short", "HEAD"]).ok();
    let remote_names = git(root, &["remote"]).unwrap_or_default();
    let remotes = remote_names
        .lines()
        .filter(|s| s.len() <= 80 && s.chars().all(|c| c.is_alphanumeric() || "._-".contains(c)))
        .take(12)
        .collect::<Vec<_>>();
    let date = git(
        root,
        &["show", "-s", "--no-show-signature", "--format=%cI", &head],
    )
    .ok();
    Ok(json!({"branch":branch,"head":head,"committed_at":date,"remotes":remotes}))
}

impl Revision {
    fn check(&self, path: &Path) -> Result<Value> {
        let path = path.canonicalize()?;
        let Ok(rel) = path.strip_prefix(&self.root) else {
            return Ok(Value::Null);
        };
        let name = rel.to_str().context("non-UTF8 path")?.replace('\\', "/");
        let entry = git(
            &self.root,
            &["--literal-pathspecs", "ls-tree", &self.commit, "--", &name],
        )?;
        let mut parts = entry.split_whitespace();
        let mode = parts.next().unwrap_or("");
        if !matches!(mode, "100644" | "100755") || parts.next() != Some("blob") {
            return Ok(json!({"state":"not_in_revision","path":name}));
        }
        let blob = parts.next().context("missing blob")?;
        let current = git(&self.root, &["hash-object", "--no-filters", "--", &name])?;
        Ok(
            json!({"state":if current==blob {"matches_revision"} else {"working_copy_differs"},
            "commit":self.commit,"path":name,"blob":blob}),
        )
    }
}

fn fields(text: &str) -> BTreeMap<String, String> {
    let mut data = BTreeMap::new();
    for line in text.lines() {
        let line = line.trim();
        let Some((name, value)) = line
            .split_once("  - ")
            .or_else(|| line.split_once('='))
            .or_else(|| line.split_once(": "))
        else {
            continue;
        };
        let key = match name.trim().to_ascii_lowercase().as_str() {
            "ti" | "t1" | "title" => "title",
            "do" | "doi" => "doi",
            "pmid" => "pmid",
            "py" | "year" => "year",
            "version" | "revision" => "version",
            "supersedes" | "corrects" => "supersedes",
            "retracts" => "retracts",
            "subject" => "subject",
            "role" => "role",
            "status" => "status",
            "commit" => "commit",
            "suite" => "suite",
            "artifact" => "artifact",
            _ => continue,
        };
        let value = value
            .trim_end_matches(',')
            .trim()
            .trim_matches(['{', '}', '"'])
            .trim();
        if !value.is_empty() && value.len() <= 512 {
            data.entry(key.to_string())
                .or_insert_with(|| value.to_string());
        }
    }
    data
}

fn contains_term(text: &str, term: &str) -> bool {
    let text = text.to_lowercase();
    let term = term.to_lowercase();
    if !term.is_ascii() {
        return text.contains(&term);
    }
    let token = |c: char| c.is_ascii_alphanumeric() || c == '_' || c == '-';
    text.match_indices(&term).any(|(at, _)| {
        let next = &text[at + term.len()..];
        let inside_token = text[..at].chars().next_back().is_some_and(token)
            || next.chars().next().is_some_and(token);
        let qualified_prefix = term.contains('.')
            && next.starts_with('.')
            && next.chars().nth(1).is_some_and(token);
        !(inside_token || qualified_prefix)
    })
}

pub async fn run(args: &[OsString]) -> Result<()> {
    let mut data = None;
    let mut sources = BTreeSet::new();
    let mut terms = Vec::new();
    let mut root = None;
    let mut reference = None;
    let mut markdown = false;
    let mut it = args.iter();
    while let Some(option) = it.next() {
        if option == "--markdown" {
            markdown = true;
            continue;
        }
        if option == "--help" {
            println!("{HELP}");
            return Ok(());
        }
        let value = it.next().and_then(|v| v.to_str()).context(HELP)?;
        match option.to_str().context(HELP)? {
            "--data-dir" => data = Some(Path::new(value)),
            "--source" => {
                sources.insert(value.to_owned());
            }
            "--query" => terms.push(value.trim().to_owned()),
            "--git" => root = Some(Path::new(value)),
            "--ref" => reference = Some(value),
            _ => bail!("{HELP}"),
        }
    }
    ensure!(
        (1..=16).contains(&sources.len())
            && (1..=8).contains(&terms.len())
            && terms
                .iter()
                .all(|term| (2..=160).contains(&term.len()) && !term.contains(['\r', '\n']))
            && (reference.is_none() || root.is_some()),
        "{HELP}"
    );
    let data = data.context(HELP)?;
    let revision = root
        .map(|root| resolve(root, reference.unwrap_or("HEAD")))
        .transpose()?;
    let checkout = if let Some(rev) = &revision {
        let registered = kb_core::workspace::sources(data)?;
        registered
            .into_iter()
            .any(|s| {
                s.enabled
                    && sources.contains(&s.source_id)
                    && s.root.canonicalize().ok().as_ref() == Some(&rev.root)
            })
            .then(|| checkout(&rev.root).ok())
            .flatten()
    } else {
        None
    };
    let mut rows = Vec::new();
    let mut seen = BTreeSet::new();
    let mut gaps = Vec::new();
    let mut pending = terms.clone();
    let mut notices = Vec::new();
    let mut truncated = false;
    let mut pos = 0;
    while pos < pending.len() {
        let term = pending[pos].clone();
        pos += 1;
        let mut found = false;
        for source in &sources {
            let query = term
                .split(|c: char| !(c.is_alphanumeric() || c == '_'))
                .filter(|s| !s.is_empty())
                .collect::<Vec<_>>()
                .join(" ");
            ensure!(!query.is_empty(), "empty search term");
            let page = kb_core::search(
                data,
                &query,
                SearchOptions {
                    source_id: Some(source.clone()),
                    retrieval_mode: RetrievalMode::Lexical,
                    top_k: 20,
                    limit: 20,
                    hops: 0,
                    ..Default::default()
                },
            )
            .await?;
            truncated |= page.evidence_truncated || page.evidence.len() >= 20;
            for hit in page.evidence {
                ensure!(hit.source.source_id == *source, "out of scope evidence");
                let record =
                    kb_core::workspace::evidence(data, &hit.object_id, Some(hit.source.version))?;
                if record.status != "current" {
                    continue;
                }
                let Some(text) = record.text else { continue };
                if !contains_term(&text, &term) {
                    continue;
                }
                let loc = record.source.context("missing original")?;
                ensure!(
                    loc.source_id == *source && loc.file_hash == hit.source.file_hash,
                    "source changed"
                );
                found = true;
                if !seen.insert(hit.object_id.clone()) {
                    continue;
                }
                if rows.len() >= 80 {
                    truncated = true;
                    continue;
                }
                let path = Path::new(&loc.path);
                let meta = fields(&text);
                let get = |key: &str| meta.get(key).map(String::as_str).unwrap_or_default();
                if pos <= terms.len() {
                    for key in ["doi", "pmid", "subject", "supersedes", "retracts"] {
                        let id = get(key);
                        if pending.len() < 12
                            && (3..=128).contains(&id.len())
                            && id
                                .chars()
                                .all(|c| c.is_alphanumeric() || "-./_".contains(c))
                            && !pending.iter().any(|s| s.eq_ignore_ascii_case(id))
                        {
                            pending.push(id.to_owned());
                        }
                    }
                }
                for action in ["supersedes", "retracts"] {
                    if !get(action).is_empty() {
                        notices.push(
                            json!({"relation":action,"target":get(action),"object_id":hit.object_id,
                            "status":"local_notice_review_required"}),
                        );
                    }
                }
                let git = revision.as_ref().map(|rev| rev.check(path)).transpose()?;
                let receipt = if get("role") == "test-receipt" {
                    Some(match &revision {
                        None => "revision_unknown",
                        Some(rev) if get("commit") != rev.commit => "different_or_missing_revision",
                        _ if get("suite").is_empty() => "missing_suite",
                        _ if get("status") == "passed" => "reported_pass",
                        _ if get("status") == "failed" => "reported_failure",
                        _ => "unverified",
                    })
                } else {
                    None
                };
                rows.push(json!({"object_id":hit.object_id,"source":loc,"text":text,
                    "matched":term,"metadata":meta,"git":git,"receipt":receipt}));
            }
        }
        if !found {
            gaps.push(term);
        }
    }
    // Recheck each selected object after follow-up searches, before any output.
    for row in &rows {
        let loc = &row["source"];
        let read = kb_core::workspace::evidence(
            data,
            row["object_id"].as_str().context("id")?,
            loc["version"].as_i64(),
        )?;
        ensure!(
            read.status == "current"
                && read.source.is_some_and(
                    |s| s.file_hash == loc["file_hash"] && s.source_id == loc["source_id"]
                ),
            "source changed during review"
        );
    }
    if markdown {
        println!("# Evidence\n");
        if let Some(info) = &checkout {
            println!("Git checkout `{info}`\n");
        }
        for note in &notices {
            println!("- Review local notice: {note}");
        }
        for term in &gaps {
            println!("- No verified match: {term}");
        }
        if truncated {
            println!("- Results may be incomplete.");
        }
        for row in &rows {
            let src = &row["source"];
            println!(
                "\n## {} · v{} · lines {}–{} · {}\n",
                src["path"].as_str().unwrap_or(""),
                src["version"],
                src["start_line"],
                src["end_line"],
                row["object_id"]
            );
            if !src["page"].is_null() {
                println!("Page {}", src["page"]);
            }
            if !row["git"].is_null() {
                println!("Git {}", row["git"]);
            }
            if !row["receipt"].is_null() {
                println!("Receipt {}", row["receipt"]);
            }
            for line in row["text"].as_str().unwrap_or("").lines() {
                println!("> {line}");
            }
        }
    } else {
        println!(
            "{}",
            json!({"queries":pending,"evidence":rows,"unmatched":gaps,"notices":notices,"truncated":truncated,
            "checkout":checkout,"revision":revision.map(|rev|rev.commit)})
        );
    }
    Ok(())
}
