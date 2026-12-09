use kb_engine_sdk::source::{self, Object, Operation, Output};
use serde::Deserialize;

#[derive(Deserialize)]
struct Data {
    snapshot: String,
    active: Vec<Entry>,
    history: Vec<Entry>,
    previous: Option<String>,
    #[serde(default)]
    removed: Vec<String>,
}

#[derive(Deserialize)]
struct Entry {
    object: Object,
    text: String,
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let request = source::read(std::io::stdin().lock())?;
    if request.source != "handbook" {
        return Ok(source::write(std::io::stdout().lock(), Output::Missing)?);
    }
    let data: Data = serde_json::from_reader(std::fs::File::open("snapshot.json")?)?;
    let result = match request.operation {
        Operation::Enumerate {
            snapshot,
            cursor,
            limit,
        } if snapshot.as_ref().is_none_or(|id| id == &data.snapshot)
            && (1..=source::PAGE_LIMIT).contains(&limit) =>
        {
            let offset = cursor.as_deref().unwrap_or("0").parse::<usize>()?;
            let objects = data
                .active
                .into_iter()
                .map(|item| item.object)
                .collect::<Vec<_>>();
            let total = objects.len();
            let end = offset.saturating_add(limit);
            Output::Page {
                snapshot: data.snapshot,
                next: (end < total).then(|| end.to_string()),
                objects: objects.into_iter().skip(offset).take(limit).collect(),
            }
        }
        Operation::Open {
            object_id,
            revision,
        } => data
            .active
            .into_iter()
            .chain(data.history)
            .find(|entry| entry.object.id == object_id && entry.object.revision == revision)
            .map(|entry| Output::Document {
                object: entry.object,
                text: entry.text,
            })
            .unwrap_or(Output::Missing),
        Operation::Changes {
            since,
            cursor,
            limit,
        } if data.previous.as_ref() == Some(&since) || data.snapshot == since => {
            let offset = cursor.as_deref().unwrap_or("0").parse::<usize>()?;
            let mut events = Vec::new();
            if data.snapshot != since {
                events.extend(data.active.into_iter().map(|item| Ok(item.object)));
                events.extend(data.removed.into_iter().map(Err));
            }
            let limit = limit.clamp(1, source::PAGE_LIMIT);
            let next =
                (offset.saturating_add(limit) < events.len()).then(|| (offset + limit).to_string());
            let (mut upserts, mut removed) = (vec![], vec![]);
            for event in events.into_iter().skip(offset).take(limit) {
                match event {
                    Ok(value) => upserts.push(value),
                    Err(value) => removed.push(value),
                }
            }
            Output::ChangePage {
                snapshot: data.snapshot,
                next,
                upserts,
                removed,
            }
        }
        Operation::Changes { .. } => Output::Unsupported,
        _ => Output::Missing,
    };
    source::write(std::io::stdout().lock(), result)?;
    Ok(())
}
