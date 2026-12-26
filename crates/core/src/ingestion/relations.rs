//! Resolve local names before unique cross-file definitions.
use crate::model::*;
use std::collections::{BTreeMap, BTreeSet};
pub fn relations(files: &[FileRecord]) -> Vec<Edge> {
    let objects = || files.iter().flat_map(|f| &f.objects);
    let mut symbols = BTreeMap::<&str, Option<&Object>>::new();
    // Native definitions are evidence chunks. Resolve within the same source
    // only; a second checkout must neither supply nor hide a definition.
    let mut native = BTreeMap::<&str, BTreeMap<&str, Option<&Object>>>::new();
    let mut local = BTreeMap::<(&str, &str), Option<&Object>>::new();
    for object in objects() {
        if let Some(name) = &object.symbol {
            let table = if object.kind == "chunk" {
                native.entry(&object.source.source_id).or_default()
            } else {
                &mut symbols
            };
            table
                .entry(name)
                .and_modify(|v| *v = None)
                .or_insert(Some(object));
            local
                .entry((&object.source.file_id, name))
                .and_modify(|v| *v = None)
                .or_insert(Some(object));
        }
    }
    let mut edges = vec![];
    for object in objects() {
        if object.kind == "file" {
            continue;
        }
        edges.push(Edge {
            from: object.source.file_id.clone(),
            to: object.id.clone(),
            relation: "CONTAINS".into(),
            evidence: object.id.clone(),
            method: if object.kind == "symbol" {
                "definition-regex-v1-heuristic"
            } else {
                "parser-structure-v1"
            }
            .into(),
            confidence: if object.kind == "symbol" { 0.7 } else { 1.0 },
        });
        edges.push(Edge {
            from: object.id.clone(),
            to: object.source.file_id.clone(),
            relation: "DEFINED_IN".into(),
            evidence: object.id.clone(),
            method: if object.kind == "symbol" {
                "definition-regex-v1-heuristic"
            } else {
                "parser-structure-v1"
            }
            .into(),
            confidence: if object.kind == "symbol" { 0.7 } else { 1.0 },
        });
        let definitions = native.get(object.source.source_id.as_str());
        if (symbols.is_empty() && definitions.is_none()) || !object.searchable() {
            continue;
        }
        // Preserve sorted token order and the original 64-edge bound.
        // Never collect the document's whole vocabulary. None denotes an ambiguous name.
        let tokens = object
            .text
            .split(|c: char| !c.is_alphanumeric() && c != '_')
            .filter(|word| {
                symbols.contains_key(*word)
                    || definitions.is_some_and(|defs| defs.contains_key(*word))
            })
            .collect::<BTreeSet<_>>();
        let mut count = 0;
        for token in tokens {
            let target = local
                .get(&(object.source.file_id.as_str(), token))
                .or_else(|| definitions.and_then(|defs| defs.get(token)))
                .or_else(|| symbols.get(token))
                .copied()
                .flatten();
            if let Some(symbol) = target.filter(|symbol| symbol.id != object.id) {
                edges.push(Edge {
                    from: object.id.clone(),
                    to: symbol.id.clone(),
                    relation: "MENTIONS".into(),
                    evidence: object.id.clone(),
                    method: "identifier-rule-v1-heuristic".into(),
                    confidence: 0.7,
                });
                count += 1;
                if count == 64 {
                    break;
                }
            }
        }
    }
    crate::im::links(files, &mut edges);
    crate::python_imports::links(files, &mut edges);
    edges
}
