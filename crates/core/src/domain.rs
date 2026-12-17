//! Workspace vocabulary is operator data. Only exact excerpts produce fields.
//! No generated text is persisted, so edits and withdrawals follow the evidence.
use serde::Serialize;
use std::collections::BTreeSet;

#[derive(Debug, Serialize)]
pub struct Field {
    pub label: String,
    pub quote: String,
}

fn lists<'a>(text: &'a str, prefix: &'a str) -> impl Iterator<Item = Vec<&'a str>> {
    let english = match prefix {
        "字段：" => "Fields:",
        "同义词：" => "Synonyms:",
        _ => prefix,
    };
    text.lines()
        .filter_map(move |l| {
            let line = l.trim();
            line.strip_prefix(prefix).or_else(|| line.strip_prefix(english))
        })
        .take(32)
        .map(|line| {
            line.split('=')
                .map(str::trim)
                .filter(|s| !s.is_empty() && s.len() <= 64)
                .take(8)
                .collect::<Vec<_>>()
        })
        .filter(|g| !g.is_empty())
}
fn matches(text: &str, s: &str) -> bool {
    if s.is_ascii() {
        let word = |c: char| c.is_ascii_alphanumeric() || c == '_';
        text.match_indices(&s.to_ascii_lowercase()).any(|(i, _)| {
            !text[..i].chars().next_back().is_some_and(word)
                && !text[i + s.len()..].chars().next().is_some_and(word)
        })
    } else {
        text.contains(s)
    }
}
pub(crate) fn alternatives(text: &str, query: &str) -> String {
    let q = query.to_ascii_lowercase();
    let mut aliases = BTreeSet::new();
    for group in lists(text, "同义词：") {
        if group.iter().any(|s| matches(&q, s)) {
            aliases.extend(group.into_iter().filter(|s| !matches(&q, s)));
        }
    }
    aliases.into_iter().take(12).collect::<Vec<_>>().join(" ")
}

pub(crate) fn fields(text: &str, excerpt: &str) -> Vec<Field> {
    let groups = lists(text, "字段：").collect::<Vec<_>>();
    let mut out = Vec::new();
    for line in excerpt.lines().take(80) {
        let line = line.trim().trim_start_matches(['-', '*', '•', ' ']);
        let Some((key, value)) = line.split_once([':', '：']) else {
            continue;
        };
        if value.trim().is_empty() || line.chars().count() > 140 {
            continue;
        }
        if let Some(group) = groups
            .iter()
            .find(|g| g.iter().any(|label| label.eq_ignore_ascii_case(key.trim())))
        {
            out.push(Field {
                label: group[0].to_string(),
                quote: line.to_string(),
            });
        }
        if out.len() >= 6 {
            break;
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn aliases_require_whole_symbols_and_fields_are_verbatim() {
        let english = "Synonyms: Deadline=Due date\nFields: Responsible person=Owner";
        assert_eq!(alternatives(english, "What is the deadline?"), "Due date");
        assert_eq!(fields(english, "Owner: Alex").len(), 1);
        let d = "同义词：截止日期=due date=DDL\n字段：负责人=Owner=责任人";
        assert!(alternatives(d, "middle").is_empty());
        assert!(alternatives(d, "本次DDL是？").contains("截止日期"));
        let s = "Owner: Lin\n备注：原负责人是王\n- 责任人：周";
        let f = fields(d, s);
        assert_eq!(f.len(), 2);
        assert!(
            f.iter()
                .all(|v| v.label == "负责人" && s.contains(&v.quote))
        );
        assert!(fields(d, "Owner: ").is_empty());
    }
}
