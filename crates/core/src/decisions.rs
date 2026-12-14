//! Effective-time projection over explicit, versioned project decision records.
use std::collections::{BTreeMap, BTreeSet};

use anyhow::Result;
use chrono::NaiveDate;
use rusqlite::{Connection, Transaction, params};
use serde::Serialize;

use crate::{
    SearchView,
    model::Snapshot,
    preparation::{Quote, quote},
    related::Verified,
};

#[derive(Clone, Copy, Eq, PartialEq)]
pub(crate) enum State {
    Confirmed,
    Withdrawn,
    Proposed,
}

pub(crate) struct Entry<'a> {
    pub key: &'a str,
    pub effective: NaiveDate,
    pub state: State,
    pub value: &'a str,
}

pub(crate) fn key_char(ch: char) -> bool {
    ch.is_ascii_alphanumeric() || matches!(ch, '_' | '-' | '.')
}

pub(crate) fn entry(line: &str) -> Option<Entry<'_>> {
    let mut fields = line.strip_prefix("Decision ")?.split('|').map(str::trim);
    let key = fields.next()?;
    let (project, field) = key.split_once('.')?;
    if project.is_empty() || field.is_empty() || key.len() > 96 || !key.chars().all(key_char) {
        return None;
    }
    let date = fields.next()?;
    let effective: NaiveDate = date.parse().ok()?;
    if date.len() != 10 {
        return None;
    }
    let state = match fields.next()? {
        "confirmed" => State::Confirmed,
        "withdrawn" => State::Withdrawn,
        "proposed" => State::Proposed,
        _ => return None,
    };
    let value = fields.next()?;
    if value.is_empty()
        || value.len() > 160
        || fields.next().is_some()
        || ((state == State::Withdrawn) != (value == "-"))
    {
        return None;
    }
    Some(Entry {
        key,
        effective,
        state,
        value,
    })
}

pub(super) fn build(tx: &Transaction<'_>, snapshot: &Snapshot) -> Result<()> {
    tx.execute_batch("CREATE TABLE decision_refs(subject TEXT NOT NULL, source TEXT NOT NULL, anchor TEXT NOT NULL,
        PRIMARY KEY(subject,source,anchor)) WITHOUT ROWID")?;
    let mut insert = tx.prepare("INSERT OR IGNORE INTO decision_refs VALUES(?,?,?)")?;
    for object in snapshot.objects().filter(|object| object.searchable()) {
        for record in object.text.lines().filter_map(|line| entry(line.trim())) {
            insert.execute(params![
                record.key.to_ascii_lowercase(),
                object.source.source_id,
                object.id
            ])?;
        }
    }
    Ok(())
}

#[derive(Debug, Serialize)]
pub(super) struct Status {
    pub subject: String,
    pub as_of: NaiveDate,
    pub effective: Option<NaiveDate>,
    pub state: &'static str,
    pub values: Vec<String>,
}

#[derive(Default)]
pub(super) struct Selection {
    pub proofs: Vec<(Quote, Status)>,
    pub excluded: BTreeSet<String>,
    pub project_aliases: Vec<Quote>,
}

pub(super) fn select(
    view: &SearchView,
    verified: &mut Verified<'_>,
    question: &str,
    source: Option<&str>,
) -> Result<Selection> {
    let empty = Selection::default();
    let words: Vec<_> = question
        .split(|ch: char| !key_char(ch))
        .filter(|word| !word.is_empty())
        .take(64)
        .collect();
    let explicit: Vec<_> = words
        .iter()
        .copied()
        .filter(|word| word.contains('.'))
        .collect();
    let asks_for_decision = crate::personal::mentions(
        question,
        &[
            "决议",
            "截至",
            "门禁",
            "生效",
            "现行",
            " as of ",
            "current decision",
            "effective",
        ],
    );
    if explicit.is_empty() && !asks_for_decision {
        return Ok(empty);
    }
    let dates: BTreeSet<NaiveDate> = words
        .iter()
        .map(|word| word.trim_end_matches('.'))
        .filter(|word| word.len() == 10)
        .filter_map(|word| word.parse().ok())
        .collect();
    if dates.len() > 1 {
        return Ok(empty);
    }
    let as_of = dates
        .first()
        .copied()
        .unwrap_or_else(crate::proactive::today);
    let db = Connection::open_with_flags(
        view.workspace
            .generation_dir(view.generation)
            .join(crate::lexical::INDEX),
        rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY,
    )?;
    if !db.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE name='decision_refs')",
        [],
        |row| row.get::<_, bool>(0),
    )? {
        return Ok(empty);
    }
    let mut statement = db.prepare(
        "SELECT subject,anchor FROM decision_refs WHERE
      (subject=?1 OR (?2<>'' AND subject>=?2 AND subject<?3)) AND (?4 IS NULL OR source=?4)
      ORDER BY subject,anchor LIMIT 129",
    )?;
    let mut subjects: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
    for exact in [true, false] {
        if !exact && !asks_for_decision {
            break;
        }
        for word in if exact { &explicit } else { &words } {
            if !exact && (word.contains('.') || word.len() < 3) {
                continue;
            }
            let name = word.trim_end_matches('.').to_ascii_lowercase();
            let start = if exact {
                String::new()
            } else {
                format!("{name}.")
            };
            let end = format!("{name}/");
            let rows = statement
                .query_map(params![name, start, end, source], |row| {
                    Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))
                })?
                .collect::<rusqlite::Result<Vec<_>>>()?;
            if rows.len() > 128 {
                return Ok(empty);
            }
            for (subject, id) in rows {
                subjects.entry(subject).or_default().insert(id);
            }
        }
        if !subjects.is_empty() {
            break;
        }
    }
    if subjects.len() != 1 {
        return Ok(empty);
    }
    let (subject, ids) = subjects.into_iter().next().unwrap();
    verified.load(ids.clone())?;
    // A changed original must not make an earlier decision current again.
    if ids.iter().any(|id| verified.get(id).is_none()) {
        return Ok(Selection {
            excluded: ids,
            ..empty
        });
    }
    let mut latest = None;
    let mut active = BTreeMap::new();
    for id in &ids {
        let Some(object) = verified.get(id) else {
            continue;
        };
        for line in object.text.lines().map(str::trim) {
            let Some(record) = entry(line) else { continue };
            if !record.key.eq_ignore_ascii_case(&subject)
                || record.state == State::Proposed
                || record.effective > as_of
                || latest.is_some_and(|date| record.effective < date)
            {
                continue;
            }
            if latest != Some(record.effective) {
                active.clear();
                latest = Some(record.effective);
            }
            active.entry(record.value).or_insert((object, line));
        }
    }
    let Some(effective) = latest else {
        return Ok(Selection {
            excluded: ids,
            ..empty
        });
    };
    let state = if active.len() > 1 {
        "conflict"
    } else if active.contains_key("-") {
        "withdrawn"
    } else {
        "confirmed"
    };
    let mut selection = Selection {
        excluded: ids,
        ..empty
    };
    let mut per_object = BTreeMap::<_, (_, usize, usize, Vec<String>)>::new();
    for (value, (object, line)) in active.into_iter().take(3) {
        let start = object
            .text
            .find(line)
            .expect("selected decision comes from source");
        let end = start + line.len();
        let (_, first, last, values) =
            per_object
                .entry(&object.id)
                .or_insert((object, start, end, Vec::new()));
        *first = (*first).min(start);
        *last = (*last).max(end);
        if value != "-" {
            values.push(value.to_owned());
        }
    }
    for (object, start, end, values) in per_object.into_values() {
        selection.excluded.remove(&object.id);
        selection.proofs.push((
            quote(object, &object.text[start..end]),
            Status {
                subject: subject.clone(),
                as_of,
                effective: Some(effective),
                state,
                values,
            },
        ));
    }
    Ok(selection)
}
