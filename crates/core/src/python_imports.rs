//! Resolve a deliberately small, conservative Python import grammar. Only
//! top-level declarations in the initial import block are eligible. Source
//! roots are import roots; parsing never invokes Python or imports a module.
use crate::model::{Edge, FileRecord, Object, SourceRef, id};
use regex::Regex;
use std::{
    collections::BTreeMap,
    path::{Path, PathBuf},
    sync::LazyLock,
};

static IMPORT: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
    r"^(?:import (?P<module>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)|from (?P<from>\.?[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*) import (?P<name>[A-Za-z_]\w*))(?: as [A-Za-z_]\w*)?\s*(?:#.*)?$"
).unwrap()
});

pub(crate) fn declarations(text: &str, source: &SourceRef, objects: &mut Vec<Object>) {
    let mut offset = 0;
    for (line, raw) in text.split_inclusive('\n').enumerate() {
        let start = offset;
        offset += raw.len();
        let stmt = raw.trim_end();
        if stmt.is_empty() || stmt.trim_start().starts_with('#') {
            continue;
        }
        if !IMPORT.is_match(stmt) {
            break;
        }
        let mut location = source.clone();
        location.start_line = line + 1;
        location.end_line = line + 1;
        location.start_offset = start;
        location.end_offset = start + stmt.len();
        objects.push(Object {
            summary_title: String::new(),
            id: id("python-import", &[&source.file_id, &line.to_string(), stmt]),
            kind: "import".into(),
            title: stmt.into(),
            text: stmt.into(),
            source: location,
            symbol: None,
            message: None,
        });
    }
}

pub(crate) fn links(files: &[FileRecord], edges: &mut Vec<Edge>) {
    let paths: BTreeMap<_, _> = files
        .iter()
        .filter(|f| {
            Path::new(&f.relative_path)
                .extension()
                .is_some_and(|e| e == "py")
        })
        .map(|f| ((&f.source_id, Path::new(&f.relative_path)), f))
        .collect();
    for f in files {
        for obj in f.objects.iter().filter(|o| o.kind == "import") {
            let Some(caps) = IMPORT.captures(&obj.text) else {
                continue;
            };
            let module = caps
                .name("module")
                .or_else(|| caps.name("from"))
                .unwrap()
                .as_str();
            let mut path = if module.starts_with('.') {
                Path::new(&f.relative_path)
                    .parent()
                    .unwrap_or(Path::new(""))
                    .to_owned()
            } else {
                PathBuf::new()
            };
            path.extend(module.trim_start_matches('.').split('.'));
            let module_file = path.with_extension("py");
            let package = path.join("__init__.py");
            let candidates = [
                paths.get(&(&f.source_id, module_file.as_path())),
                paths.get(&(&f.source_id, package.as_path())),
            ];
            let targets = candidates.into_iter().flatten().collect::<Vec<_>>();
            let [target] = targets.as_slice() else {
                continue;
            };
            let mut add = |end: &str, relation: &str| {
                edges.push(Edge {
                    from: f.id.clone(),
                    to: end.into(),
                    relation: relation.into(),
                    evidence: obj.id.clone(),
                    method: "python-static-import-header-v1".into(),
                    confidence: 1.0,
                })
            };
            add(&target.id, "IMPORTS");
            if let Some(name) = caps.name("name") {
                let mut defs = target.objects.iter().filter(|o| {
                    o.symbol.as_deref() == Some(name.as_str())
                        && !o.text.starts_with(char::is_whitespace)
                });
                if let Some(def) = defs.next()
                    && defs.next().is_none()
                {
                    add(&def.id, "IMPORTS_SYMBOL");
                }
            }
        }
    }
}
