//! One-hop hints, never a resolved call graph. Only inspect quoted, masked bytes.
use super::*;

pub(super) fn annotate(value: &mut Value, text: &str, pos: usize, symbol: &str) {
    static DEFINE: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^\s*#\s*define\s+([A-Za-z_]\w*)\b").unwrap());
    static ASSIGN: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"([a-zA-Z_]\w*)\s*\)?\s*=\s*&?\s*$").unwrap());
    static DIRECTIVE: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?m)^[ \t]*#\s*(?:if|ifdef|ifndef|elif|else|endif)\b[^\n]*").unwrap()
    });
    let head = &text[..pos];
    let tail = text[pos + symbol.len()..].trim_start();
    let logical = head.replace("\\\r\n", " ").replace("\\\n", " ");
    let line = logical.rsplit('\n').next().unwrap();
    let binding = if let Some(c) = DEFINE.captures(line) {
        Some(("macro_wrapper", c[1].to_owned()))
    } else if (tail.starts_with([';', ',', '}']) || tail.is_empty())
        && let Some(c) = ASSIGN.captures(head)
    {
        Some(("assignment", c[1].to_owned()))
    } else {
        None
    };
    if let Some((kind, name)) = binding
        && identifier(&name)
        && name != symbol
    {
        value["binding"] = json!({"kind":kind,"name":name});
    }
    let directives: Vec<_> = DIRECTIVE
        .find_iter(head)
        .map(|m| m.as_str().trim())
        .collect();
    if !directives.is_empty() {
        value["local_directives"] = json!(directives);
    }
    if head.trim_end().ends_with('*')
        && tail
            .strip_prefix(')')
            .is_some_and(|s| s.trim_start().starts_with('('))
    {
        value["dereferenced_call"] = json!(true);
    }
}

// Only expand direct forwarding macros with a single identifier argument.
// Pasting, nested calls and expressions need the actual preprocessor.
fn forwarding(from: &Value, call: &Value, key: &str) -> Option<String> {
    static WRAP: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?m)^\s*#\s*define\s+(\w+)\((\w+)\)[ \t]+(\w+)\(\s*(\w+)\s*\)[ \t]*\r?$")
            .unwrap()
    });
    static CALL: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"\b(\w+)\s*\(\s*([a-zA-Z_]\w*)\s*\)").unwrap());
    let def = masked(from["excerpt"].as_str()?);
    let body = masked(call["excerpt"].as_str()?);
    let m = WRAP
        .captures_iter(&def)
        .find(|m| &m[1] == key && m[2] == m[4] && from["symbol"] == &m[3])?;
    let arg = CALL.captures_iter(&body).find(|m| &m[1] == key)?;
    Some(format!("{}({})", &m[3], &arg[2]))
}

pub(super) fn connect(sites: &[Site], i: usize, key: &str, edges: &mut Vec<Value>) {
    let from = &sites[i].value;
    for (j, s) in sites.iter().enumerate() {
        if s.value["symbol"] != key
            || s.value["source_id"] != from["source_id"]
            || s.value["object_id"] == from["object_id"]
            || s.owner.is_none()
        {
            continue;
        }
        let kind = if s.role == "possible_call" || s.value["dereferenced_call"] == true {
            "possible_dispatch"
        } else if matches!(s.role, "possible_write" | "reference") {
            "possible_alias_use"
        } else {
            continue;
        };
        let mut edge = json!({"kind":kind,"evidence":[i,j]});
        if from["binding"]["kind"] == "macro_wrapper"
            && let Some(expansion) = forwarding(from, &s.value, key)
        {
            edge["possible_expansion"] = json!(expansion);
        }
        edges.push(edge);
    }
}

pub(super) fn transitions(sites: &[Site], state: Option<&str>) -> Vec<Value> {
    let Some(field) = state else { return vec![] };
    let mut pairs = vec![];
    for (i, w) in sites.iter().enumerate() {
        if w.role != "possible_write" || w.owner.is_none() || w.value["symbol"] != field {
            continue;
        }
        for (j, r) in sites.iter().enumerate() {
            if r.role == "reference"
                && r.owner.is_some()
                && w.owner != r.owner
                && r.value["symbol"] == field
                && r.value["source_id"] == w.value["source_id"]
            {
                pairs.push(json!({"kind":"possible_write_read","evidence":[i,j]}));
            }
        }
    }
    pairs
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn bounded_binding_hints() {
        let def = json!({"symbol":"Target","excerpt":"#define Wrap(x) Target(x)"});
        let call = |expr: &str| forwarding(&def, &json!({"excerpt":expr}), "Wrap");
        assert_eq!(call("Wrap(page);").as_deref(), Some("Target(page)"));
        assert!(call("Wrap(page++);").is_none());
        assert!(call("// Wrap(page);").is_none());
        for (text, name) in [
            ("#define Wrap(x) \\\n Target(x)", "Wrap"),
            ("ops->flush = &Target;", "flush"),
            ("struct Buf *local = Target;", "local"),
            ("if (x == Target) {}", ""),
            ("Target();", ""),
        ] {
            let mut v = json!({});
            annotate(&mut v, text, text.find("Target").unwrap(), "Target");
            assert_eq!(v["binding"]["name"].as_str().unwrap_or_default(), name);
        }
    }

    #[tokio::test]
    async fn dispatch_guards_and_distinct_owners() -> Result<()> {
        let tmp = tempfile::tempdir()?;
        let root = tmp.path().join("src");
        let data = tmp.path().join("db");
        std::fs::create_dir(&root)?;
        for (name, code) in [
            ("worker.c", "void Advance(void) { shared->ready = 1; }\n"),
            (
                "config.c",
                "void Setup(void) {\n#ifdef FAST\n ops->flush = &Advance;\n#endif\n}\n",
            ),
            ("worker.h", "#define FlushNow() Advance()\n"),
            (
                "service.c",
                "void Service(void) { if (shared->ready) ops->flush(); }\n",
            ),
            ("client.c", "void Client(void) { FlushNow(); }\n"),
        ] {
            std::fs::write(root.join(name), code)?;
        }
        crate::ingest(&data, &root, crate::ingestion::ScanOptions::default()).await?;
        let v = analyze(&data, "Advance", Some("ready"))?;
        let rows = &v["evidence"];
        for name in ["flush", "FlushNow"] {
            assert!(
                v["indirect_candidates"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .any(|edge| {
                        let ids = &edge["evidence"];
                        let binding = &rows[ids[0].as_u64().unwrap() as usize];
                        let call = &rows[ids[1].as_u64().unwrap() as usize];
                        binding["binding"]["name"] == name
                            && call["symbol"] == name
                            && edge["kind"] == "possible_dispatch"
                    }),
                "{v}"
            );
        }
        assert_eq!(v["state_candidates"].as_array().unwrap().len(), 1);
        assert!(
            rows.as_array()
                .unwrap()
                .iter()
                .any(|s| s["local_directives"] == json!(["#ifdef FAST"]))
        );
        Ok(())
    }
}
