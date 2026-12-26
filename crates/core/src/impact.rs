//! Bounded C/C++ change review. Use the index for discovery and verify the
//! original before returning a quote or expanding a possible caller.
use crate::{Object, Workspace, large_source, lexical};
use anyhow::{Result, ensure};
use regex::Regex;
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
    sync::LazyLock,
};

const PER_QUERY: usize = 96;
const MAX_FILES: usize = 64;
const MAX_ORIGINS: usize = 64;
const PER_SYMBOL: usize = 20;

mod indirect;
mod probes;
#[cfg(test)]
mod tests;

fn identifier(s: &str) -> bool {
    (2..=96).contains(&s.len())
        && !s.as_bytes()[0].is_ascii_digit()
        && s.bytes().all(|b| b == b'_' || b.is_ascii_alphanumeric())
}

// Mask literals and comments without moving any byte offsets. Partial chunks
// can lack an opening delimiter, so even call-shaped hits are only candidates.
fn masked(text: &str) -> String {
    static IGNORE: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r#"(?s)/\*.*?(?:\*/|\z)|//[^\n]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'"#).unwrap()
    });
    let mut bytes = text.as_bytes().to_vec();
    for m in IGNORE.find_iter(text) {
        for c in &mut bytes[m.range()] {
            if *c != b'\n' {
                *c = b' ';
            }
        }
    }
    String::from_utf8(bytes).unwrap()
}

fn occurrence(text: &str, symbol: &str) -> Option<(usize, &'static str)> {
    static WORD: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[a-zA-Z_0-9]+").unwrap());
    static WRITE: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"^(?:\[[^\]\n]+\]\s*)*(?:[+*/%&|^-]=|<<=|>>=|\+\+|--|=(?:[^=]|$))").unwrap()
    });
    WORD.find_iter(text)
        .filter(|m| m.as_str() == symbol)
        .map(|m| {
            let tail = text[m.end()..].trim_start();
            let head = text[..m.start()].trim_end();
            let role = if tail.starts_with('(') {
                "possible_call"
            } else if WRITE.is_match(tail) || head.ends_with("++") || head.ends_with("--") {
                "possible_write"
            } else if head.ends_with("case") && tail.starts_with(':') {
                "case"
            } else {
                "reference"
            };
            (m.start(), role)
        })
        .min_by_key(|(_, role)| *role == "reference")
}

fn context(text: &str) -> Option<(usize, &'static str)> {
    // A generic early return often precedes the actual lock transition in
    // this chunk. Keep the transition in the quoted span for verification.
    if let Some(m) = probes::LOCK.find(text) {
        return Some((m.start(), "owner_context"));
    }
    static SIGNAL: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(
        r"(?i)\b\w*(?:lock|barrier|wait|sync|release|reset|free|atomic|signal|wakeup)\w*\s*\(|\b(?:case|switch|goto|continue|return|break)\b|(?:->|\.)\w+\s*(?:[+-]=|=[^=])"
    ).unwrap()
    });
    SIGNAL.find(text).map(|m| (m.start(), "owner_context"))
}

struct Site {
    role: &'static str,
    owner: Option<String>,
    file: String,
    line: usize,
    value: Value,
}

fn site(o: &Object, symbol: &str) -> Option<Site> {
    let path = Path::new(&o.source.path);
    let name = path.file_name()?.to_str()?;
    let label = if path.starts_with("scoped-sources") && name == o.source.file_id {
        o.title.split(" › ").next()?
    } else {
        name
    };
    let ext = Path::new(label).extension()?.to_str()?.to_ascii_lowercase();
    let code = matches!(ext.as_str(), "c" | "cc" | "cpp" | "cxx" | "h" | "hpp");
    let owner = if code {
        o.title
            .strip_prefix(label)
            .and_then(|s| s.strip_prefix(" › "))
            .filter(|s| identifier(s))
    } else {
        None
    };
    let (pos, role) = if code {
        let text = masked(&o.text);
        if let Some((pos, kind)) = occurrence(&text, symbol) {
            let role = if o.symbol.as_deref() == Some(symbol) {
                "definition"
            } else if kind == "possible_call" && owner == Some(symbol) {
                "signature_or_self_call"
            } else if kind == "possible_call" && owner.is_none() {
                "declaration_or_call"
            } else {
                kind
            };
            (pos, role)
        } else if owner == Some(symbol) {
            context(&text)?
        } else {
            return None;
        }
    } else if matches!(
        ext.as_str(),
        "md" | "txt" | "diff" | "patch" | "sql" | "spec" | "out"
    ) {
        let (pos, _) = occurrence(&o.text, symbol)?;
        (
            pos,
            if matches!(ext.as_str(), "sql" | "spec" | "out") {
                "test_or_sql"
            } else {
                "document_or_history"
            },
        )
    } else {
        return None;
    };
    let line = o.source.start_line + o.text[..pos].bytes().filter(|b| *b == b'\n').count();
    let start = o.text.ceil_char_boundary(pos.saturating_sub(150));
    let end = o.text.floor_char_boundary((pos + 330).min(o.text.len()));
    let mut value = json!({"symbol":symbol,"role":role,"owner":owner,"line":line,
        "file_name":name,"file_id":o.source.file_id,"source_id":o.source.source_id,
        "object_id":o.id,"file_version":o.source.version,"start_line":o.source.start_line,
        "end_line":o.source.end_line,"excerpt":&o.text[start..end],"excerpt_start_byte":start,
        "excerpt_end_byte":end});
    if code && role != "owner_context" {
        indirect::annotate(
            &mut value,
            &masked(&o.text)[start..end],
            pos - start,
            symbol,
        );
    }
    Some(Site {
        role,
        owner: owner.map(str::to_owned),
        file: o.source.file_id.clone(),
        line,
        value,
    })
}

#[derive(Default)]
struct Budget {
    checked: BTreeMap<(String, String, i64, String), bool>,
    stale: usize,
    truncated: bool,
    generations: BTreeMap<usize, i64>,
}

fn collect(
    ws: &Workspace,
    origin: Option<&str>,
    index: usize,
    symbol: &str,
    budget: &mut Budget,
    sites: &mut Vec<Site>,
) -> Result<()> {
    let _lease = ws.reader()?;
    let Some(generation) = ws.active()? else {
        return Ok(());
    };
    if let Some(old) = budget.generations.insert(index, generation) {
        ensure!(old == generation, "impact generation changed");
    }
    let db = lexical::reader(&ws.generation_dir(generation))?;
    let mut ids = BTreeSet::new();
    // Body and enclosing-definition searches have distinct budgets. A large
    // function's many fragments must not evict its callers or declarations.
    for query in [
        format!("body:\"{symbol}\""),
        format!("metadata:\"{symbol}\""),
    ] {
        let mut stmt = db.prepare("SELECT id FROM contextual_terms WHERE contextual_terms MATCH ?1 ORDER BY rank,id LIMIT ?2")?;
        let hits = stmt
            .query_map(rusqlite::params![query, (PER_QUERY + 1) as i64], |r| {
                r.get::<_, String>(0)
            })?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        budget.truncated |= hits.len() > PER_QUERY;
        ids.extend(hits.into_iter().take(PER_QUERY));
    }
    if ids.is_empty() {
        return Ok(());
    }
    let roots = ws.roots()?;
    let objects = ws.lookup(generation, &ids)?;
    budget.truncated |= objects.len() != ids.len();
    for mut o in objects {
        if o.kind != "chunk" {
            continue;
        }
        let Some(root) = roots.get(&o.source.source_id) else {
            budget.truncated = true;
            continue;
        };
        let key = (
            o.source.source_id.clone(),
            o.source.file_id.clone(),
            o.source.version,
            o.source.file_hash.clone(),
        );
        if budget.checked.len() >= MAX_FILES && !budget.checked.contains_key(&key) {
            budget.truncated = true;
            continue;
        }
        if !*budget.checked.entry(key).or_insert_with(|| {
            let ok = ws.verify_source(&o.source, root).is_ok();
            if !ok {
                budget.stale += 1
            }
            ok
        }) {
            continue;
        }
        if let Some(id) = origin {
            o.source.source_id = id.into();
        }
        if let Some(s) = site(&o, symbol) {
            sites.push(s);
        }
    }
    Ok(())
}

fn rank(sites: &mut Vec<Site>, budget: &mut Budget, limit: usize) {
    let mut counts = BTreeMap::new();
    sites.sort_by(|a, b| (&a.file, a.line).cmp(&(&b.file, b.line)));
    // Round robin by role and file to keep history, definitions, and readers
    // visible even for symbols with many updates in a single module.
    sites.sort_by_cached_key(|s| {
        let count = counts.entry((s.role, s.file.clone())).or_insert(0usize);
        *count += 1;
        let priority = match s.role {
            "definition" => 0,
            "possible_call" => 1,
            "possible_write" => 2,
            "case" => 3,
            "declaration_or_call" => 4,
            "document_or_history" => 5,
            "test_or_sql" => 6,
            "owner_context" => 8,
            _ => 7,
        };
        (*count, priority)
    });
    budget.truncated |= sites.len() > limit;
    sites.truncate(limit);
}

/// Search literal symbol uses, then independently verify at most two caller
/// names. The result deliberately contains no local directory names.
pub fn analyze(data: &Path, symbol: &str, state: Option<&str>) -> Result<Value> {
    ensure!(
        identifier(symbol) && state.is_none_or(identifier),
        "expected a C identifier"
    );
    let parent = Workspace::open(data, None, false)?;
    let _lease = parent.reader()?;
    let origins = large_source::published_origins(&parent, None)?;
    let mut budget = Budget {
        truncated: origins.len() > MAX_ORIGINS,
        ..Default::default()
    };
    let mut scan = |key: &str, limit: usize| -> Result<Vec<Site>> {
        let mut sites = vec![];
        collect(&parent, None, 0, key, &mut budget, &mut sites)?;
        for (i, (path, origin)) in origins.iter().take(MAX_ORIGINS).enumerate() {
            let ws = Workspace::open(path, None, false)?;
            collect(&ws, Some(origin), i + 1, key, &mut budget, &mut sites)?;
        }
        rank(&mut sites, &mut budget, limit);
        Ok(sites)
    };
    let mut sites = scan(symbol, PER_SYMBOL)?;
    let mut next = vec![];
    for s in &sites {
        if s.role == "possible_call"
            && let Some(name) = &s.owner
            && Some(name.as_str()) != state
            && !next.contains(name)
        {
            next.push(name.clone());
        }
    }
    if let Some(field) = state.filter(|s| *s != symbol) {
        sites.extend(scan(field, PER_SYMBOL)?);
    }
    for caller in next.iter().take(2) {
        sites.extend(scan(caller, 8)?);
    }
    let mut aliases = BTreeSet::new();
    let mut edges = vec![];
    let mut alias_truncated = false;
    for i in 0..sites.len() {
        let Some(key) = sites[i].value["binding"]["name"]
            .as_str()
            .map(str::to_owned)
        else {
            continue;
        };
        if !aliases.contains(&key) {
            if aliases.len() >= 2 {
                alias_truncated = true;
                continue;
            }
            aliases.insert(key.clone());
            if key != symbol
                && Some(key.as_str()) != state
                && !next.iter().take(2).any(|c| c == &key)
            {
                let hits = scan(&key, 8)?;
                sites.extend(hits);
            }
        }
        indirect::connect(&sites, i, &key, &mut edges);
    }
    let mut checks = vec![];
    if !aliases.is_empty() {
        checks.push("verify_binding_scope_and_preprocessed_calls");
    }
    if sites
        .iter()
        .any(|s| s.value.get("local_directives").is_some())
    {
        checks.push("verify_compilation_flags_and_active_branch");
    }
    let transitions = indirect::transitions(&sites, state);
    if !transitions.is_empty() {
        checks.push("verify_shared_identity_thread_entry_and_synchronization");
    }
    if !sites
        .iter()
        .any(|s| s.role == "definition" && s.value["symbol"] == symbol)
    {
        checks.push("locate_definition_or_macro");
    }
    if sites.iter().any(|s| s.role == "possible_write") {
        checks.push("compare_read_write_order_and_interleavings");
    }
    if sites.iter().any(|s| s.role == "document_or_history") {
        checks.push("verify_revision_and_branch");
    }
    if !sites.iter().any(|s| s.role == "test_or_sql") {
        checks.push("find_regression_and_negative_control");
    }
    checks.push("prove_reachability_and_compare_before_after");
    let probes = probes::propose(&sites, symbol, state);
    Ok(
        json!({"symbol":symbol,"state":state,"generation":budget.generations.get(&0),
        "probes":probes,
        "indirect_candidates":edges,"state_candidates":transitions,
        "truncated":budget.truncated || next.len()>2 || alias_truncated,"stale_files":budget.stale,
        "expanded_callers":next.into_iter().take(2).collect::<Vec<_>>(),
        "evidence":sites.into_iter().map(|s|s.value).collect::<Vec<_>>(),
        "checks":checks,"basis":"static_candidates_only"}),
    )
}
