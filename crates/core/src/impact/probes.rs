//! Propose distinguishing experiments, with indexes into the exact evidence
//! returned to the reader. Never treat source order as control-flow proof.
use super::*;

pub(super) static LOCK: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
        r"(?i)\b(\w*lock(?:release|(?:conditional)?acquire)|\w*_(?:un)?lock)\s*\(\s*(&?[\w.>\-]+)",
    )
    .unwrap()
});
static CASE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\bcase\s+(\w+)\s*:").unwrap());
static CONTINUE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\bcontinue\s*;").unwrap());

pub(super) fn propose(sites: &[Site], symbol: &str, field: Option<&str>) -> Vec<Value> {
    let Some(field) = field.filter(|s| *s != symbol) else {
        return vec![];
    };
    let mut groups = BTreeMap::new();
    let mut state_sites = vec![];
    for (i, s) in sites.iter().enumerate() {
        if s.value["symbol"] == field && !matches!(s.role, "document_or_history" | "test_or_sql") {
            state_sites.push(i);
        }
        if s.owner.as_deref() == Some(symbol) {
            let key = (s.value["source_id"].as_str(), &s.file);
            groups.entry(key).or_insert_with(Vec::new).push(i);
        }
    }
    let mut out = vec![];
    for mut group in groups.into_values().take(4) {
        group.sort_by_key(|&i| (sites[i].line, i));
        let mut released = BTreeMap::new();
        let mut window = None;
        let mut skip = None;
        let mut cases = vec![];
        let mut found = false;
        for i in group {
            let s = &sites[i];
            let text = masked(s.value["excerpt"].as_str().unwrap_or_default());
            for m in LOCK.captures_iter(&text) {
                let call = m[1].to_ascii_lowercase();
                let arg = m[2].to_owned();
                if call.ends_with("release") || call.ends_with("_unlock") {
                    released.insert(arg, i);
                } else if let Some(&start) = released.get(&arg)
                    && sites[start].line < s.line
                {
                    window = Some((start, i, arg));
                }
            }
            for c in CASE.captures_iter(&text) {
                found |= &c[1] == field;
                if cases.last() != Some(&i) {
                    cases.push(i);
                }
            }
            if CONTINUE.is_match(&text) {
                skip = Some(i);
            }
            if s.value["symbol"] != field {
                continue;
            }
            if let Some((start, end, ref lock)) = window
                && sites[end].line < s.line
                && s.role == "possible_write"
            {
                out.push(json!({"kind":"state_after_relock","lock":lock,"evidence":[start,end,i],
                    "experiment":"Pause between release and reacquisition. Compare a concurrent update with an idle writer. Check the protected snapshot and any generation guard."}));
                window = None;
            }
            if let Some(branch) = skip
                && sites[branch].line < s.line
                && s.role == "possible_write"
            {
                out.push(json!({"kind":"possible_skipped_write","evidence":[branch,i],
                    "experiment":"Trace both branch outcomes. Check the field before its next consumer, including iterations that produce no output."}));
                skip = None;
            }
        }
        if !found
            && cases.len() >= 2
            && !state_sites.is_empty()
            && field.bytes().all(|b| !b.is_ascii_lowercase())
        {
            out.push(json!({"kind":"verify_switch_coverage","evidence":[cases[0],cases[1],state_sites[0]],
                "experiment":"Inspect the complete switch, default and conditional compilation. Round-trip the producer value and compare a neighboring handled value. Absence from excerpts does not establish a missing case."}));
        }
    }
    out.truncate(6);
    out
}
