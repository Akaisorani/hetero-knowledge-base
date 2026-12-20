//! Offline work-IM envelopes. Never follow a platform URL or open an attachment.
use crate::model::*;
use anyhow::{Context, Result, bail, ensure};
use chrono::{DateTime, SecondsFormat, TimeDelta};
use serde_json::Value;
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
};

pub(crate) fn field(v: &Value, name: &str) -> Option<String> {
    v.get(name)?
        .as_str()
        .filter(|s| !s.trim().is_empty())
        .map(str::to_owned)
}
fn required(v: &Value, name: &str) -> Result<String> {
    field(v, name).with_context(|| format!("missing IM field {name}"))
}
fn utc(value: &str) -> Option<String> {
    DateTime::parse_from_rfc3339(value)
        .ok()
        .map(|t| t.to_utc().to_rfc3339_opts(SecondsFormat::Nanos, true))
}
fn relative(value: &str) -> bool {
    !value.is_empty()
        && !value.contains([':', '\\'])
        && value
            .split('/')
            .all(|part| !matches!(part, "" | "." | ".."))
}

pub(crate) type Revisions = BTreeMap<String, (i64, String)>;
pub(crate) struct Parsed {
    pub objects: Vec<Object>,
    pub revisions: Revisions,
    pub heads: BTreeMap<String, EventHead>,
    pub conversations: BTreeSet<String>,
}

/// Each export is a complete base snapshot plus its event history. Validate
/// overlaps and order by revision rather than trusting array arrival order.
pub(crate) fn parse(json: &Value, default_title: &str, source: &SourceRef) -> Result<Parsed> {
    let conversations = json["conversations"]
        .as_array()
        .context("conversations must be an array")?;
    let provider = field(json, "provider");
    let tenant = field(json, "tenant_id");
    let account = field(json, "account_id");
    let mut result = Vec::new();
    let mut checkpoints = Revisions::new();
    let mut heads = BTreeMap::new();
    let mut seen_conversations = BTreeSet::new();
    let mut identities = BTreeSet::new();
    for c in conversations {
        let conv = required(c, "conv_id")?;
        ensure!(
            seen_conversations.insert(conv.clone()),
            "duplicate conversation ID"
        );
        let title = field(c, "title").unwrap_or_else(|| default_title.to_owned());
        let local_conv = id("conversation", &[&source.file_id, &conv]);
        let logical_conv = match (&provider, &tenant, &account) {
            (Some(p), Some(t), Some(a)) => Some(id("im-conversation", &[p, t, a, &conv])),
            _ => None,
        };
        let scoped_id = logical_conv.as_ref().unwrap_or(&local_conv);
        identities.insert(scoped_id.clone());
        let mut messages = BTreeMap::new();
        for m in c["messages"].as_array().context("missing messages")? {
            let key = required(m, "message_id")?;
            ensure!(
                messages.insert(key, m.clone()).is_none(),
                "duplicate message ID in conversation"
            );
        }
        if let Some(events) = c.get("events") {
            let events = events.as_array().context("events must be an array")?;
            ensure!(events.len() <= 10000, "IM event budget exceeded");
            let mut by_event = BTreeMap::new();
            let mut ordered = BTreeMap::new();
            for e in events {
                let event = required(e, "event_id")?;
                let key = required(e, "message_id")?;
                let rev = e["revision"]
                    .as_i64()
                    .filter(|r| *r > 0)
                    .context("positive event revision required")?;
                ensure!(
                    matches!(required(e, "op")?.as_str(), "edit" | "upsert" | "withdraw")
                        && utc(&required(e, "event_at")?).is_some(),
                    "event requires a known operation and RFC3339 event time"
                );
                let mut canonical = e.clone();
                canonical.sort_all_objects();
                let hash = hash(&serde_json::to_vec(&canonical)?);
                if let Some(old) = by_event.insert(event, hash.clone()) {
                    ensure!(old == hash, "conflicting duplicate IM event");
                    continue;
                }
                ensure!(
                    ordered.insert((key, rev), (e, hash)).is_none(),
                    "conflicting message revisions"
                );
            }
            let mut withdrawn = BTreeSet::new();
            for ((key, revision), (event, digest)) in ordered {
                let base_revision = messages
                    .get(&key)
                    .and_then(|v| v["revision"].as_i64())
                    .unwrap_or(1);
                if revision < base_revision {
                    continue;
                }
                let op = required(event, "op")?;
                if revision == base_revision
                    && let Some(base) = messages.get(&key)
                {
                    ensure!(
                        op != "withdraw" && base["content"] == event["content"],
                        "event conflicts with the base message at the same revision"
                    );
                    continue;
                }
                match op.as_str() {
                    "withdraw" => {
                        messages.remove(&key);
                        withdrawn.insert(key.clone());
                    }
                    "edit" | "upsert" => {
                        ensure!(
                            !withdrawn.contains(&key),
                            "cannot restore a withdrawn message from a later update"
                        );
                        if op == "edit" {
                            ensure!(
                                messages.contains_key(&key),
                                "edit references an unknown message"
                            );
                        }
                        let message = messages.entry(key.clone()).or_insert_with(|| event.clone());
                        message["content"] = Value::String(required(event, "content")?);
                        message["revision"] = revision.into();
                        message["edited_at"] = Value::String(required(event, "event_at")?);
                        ensure!(
                            utc(message["edited_at"].as_str().unwrap()).is_some(),
                            "event requires RFC3339 time"
                        );
                        for f in ["thread_root_id", "reply_to_id", "attachments"] {
                            if let Some(changed) = event.get(f) {
                                message[f] = changed.clone();
                            }
                        }
                    }
                    _ => bail!("unknown IM event operation"),
                }
                heads.insert(
                    format!("{scoped_id}:{}", id("im-message", &[scoped_id, &key])),
                    EventHead {
                        revision,
                        digest: digest.clone(),
                        withdrawn: op == "withdraw",
                    },
                );
                checkpoints.insert(
                    format!(
                        "{scoped_id}:{}",
                        id("message", &[&source.file_id, &conv, &key])
                    ),
                    (revision, digest),
                );
            }
        }
        for (key, m) in messages {
            let text = m["content"]
                .as_str()
                .context("message content must be text")?;
            ensure!(
                text.len() <= 32 * 1024,
                "message exceeds 32 KiB; split export before import"
            );
            let created = field(&m, "created_at");
            let attachments: Vec<Attachment> = m
                .get("attachments")
                .map(|a| serde_json::from_value(a.clone()))
                .transpose()?
                .unwrap_or_default();
            ensure!(
                attachments.len() <= 64
                    && attachments
                        .iter()
                        .all(|a| !a.attachment_id.is_empty() && relative(&a.export_relative_path)),
                "invalid attachment reference; use a relative path within the export"
            );
            let mut location = source.clone();
            location.message_id = Some(key.clone());
            let revision = m
                .get("revision")
                .map(|v| {
                    v.as_i64()
                        .filter(|r| *r > 0)
                        .context("invalid message revision")
                })
                .transpose()?
                .unwrap_or(1);
            let details = MessageDetails {
                raw_conversation_id: Some(conv.clone()),
                logical_message_id: logical_conv.as_ref().map(|c| id("im-message", &[c, &key])),
                logical_conversation_id: logical_conv.clone(),
                provider: provider.clone(),
                tenant_id: tenant.clone(),
                account_id: account.clone(),
                conversation_kind: field(c, "kind"),
                author_id: field(&m, "author_id"),
                display_name: field(&m, "display_name"),
                created_at_utc: created.as_deref().and_then(utc),
                edited_at_utc: field(&m, "edited_at").as_deref().and_then(utc),
                revision: Some(revision),
                thread_root_id: field(&m, "thread_root_id"),
                reply_to_id: field(&m, "reply_to_id"),
                attachments,
            };
            result.push(Object {
                summary_title: String::new(),
                id: id("message", &[&source.file_id, &conv, &key]),
                kind: "message".into(),
                title: title.clone(),
                text: text.into(),
                source: location,
                symbol: None,
                message: Some(Message {
                    conversation_id: local_conv.clone(),
                    conversation_title: title.clone(),
                    role: required(&m, "role")?,
                    created_at: created,
                    details,
                }),
            });
        }
    }
    Ok(Parsed {
        objects: result,
        revisions: checkpoints,
        heads,
        conversations: identities,
    })
}

pub(crate) fn restrict(files: &mut Vec<FileRecord>, scope: &BTreeSet<String>) {
    let mut attachments = BTreeSet::new();
    for file in files
        .iter_mut()
        .filter(|f| !f.im_conversations.is_disjoint(scope))
    {
        file.objects.retain(|o| {
            o.message.as_ref().is_none_or(|m| {
                scope.contains(
                    m.details
                        .logical_conversation_id
                        .as_ref()
                        .unwrap_or(&m.conversation_id),
                )
            })
        });
        file.im_revisions.retain(|key, _| {
            key.split_once(':')
                .is_some_and(|(conv, _)| scope.contains(conv))
        });
        file.im_conversations.retain(|c| scope.contains(c));
        file.im_heads
            .retain(|key, _| key.split_once(':').is_some_and(|(c, _)| scope.contains(c)));
        if let Some(parent) = Path::new(&file.path).parent() {
            attachments.extend(
                file.objects
                    .iter()
                    .filter_map(|o| o.message.as_ref())
                    .flat_map(|m| &m.details.attachments)
                    .map(|a| parent.join(&a.export_relative_path)),
            );
        }
    }
    files.retain(|f| {
        !f.im_conversations.is_disjoint(scope)
            || (f.im_conversations.is_empty()
                && !f.relative_path.to_ascii_lowercase().ends_with(".json")
                && attachments.contains(Path::new(&f.path)))
    });
}

/// Retain only revision numbers and event digests while a registered room's
/// export is absent. An old copy at another path cannot revive a withdrawal.
pub(crate) fn reconcile(snapshot: &mut Snapshot, source: &str, files: &[FileRecord]) -> Result<()> {
    let observed: BTreeSet<&str> = files
        .iter()
        .flat_map(|f| f.im_conversations.iter().map(String::as_str))
        .collect();
    let incoming: BTreeMap<_, _> = files.iter().flat_map(|f| &f.im_heads).collect();
    if let Some(known) = snapshot.im_history.get(source) {
        for (key, old) in known {
            if key
                .split_once(':')
                .is_some_and(|(room, _)| observed.contains(room))
            {
                let next = incoming
                    .get(key)
                    .context("IM event history regressed in this registered source")?;
                ensure!(
                    (!old.withdrawn || next.withdrawn)
                        && (next.revision > old.revision
                            || (next.revision == old.revision && next.digest == old.digest)),
                    "IM event history regressed or attempts to restore a withdrawn message"
                );
            }
        }
    }
    if !incoming.is_empty() {
        let known = snapshot.im_history.entry(source.into()).or_default();
        known.extend(incoming.into_iter().map(|(k, v)| (k.clone(), v.clone())));
        ensure!(
            known.len() <= 50_000,
            "IM revision history exceeds the 50,000-message per-source budget"
        );
    }
    Ok(())
}

/// Same-room overlapping exports must not silently revive an old message.
/// An exact copy next to the original refers to the same attachment tree.
pub(crate) fn collapse_duplicates(
    files: &mut Vec<FileRecord>,
    previous: &[FileRecord],
) -> Result<bool> {
    let mut seen = BTreeMap::<String, (String, std::path::PathBuf)>::new();
    let mut duplicates = BTreeSet::new();
    let previous_ids: BTreeSet<_> = previous.iter().map(|f| &f.id).collect();
    files.sort_by(|a, b| {
        previous_ids
            .contains(&b.id)
            .cmp(&previous_ids.contains(&a.id))
            .then(a.relative_path.cmp(&b.relative_path))
    });
    for file in files.iter().filter(|f| !f.im_conversations.is_empty()) {
        let parent = Path::new(&file.path)
            .parent()
            .context("export needs a parent directory")?;
        for key in &file.im_conversations {
            if let Some((hash, old_parent)) = seen.get(key) {
                ensure!(
                    hash == &file.hash && old_parent == parent,
                    "overlapping IM snapshots for the same account/conversation; choose one current export per room"
                );
                duplicates.insert(file.id.clone());
            } else {
                seen.insert(key.clone(), (file.hash.clone(), parent.to_owned()));
            }
        }
    }
    files.retain(|f| !duplicates.contains(&f.id));
    Ok(!duplicates.is_empty())
}

pub(crate) fn preview(path: &Path) -> Result<Vec<serde_json::Value>> {
    use std::io::Read;
    let meta = std::fs::symlink_metadata(path)?;
    ensure!(
        meta.is_file() && !crate::ingestion::is_link(&meta) && meta.len() <= 2 * 1024 * 1024,
        "select a regular IM export up to 2 MiB"
    );
    let mut bytes = vec![];
    std::fs::File::open(path)?
        .take(2 * 1024 * 1024 + 1)
        .read_to_end(&mut bytes)?;
    ensure!(bytes.len() <= 2 * 1024 * 1024, "IM export exceeds 2 MiB");
    let (decoded, _) = crate::ingestion::decode(&bytes)?;
    let path = crate::ingestion::canonical(path)?;
    let json =
        crate::im_sources::normalize(&decoded, &path)?.context("unsupported IM export format")?;
    let p = required(&json, "provider")?;
    let t = required(&json, "tenant_id")?;
    let a = required(&json, "account_id")?;
    json["conversations"].as_array().context("missing IM conversations")?.iter().map(|c|{
        let conv=required(c,"conv_id")?;
        let messages=c["messages"].as_array().context("missing messages")?;
        let event_count=c["events"].as_array().map_or(0,Vec::len);
        Ok(serde_json::json!({"selection_id":id("im-conversation",&[&p,&t,&a,&conv]),"provider":p,"tenant_id":t,"account_id":a,"conv_id":conv,
            "title":field(c,"title"), "kind":field(c,"kind"), "base_messages":messages.len(),
            "event_count":event_count,
            "attachments":messages.iter().filter_map(|m|m["attachments"].as_array()).map(Vec::len).sum::<usize>()}))
    }).collect()
}

pub(crate) fn links(files: &[FileRecord], edges: &mut Vec<Edge>) {
    let paths: BTreeMap<_, _> = files
        .iter()
        .map(|f| ((&f.source_id, Path::new(&f.path)), &f.id))
        .collect();
    for f in files {
        let mut messages = BTreeMap::new();
        let mut timeline = BTreeMap::<_, Vec<_>>::new();
        for obj in &f.objects {
            if let (Some(m), Some(key)) = (&obj.message, &obj.source.message_id) {
                messages.insert((&m.conversation_id, key), &obj.id);
                if let Some(at) = m.details.created_at_utc.as_deref()
                    && let Ok(at) = DateTime::parse_from_rfc3339(at)
                {
                    timeline
                        .entry(&m.conversation_id)
                        .or_default()
                        .push((at, &obj.id));
                }
            }
        }
        for messages in timeline.values_mut() {
            messages.sort_unstable();
            for (index, pair) in messages.windows(2).enumerate() {
                let (earlier, later) = (pair[0], pair[1]);
                let gap = later.0 - earlier.0;
                if gap <= TimeDelta::zero()
                    || gap > TimeDelta::minutes(30)
                    || index
                        .checked_sub(1)
                        .is_some_and(|last| messages[last].0 == earlier.0)
                    || messages
                        .get(index + 2)
                        .is_some_and(|next| next.0 == later.0)
                {
                    continue;
                }
                for (from, to, relation) in [
                    (earlier.1, later.1, "NEXT_MESSAGE"),
                    (later.1, earlier.1, "PREVIOUS_MESSAGE"),
                ] {
                    edges.push(Edge {
                        from: from.clone(),
                        to: to.clone(),
                        relation: relation.into(),
                        evidence: from.clone(),
                        method: "im-export-time-adjacency-v1".into(),
                        confidence: 1.0,
                    });
                }
            }
        }
        for obj in &f.objects {
            let Some(m) = &obj.message else { continue };
            let mut add = |target: &str, relation: &str| {
                if obj.id != target {
                    edges.push(Edge {
                        from: obj.id.clone(),
                        to: target.into(),
                        relation: relation.into(),
                        evidence: obj.id.clone(),
                        method: "im-export-reference-v1".into(),
                        confidence: 1.0,
                    });
                }
            };
            for (name, key) in [
                ("REPLIES_TO", &m.details.reply_to_id),
                ("IN_THREAD", &m.details.thread_root_id),
            ] {
                if let Some(key) = key
                    && let Some(target) = messages.get(&(&m.conversation_id, key))
                {
                    add(target, name);
                }
            }
            if let Some(parent) = Path::new(&f.path).parent() {
                for att in &m.details.attachments {
                    let target = parent.join(&att.export_relative_path);
                    if let Some(id) = paths.get(&(&f.source_id, target.as_path())) {
                        add(id, "HAS_ATTACHMENT");
                    }
                }
            }
        }
    }
}
