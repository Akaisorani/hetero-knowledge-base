use super::*;
use crate::natural_facts::{alias, matches_subject, parse, requested_field};

pub(super) const SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS natural_v2_generations(origin TEXT PRIMARY KEY,generation INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS natural_facts(
  subject TEXT NOT NULL, field TEXT NOT NULL, value TEXT NOT NULL, effective TEXT,
  handoff INTEGER NOT NULL, id TEXT NOT NULL REFERENCES nodes ON DELETE CASCADE, quote TEXT NOT NULL,
  PRIMARY KEY (id,quote));
CREATE INDEX IF NOT EXISTS natural_slot ON natural_facts(field,subject,effective);
CREATE TABLE IF NOT EXISTS natural_aliases(alias TEXT NOT NULL, subject TEXT NOT NULL, quote TEXT NOT NULL,
 id TEXT NOT NULL REFERENCES nodes ON DELETE CASCADE, PRIMARY KEY(id,alias,subject));
CREATE INDEX IF NOT EXISTS natural_alias_names ON natural_aliases(alias,subject);";

pub(super) fn write(tx: &Transaction<'_>, object: &Object) -> Result<bool> {
    if object.source.visual.is_some() {
        return Ok(false);
    }
    let mut count = 0;
    let role = object.message.as_ref().map(|message| message.role.as_str());
    if matches!(role, Some("system" | "tool")) {
        return Ok(false);
    }
    tx.execute("DELETE FROM natural_facts WHERE id=?1", [&object.id])?;
    tx.execute("DELETE FROM natural_aliases WHERE id=?1", [&object.id])?;
    if role != Some("assistant") {
        for (short, subject, quote) in object.text.lines().filter_map(alias).take(16) {
            count += tx.execute(
                "INSERT OR IGNORE INTO natural_aliases VALUES (?1,?2,?3,?4)",
                params![short, subject, quote, object.id],
            )?;
        }
    }
    for claim in object.text.lines().filter_map(parse).take(16) {
        let effective = claim.effective.filter(|_| role != Some("assistant"));
        count += tx.execute(
            "INSERT OR IGNORE INTO natural_facts VALUES (?1,?2,?3,?4,?5,?6,?7)",
            params![
                claim.subject,
                claim.field,
                claim.value,
                effective.map(|date| date.to_string()),
                claim.handoff && effective.is_some(),
                object.id,
                claim.quote
            ],
        )?;
    }
    Ok(count > 0)
}

pub(super) fn connect(tx: &Transaction<'_>, origin: &str, id: &str) -> Result<()> {
    let mut statement = tx.prepare(
        "SELECT b.id,a.effective,b.effective,a.handoff,b.handoff
        FROM natural_facts a JOIN natural_facts b USING(field,subject)
        JOIN nodes n ON n.id=b.id
        WHERE a.id=?1 AND n.origin<>?2 AND lower(a.value)<>lower(b.value)
        ORDER BY b.effective DESC,b.id LIMIT 24",
    )?;
    let mut rows = statement.query(params![id, origin])?;
    while let Some(row) = rows.next()? {
        let other = row.get_ref(0)?.as_str()?;
        let left = row.get::<_, Option<String>>(1)?;
        let right = row.get::<_, Option<String>>(2)?;
        let new_left = row.get::<_, bool>(3)?;
        let new_right = row.get::<_, bool>(4)?;
        let (first, second) = if id < other { (id, other) } else { (other, id) };
        let (a, b, kind, weight) = match (&left, &right) {
            (Some(l), Some(r)) if l == r => (first, second, "CONFLICTS_WITH", 0.95),
            (Some(l), Some(r)) if l > r && new_left => (id, other, "SUPERSEDES", 0.95),
            (Some(l), Some(r)) if r > l && new_right => (other, id, "SUPERSEDES", 0.95),
            _ => (first, second, "NEEDS_REVIEW_WITH", 0.75),
        };
        tx.execute(
            "INSERT OR IGNORE INTO links VALUES (?1,?2,?3,?4)",
            params![a, b, kind, weight],
        )?;
    }
    Ok(())
}

struct Row {
    id: String,
    quote: String,
    value: String,
    effective: Option<NaiveDate>,
    handoff: bool,
}

#[derive(Default)]
struct AliasScope {
    label: Option<String>,
    names: BTreeSet<String>,
    quotes: Vec<preparation::Quote>,
    pending: bool,
}

fn alias_scope(
    db: &Connection,
    routes: &BTreeMap<String, PathBuf>,
    base_sources: &BTreeSet<String>,
    query: &str,
) -> Result<AliasScope> {
    if db
        .query_row(
            "SELECT 1 FROM sqlite_master WHERE name='natural_aliases'",
            [],
            |r| r.get::<_, i64>(0),
        )
        .optional()?
        .is_none()
    {
        return Ok(AliasScope::default());
    }
    let mut statement=db.prepare("SELECT a.alias,a.subject,a.quote,a.id,n.origin,n.source
        FROM natural_aliases a JOIN nodes n ON n.id=a.id
        WHERE a.alias IN (SELECT alias FROM natural_aliases WHERE instr(?1,alias)>0 OR instr(?1,subject)>0)
        ORDER BY a.alias,a.subject,a.id LIMIT 129")?;
    let mut rows = statement.query([query])?;
    let mut groups = BTreeMap::<String, Vec<(String, Option<preparation::Quote>)>>::new();
    while let Some(row) = rows.next()? {
        let origin = row.get_ref(4)?.as_str()?;
        if !routes.contains_key(origin)
            || (origin.is_empty() && !base_sources.contains(row.get_ref(5)?.as_str()?))
        {
            continue;
        }
        let short = row.get::<_, String>(0)?;
        let subject = row.get::<_, String>(1)?;
        let quote = row.get_ref(2)?.as_str()?;
        let quote = proof(db, routes, row.get_ref(3)?.as_str()?)?
            .filter(|object| object.text.contains(quote))
            .map(|object| preparation::quote(&object, quote));
        groups.entry(short).or_default().push((subject, quote));
    }
    let mut chosen = AliasScope::default();
    let mut subjects = BTreeSet::new();
    let mut direct_names = BTreeSet::new();
    for (short, declarations) in groups {
        let asks_alias = matches_subject(query, &short);
        let as_written = declarations
            .iter()
            .filter(|(subject, _)| matches_subject(query, subject))
            .map(|(subject, _)| subject.clone())
            .collect::<BTreeSet<_>>();
        if !asks_alias && as_written.is_empty() {
            continue;
        }
        let all = declarations
            .iter()
            .map(|(name, _)| name.as_str())
            .collect::<BTreeSet<_>>();
        let verified = declarations
            .iter()
            .filter(|(_, quote)| quote.is_some())
            .map(|(name, _)| name.as_str())
            .collect::<BTreeSet<_>>();
        chosen.pending |= all.len() != 1 || verified.len() != 1;
        let accepted = if asks_alias {
            direct_names.insert(short.clone());
            chosen.names.insert(short.clone());
            verified
                .into_iter()
                .map(str::to_owned)
                .collect::<BTreeSet<_>>()
        } else {
            if all.len() == 1 && verified.len() == 1 {
                chosen.names.insert(short.clone());
            }
            as_written
        };
        subjects.extend(accepted.iter().cloned());
        chosen.names.extend(accepted.iter().cloned());
        chosen.quotes.extend(
            declarations
                .into_iter()
                .filter(|(subject, _)| accepted.contains(subject))
                .filter_map(|(_, quote)| quote),
        );
    }
    chosen.pending |= subjects.len() > 1;
    chosen.label = if subjects.len() == 1 {
        subjects.pop_first()
    } else {
        direct_names.pop_first()
    };
    chosen.quotes.truncate(3);
    Ok(chosen)
}

pub(super) fn select(
    db: &Connection,
    routes: &BTreeMap<String, PathBuf>,
    base_sources: &BTreeSet<String>,
    query: &str,
) -> Result<(decisions::Selection, Vec<Evidence>)> {
    let query = query.to_lowercase();
    let Some(field) = requested_field(&query) else {
        return Ok(Default::default());
    };
    if db
        .query_row(
            "SELECT 1 FROM sqlite_master WHERE name='natural_facts'",
            [],
            |r| r.get::<_, i64>(0),
        )
        .optional()?
        .is_none()
    {
        return Ok(Default::default());
    }
    let times = query
        .split(|c| !decisions::key_char(c))
        .filter_map(|word| word.trim_end_matches('.').parse::<NaiveDate>().ok())
        .take(3)
        .collect::<BTreeSet<_>>();
    if times.len() > 1 {
        return Ok(Default::default());
    }
    let as_of = times
        .first()
        .copied()
        .unwrap_or_else(crate::proactive::today);
    let aliases = alias_scope(db, routes, base_sources, &query)?;
    let named = serde_json::to_string(&aliases.names)?;
    let mut stmt = db.prepare(
        "SELECT f.subject,f.value,f.effective,f.handoff,f.id,f.quote,n.origin,n.source
        FROM natural_facts f JOIN nodes n ON n.id=f.id
        WHERE f.field=?1 AND (instr(?2,f.subject)>0 OR f.subject IN (SELECT value FROM json_each(?3)))
        ORDER BY f.effective DESC,f.id LIMIT 513",
    )?;
    let mut data = stmt.query(params![field, query, named])?;
    let mut subjects = BTreeMap::<String, Vec<Row>>::new();
    while let Some(row) = data.next()? {
        let origin = row.get_ref(6)?.as_str()?;
        if !routes.contains_key(origin)
            || (origin.is_empty() && !base_sources.contains(row.get_ref(7)?.as_str()?))
        {
            continue;
        }
        let subject = row.get::<_, String>(0)?;
        let subject = if let Some(label) = aliases
            .label
            .as_ref()
            .filter(|_| aliases.names.contains(&subject))
        {
            label.clone()
        } else if matches_subject(&query, &subject) {
            subject
        } else {
            continue;
        };
        let day = row
            .get::<_, Option<String>>(2)?
            .map(|day| day.parse::<NaiveDate>())
            .transpose()?;
        subjects.entry(subject).or_default().push(Row {
            value: row.get(1)?,
            effective: day,
            handoff: row.get(3)?,
            id: row.get(4)?,
            quote: row.get(5)?,
        });
    }
    if subjects.len() != 1 {
        return Ok(Default::default());
    }
    let (subject, rows) = subjects.pop_first().expect("one subject");
    let mut selection = decisions::Selection {
        project_aliases: aliases.quotes,
        ..Default::default()
    };
    let mut evidence_rows = Vec::new();
    let eligible = rows
        .iter()
        .filter(|row| row.effective.is_none_or(|day| day <= as_of))
        .collect::<Vec<_>>();
    let latest = eligible.iter().filter_map(|row| row.effective).max();
    let current = eligible
        .iter()
        .copied()
        .filter(|row| row.effective == latest)
        .collect::<Vec<_>>();
    let values = current
        .iter()
        .map(|row| row.value.to_lowercase())
        .collect::<BTreeSet<_>>();
    let competing = eligible
        .iter()
        .any(|row| !values.contains(&row.value.to_lowercase()));
    let uncertain = eligible
        .iter()
        .any(|row| row.effective.is_none() && !values.contains(&row.value.to_lowercase()));
    let pending = aliases.pending
        || latest.is_none()
        || uncertain
        || (values.len() == 1 && competing && !current.iter().any(|row| row.handoff));
    let mut state = if pending {
        "pending"
    } else if values.len() > 1 {
        "conflict"
    } else {
        "confirmed"
    };
    let mut candidates = if pending { eligible.clone() } else { current };
    if times.is_empty() {
        // Keep an unconfirmed alternative visible even if the current date is known.
        candidates.sort_by_key(|row| row.effective.is_some());
    }
    let mut proofs = BTreeMap::new();
    for row in candidates.into_iter().take(16) {
        if let Some(object) = proof(db, routes, &row.id)? {
            if object.text.contains(&row.quote) {
                proofs
                    .entry((row.value.to_lowercase(), row.effective))
                    .or_insert((row, object));
            }
        } else {
            state = "pending";
        }
    }
    if proofs.is_empty() && state == "pending" {
        for row in eligible.into_iter().take(16) {
            if let Some(object) = proof(db, routes, &row.id)?
                && object.text.contains(&row.quote)
            {
                proofs.insert((row.value.to_lowercase(), row.effective), (row, object));
                break;
            }
        }
    }
    let label = format!(
        "{subject}.{}",
        if field == "owner" {
            "owner"
        } else {
            "retry_limit"
        }
    );
    selection
        .excluded
        .extend(rows.iter().map(|row| row.id.clone()));
    for (_, (row, object)) in proofs.into_iter().take(6) {
        let quote = preparation::quote(&object, &row.quote);
        let mut item = evidence(
            &row.id,
            object.source.version,
            object,
            if state == "pending" {
                "NEEDS_REVIEW"
            } else {
                "MATCH"
            },
            1.0,
            0,
        );
        item.excerpt.clone_from(&quote.excerpt);
        item.excerpt_start_byte = Some(quote.start_byte);
        item.excerpt_end_byte = Some(quote.end_byte);
        selection.excluded.remove(&row.id);
        selection.proofs.push((
            quote,
            decisions::Status {
                subject: label.clone(),
                as_of,
                effective: row.effective,
                state,
                values: vec![row.value.clone()],
            },
        ));
        evidence_rows.push(item);
    }
    for quote in &selection.project_aliases {
        if evidence_rows
            .iter()
            .any(|entry| entry.object_id == quote.object_id)
        {
            continue;
        }
        if let Some(object) = proof(db, routes, &quote.object_id)? {
            let mut item = evidence(
                &quote.object_id,
                quote.file_version,
                object,
                "PROJECT_ALIAS",
                1.0,
                0,
            );
            item.excerpt.clone_from(&quote.excerpt);
            item.excerpt_start_byte = Some(quote.start_byte);
            item.excerpt_end_byte = Some(quote.end_byte);
            evidence_rows.push(item);
        }
    }
    Ok((selection, evidence_rows))
}
