//! Keep an enumerated set of short measurements aligned with its source IDs.
//! Shared layout is used to validate coverage, never as a deduplication key.
use serde_json::{Value, json};

fn numeric(c: char) -> bool {
    c.is_ascii_digit() || matches!(c, '+' | '-' | '−' | '.' | '/' | '%' | ':')
}
fn literals(s: &str) -> Vec<&str> {
    s.split(|c| !numeric(c))
        .filter(|v| v.bytes().any(|b| b.is_ascii_digit()))
        .collect()
}

pub(super) fn enumeration(question: &str, packet: &[Value]) -> bool {
    let q = question.to_lowercase();
    if !(2..=8).contains(&packet.len())
        || q.chars().any(|c| c.is_ascii_digit())
        || ![
            "各份",
            "逐条列",
            "每一份",
            "逐项列",
            "each report",
            "each record",
        ]
        .iter()
        .any(|w| q.contains(w))
        || [
            "最高",
            "最低",
            "只要",
            "大于",
            "小于",
            "超过",
            "筛选",
            "平均",
            "合计",
            "解释",
            "原因",
            "为什么",
            "差异",
            "compare",
            "average",
            "why",
            "only if",
        ]
        .iter()
        .any(|w| q.contains(w))
    {
        return false;
    }
    let first = packet[0]["excerpt"].as_str().unwrap_or_default();
    let parts = first
        .split(numeric)
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>();
    let subject = first
        .split(numeric)
        .next()
        .unwrap_or_default()
        .trim()
        .to_lowercase();
    if subject.chars().count() < 2 || !q.contains(&subject) || literals(first).len() < 2 {
        return false;
    }
    packet.iter().all(|s| {
        let Some(text) = s["excerpt"].as_str() else {
            return false;
        };
        s.get("machine_transcription").is_none()
            && s.get("worksheet_row").is_none()
            && text.chars().count() <= 200
            && super::citation_rows(text).count() <= 12
            && text
                .split(numeric)
                .filter(|v| !v.is_empty())
                .eq(parts.iter().copied())
    })
}

// Never silently publish an incomplete list, a swapped sign, or an
// unverified introductory count. Fall back to the short records themselves,
// with the same downstream version, permission and quotation checks.
pub(super) fn verify(question: &str, packet: &[Value], drafts: &mut Vec<Value>) -> bool {
    if !enumeration(question, packet) {
        return false;
    }
    let mut seen = std::collections::BTreeSet::new();
    let complete = drafts.len() == packet.len()
        && drafts.iter().all(|d| {
            let Some([reference]) = d["evidence"].as_array().map(Vec::as_slice) else {
                return false;
            };
            let Some(i) = reference["source"].as_u64().map(|n| n as usize) else {
                return false;
            };
            let Some(text) = packet.get(i).and_then(|s| s["excerpt"].as_str()) else {
                return false;
            };
            let line = d["statement"].as_str().unwrap_or_default();
            seen.insert(i)
                && super::locate_quote(text, reference) == Some(text.trim())
                && literals(line) == literals(text)
                && ![
                    "共",
                    "总计",
                    "一共",
                    "合计",
                    "其余",
                    "另外",
                    "total",
                    "altogether",
                ]
                .iter()
                .any(|w| line.to_lowercase().contains(w))
        });
    if !complete {
        *drafts = packet
            .iter()
            .enumerate()
            .map(|(i, s)| {
                json!({
                    "question_part":question, "statement":s["excerpt"],
                    "evidence":[{"source":i,"whole":true}]
                })
            })
            .collect();
    }
    !complete
}
