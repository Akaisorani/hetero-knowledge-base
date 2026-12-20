//! Bounded context for agents using only verified, versioned source excerpts.
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
};

use serde::Serialize;

use crate::{
    Evidence,
    decisions::{Selection, Status},
    preparation::{ChatContext, Match, Quote},
};

const MAX_ITEMS: usize = 10;
const MAX_BYTES: usize = 4_800;

#[derive(Debug, Serialize)]
pub struct Context {
    pub generation: i64,
    pub text: String,
    pub bytes: usize,
    pub citations: Vec<Fragment>,
}

#[derive(Debug, Serialize)]
pub struct Fragment {
    pub object_id: String,
    pub file_version: i64,
    pub file_name: String,
    pub start_byte: usize,
    pub end_byte: usize,
    pub excerpt: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub message: Option<ChatContext>,
    pub context_for: Option<String>,
    pub page: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub visual: Option<crate::model::VisualLocation>,
    pub start_line: usize,
    pub end_line: usize,
    pub artifact: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    decision: Option<Status>,
}

impl Fragment {
    fn evidence(item: &Evidence) -> Option<Self> {
        Some(Self {
            object_id: item.object_id.clone(),
            file_version: item.source.version,
            file_name: Path::new(&item.source.path).file_name()?.to_str()?.into(),
            start_byte: item.excerpt_start_byte?,
            end_byte: item.excerpt_end_byte?,
            excerpt: item.excerpt.clone(),
            message: item.message.clone(),
            context_for: None,
            page: item.source.page,
            visual: item.source.visual.clone(),
            start_line: item.source.start_line,
            end_line: item.source.end_line,
            decision: None,
            artifact: false,
        })
    }

    fn quote(item: &Quote, anchor: Option<&str>) -> Self {
        Self {
            object_id: item.object_id.clone(),
            file_version: item.file_version,
            file_name: item.file_name.clone(),
            start_byte: item.start_byte,
            end_byte: item.end_byte,
            excerpt: item.excerpt.clone(),
            message: item.message.clone(),
            context_for: anchor.map(str::to_owned),
            page: item.page,
            visual: item.visual.clone(),
            start_line: item.start_line,
            end_line: item.end_line,
            decision: None,
            artifact: false,
        }
    }

    fn artifact(quote: &Quote) -> Self {
        let mut fragment = Self::quote(quote, None);
        fragment.artifact = true;
        fragment
    }

    fn render(&self) -> String {
        let label = |value: &str| {
            value
                .chars()
                .filter(|ch| !ch.is_control())
                .take(48)
                .collect::<String>()
        };
        let location = if let Some(message) = &self.message {
            format!(
                "{} · {} · {} · {}",
                label(&message.conversation),
                label(message.speaker.as_deref().unwrap_or(&message.role)),
                label(message.time.as_deref().unwrap_or("")),
                label(message.message_id.as_deref().unwrap_or(""))
            )
        } else if let Some(visual) = &self.visual {
            format!("{} · {}", label(&self.file_name), visual.label())
        } else if let Some(page) = self.page {
            format!("{} · 第 {page} 页", label(&self.file_name))
        } else {
            format!(
                "{} · 第 {}–{} 行",
                label(&self.file_name),
                self.start_line,
                self.end_line
            )
        };
        let decision = self
            .decision
            .as_ref()
            .map(|status| {
                format!(
                    "\nDecision {} as of {}: {} (effective {}){}",
                    status.subject,
                    status.as_of,
                    status.state,
                    status.effective.map(|date| date.to_string()).unwrap_or_else(|| "date unverified".into()),
                    if status.values.is_empty() {
                        String::new()
                    } else {
                        format!(
                            " · value: {}",
                            status
                                .values
                                .iter()
                                .map(|value| label(value))
                                .collect::<Vec<_>>()
                                .join(" / ")
                        )
                    }
                )
            })
            .unwrap_or_default();
        format!(
            "[{} v{} {}–{}] {}{}\n{}\n\n",
            self.object_id,
            self.file_version,
            self.start_byte,
            self.end_byte,
            location,
            decision,
            self.excerpt
        )
    }
}

pub(crate) fn multimodal(generation: i64, evidence: &[Evidence], base: Option<Context>) -> Context {
    let mut old = base.map_or_else(Vec::new, |context| context.citations);
    let mut text = String::new();
    let mut citations = Vec::new();
    for item in evidence {
        let reused = old.iter().position(|fragment| {
            fragment.object_id == item.object_id && fragment.file_version == item.source.version
        }).map(|index| old.swap_remove(index));
        let Some(fragment) = reused.or_else(|| Fragment::evidence(item)) else { continue };
        let segment = fragment.render();
        if citations.len() == MAX_ITEMS || text.len() + segment.len() > MAX_BYTES { break; }
        text.push_str(&segment);
        citations.push(fragment);
    }
    Context { generation, bytes: text.len(), citations, text }
}

pub(super) fn compile(
    generation: i64,
    evidence: &[Evidence],
    remaining: &BTreeMap<String, Match>,
    decision: Selection,
    engineering: &[Quote],
) -> Context {
    let mut text = String::new();
    let mut citations = Vec::new();
    let mut used = BTreeSet::new();
    let aliases:BTreeSet<_>=decision.project_aliases.iter().map(|quote| (quote.object_id.clone(),quote.start_byte,quote.end_byte)).collect();
    let linked= evidence.iter().filter(|item|item.depth==0).take(2).flat_map(|item| {
        item.preparation.as_ref().filter(|v|matches!(v.kind,"linked_row"|"shared_key"))
            .into_iter().flat_map(move |prep|prep.summary_quotes.iter().skip(1).map(move |q|(item,q)))
    }).collect::<Vec<_>>();
    let mut add = |item: Fragment| {
        let locator=(item.object_id.clone(),item.start_byte,item.end_byte);
        let is_alias=aliases.contains(&locator);
        if decision.excluded.contains(&item.object_id) && !is_alias {
            return None;
        }
        let key = (item.object_id.clone(), item.file_version, (is_alias || (item.context_for.is_some() && !linked.is_empty())).then_some((item.start_byte,item.end_byte)));
        if used.contains(&key) {
            return Some(false);
        }
        if citations.len() == MAX_ITEMS || item.excerpt.trim().is_empty() {
            return None;
        }
        let segment = item.render();
        if text.len() + segment.len() > MAX_BYTES {
            return None;
        }
        used.insert(key);
        text.push_str(&segment);
        citations.push(item);
        Some(true)
    };
    for (quote, status) in decision.proofs {
        let mut fragment = Fragment::quote(&quote, None);
        fragment.decision = Some(status);
        add(fragment);
    }
    for quote in decision.project_aliases {
        add(Fragment::quote(&quote,None));
    }
    let direct: Vec<_> = evidence.iter().filter(|item| item.depth == 0).collect();
    for item in direct
        .iter()
        .take(if engineering.is_empty() && linked.is_empty() { 5 } else { 3 })
        .filter_map(|item| {
            engineering
                .iter()
                .find(|quote| quote.object_id == item.object_id)
                .map(Fragment::artifact)
                .or_else(|| Fragment::evidence(item))
        })
    {
        add(item);
    }
    let mut companions=0;
    for &(root,q) in &linked {
        if direct.iter().take(3).any(|e|e.object_id==q.object_id && e.excerpt.contains(&q.excerpt)){continue}
        if add(Fragment::quote(q,Some(&root.object_id)))==Some(true){
            companions+=1;
            if companions==2{break}
        }
    }
    for quote in engineering {
        add(Fragment::artifact(quote));
    }
    let replies = direct.iter().filter_map(|item| {
        let preparation = item.preparation.as_ref()?;
        matches!(preparation.kind, "thread_reply" | "topic_reply").then_some((*item, preparation))
    });
    // A reply can carry additional original turns. Keep its own quote with any
    // supporting turns and share the same byte and citation budget.
    let mut added = 0;
    // A root can match the question strongly even when its brief decision
    // ranks below the retrieval limit. Recover one verified reply per root.
    for root in direct.iter().take(5).filter(|item| item.message.is_some()) {
        if added == 2 {
            break;
        }
        let followup = remaining
            .values()
            .filter(|candidate| candidate.preparation.kind == "thread_reply")
            .filter_map(|candidate| {
                let (reply, parents) = candidate.preparation.summary_quotes.split_last()?;
                parents
                    .iter()
                    .any(|parent| parent.object_id == root.object_id)
                    .then_some((candidate.score, reply))
            })
            .max_by(|a, b| a.0.total_cmp(&b.0));
        if let Some((_, reply)) = followup {
            added += usize::from(add(Fragment::quote(reply, Some(&root.object_id))) == Some(true));
        }
    }
    for (anchor, preparation) in replies.take(4) {
        if added == 2 {
            break;
        }
        let Some(main) = Fragment::evidence(anchor) else {
            continue;
        };
        if add(main).is_none() {
            continue;
        }
        for quote in preparation
            .summary_quotes
            .iter()
            .filter(|quote| quote.object_id != anchor.object_id)
        {
            if added == 2 {
                break;
            }
            added +=
                usize::from(add(Fragment::quote(quote, Some(&anchor.object_id))) == Some(true));
        }
        if added == 2 {
            break;
        }
    }
    for item in evidence.iter().filter_map(Fragment::evidence) {
        add(item);
    }
    Context {
        generation,
        bytes: text.len(),
        text,
        citations,
    }
}
