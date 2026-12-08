use crate::{
    Profile,
    capture::{PreferenceChange, stated_preference},
    snapshots::hash,
};
use anyhow::Result;
use rusqlite::{OptionalExtension, Transaction, params};

pub(super) const SCHEMA: &str = "CREATE TABLE IF NOT EXISTS captured_preference_keys (
    workspace TEXT NOT NULL, project TEXT NOT NULL, author TEXT NOT NULL, value_hash TEXT NOT NULL,
    memory_id TEXT NOT NULL, current INTEGER NOT NULL,
    PRIMARY KEY(workspace,project,author,value_hash)
);";

enum Known {
    Unknown,
    Current(String, i64),
    Retired,
    Ambiguous,
}

pub(super) enum Action {
    Write {
        id: String,
        expected: i64,
        retire: Option<(String, i64)>,
    },
    Unchanged,
    Unresolved,
}

fn lookup(tx: &Transaction<'_>, p: &Profile, value: &str) -> Result<Known> {
    let entry: Option<(String, Option<i64>, Option<String>)> = tx.query_row(
        "SELECT k.memory_id, CASE WHEN k.current AND m.state='active' AND m.author=k.author
                AND m.kind='preference' AND m.visibility='private' AND (m.expires IS NULL OR m.expires>unixepoch())
                THEN m.revision END, m.body
         FROM captured_preference_keys k
         LEFT JOIN memory_heads h ON (h.workspace,h.project,h.id)=(k.workspace,k.project,k.memory_id)
         LEFT JOIN memory_revisions m ON (m.workspace,m.project,m.id,m.revision)=(h.workspace,h.project,h.id,h.revision)
         WHERE (k.workspace,k.project,k.author,k.value_hash)=(?1,?2,?3,?4)",
        params![p.workspace_id,p.scope_id,p.principal_id,hash(value.as_bytes())],
        |r| Ok((r.get(0)?,r.get(1)?,r.get(2)?)),
    ).optional()?;
    Ok(match entry {
        Some((id, Some(revision), Some(body)))
            if current_value(&body).as_deref() == Some(value) =>
        {
            Known::Current(id, revision)
        }
        Some(_) => Known::Retired,
        None => Known::Unknown,
    })
}

fn current_value(body: &str) -> Option<String> {
    if let Some(current) = body
        .lines()
        .next()
        .and_then(|line| line.strip_prefix("当前偏好："))
    {
        return Some(current.to_owned());
    }
    body.lines()
        .next()
        .and_then(|line| line.strip_prefix("用户原话："))
        .and_then(stated_preference)
}

fn legacy(tx: &Transaction<'_>, p: &Profile, value: &str) -> Result<Known> {
    let mut stmt = tx.prepare(
        "SELECT m.id,m.revision,m.body FROM memory_heads h
         JOIN memory_revisions m USING(workspace,project,id,revision)
         WHERE (m.workspace,m.project,m.author)=(?1,?2,?3)
           AND m.kind='preference' AND m.visibility='private' AND m.state='active'
           AND (m.expires IS NULL OR m.expires>unixepoch())
           AND m.id GLOB 'capture-*'",
    )?;
    let mut rows = stmt.query(params![p.workspace_id, p.scope_id, p.principal_id])?;
    let mut matched = Known::Unknown;
    while let Some(row) = rows.next()? {
        let body: String = row.get(2)?;
        let quote = body
            .lines()
            .next()
            .and_then(|line| line.strip_prefix("用户原话："));
        if quote.and_then(stated_preference).as_deref() == Some(value) {
            if !matches!(matched, Known::Unknown) {
                return Ok(Known::Ambiguous);
            }
            matched = Known::Current(row.get(0)?, row.get(1)?);
        }
    }
    Ok(matched)
}

fn known(tx: &Transaction<'_>, p: &Profile, value: &str) -> Result<Known> {
    match lookup(tx, p, value)? {
        Known::Unknown => legacy(tx, p, value),
        other => Ok(other),
    }
}

pub(super) fn decide(
    tx: &Transaction<'_>,
    p: &Profile,
    change: &PreferenceChange,
    new_id: &str,
) -> Result<Action> {
    let Some(old) = &change.replaces else {
        return Ok(match lookup(tx, p, &change.current)? {
            Known::Unknown => Action::Write {
                id: new_id.into(),
                expected: 0,
                retire: None,
            },
            _ => Action::Unchanged,
        });
    };
    let existing = known(tx, p, old)?;
    if matches!(existing, Known::Retired) {
        return Ok(Action::Unchanged);
    }
    let replacement = known(tx, p, &change.current)?;
    Ok(match (existing, replacement) {
        (Known::Ambiguous, _) | (_, Known::Ambiguous) => Action::Unresolved,
        (Known::Current(old_id, old_revision), Known::Current(id, expected)) if old_id != id => {
            Action::Write {
                id,
                expected,
                retire: Some((old_id, old_revision)),
            }
        }
        (Known::Current(id, rev), _) | (_, Known::Current(id, rev)) => Action::Write {
            id,
            expected: rev,
            retire: None,
        },
        _ => Action::Write {
            id: new_id.into(),
            expected: 0,
            retire: None,
        },
    })
}

pub(super) fn remember(
    tx: &Transaction<'_>,
    p: &Profile,
    change: &PreferenceChange,
    id: &str,
) -> Result<()> {
    for (text, current) in change
        .replaces
        .iter()
        .map(|old| (old, false))
        .chain(std::iter::once((&change.current, true)))
    {
        tx.execute(
            "INSERT INTO captured_preference_keys VALUES (?1,?2,?3,?4,?5,?6)
             ON CONFLICT(workspace,project,author,value_hash)
             DO UPDATE SET memory_id=excluded.memory_id,current=excluded.current",
            params![
                p.workspace_id,
                p.scope_id,
                p.principal_id,
                hash(text.as_bytes()),
                id,
                current
            ],
        )?;
    }
    Ok(())
}
