//! Conservative extracts for single-valued project facts in chat and documents.
use std::sync::LazyLock;

use chrono::NaiveDate;
use regex::Regex;

static PATTERNS: LazyLock<Vec<(&'static str, Regex)>> = LazyLock::new(|| {
    [
    ("owner", r"(?ix)^(?:effective\s+(?<date>\d{4}-\d\d-\d\d)\s*[,，:]\s*)?(?:the\s+)?(?<subject>[\p{L}\d][\p{L}\d_.\-\x20]{1,55}?)\s+project(?:'s)?\s+(?:sole\s+)?owner\s+(?<verb>is|will\ be|may\ be|might\ be|changes\ to)\s+(?<value>[\p{L}][\p{L}\-]{0,29}(?:\s+[\p{L}][\p{L}\-]{0,24}){0,2})[.!?]?$"),
    ("owner", r"^(?:(?:从|自)\s*(?<date>\d{4}-\d\d-\d\d)\s*起[，,：:\s]*)?(?<subject>[\p{L}\d][\p{L}\d_.\- ]{1,55}?)\s*项目(?:的)?(?:唯一)?负责人\s*(?<verb>可能是|暂定为|拟为|改为|变更为|为|是|由)\s*(?<value>[\p{L}][\p{L}\- ]{0,38}?)(?:担任)?[。！？]?$"),
    ("retry_limit", r"(?ix)^(?:effective\s+(?<date>\d{4}-\d\d-\d\d)\s*[,，:]\s*)?(?:the\s+)?(?<subject>[\p{L}\d][\p{L}\d_.\-\x20]{1,55}?)\s+project(?:'s)?\s+retry\s+limit\s+(?<verb>is|may\ be|changes\ to)\s+(?<value>\d{1,4})(?:\s+attempts)?[.!?]?$"),
    ("retry_limit", r"^(?:(?:从|自)\s*(?<date>\d{4}-\d\d-\d\d)\s*起[，,：:\s]*)?(?<subject>[\p{L}\d][\p{L}\d_.\- ]{1,55}?)\s*项目(?:的)?重试上限\s*(?<verb>可能是|暂定为|拟为|改为|变更为|为|是)\s*(?<value>\d{1,4})\s*次[。！？]?$"),
    ("owner", r"^(?:(?:从|自)\s*(?<date>\d{4}-\d\d-\d\d)\s*起[，,：:\s]*)?(?:可能|拟)?由\s*(?<value>[\p{L}][\p{L}\- ]{0,30}?)\s*(?<verb>接手|接管|牵头|负责)\s*(?<subject>[\p{L}\d][\p{L}\d_.\- ]{1,55}?)\s*项目[。！]?$"),
    ("owner", r"(?ix)^(?:(?:effective|as\s+of)\s+(?<date>\d{4}-\d\d-\d\d)[,，:\s]+)?(?<value>[\p{L}][\p{L}\-]{0,29}(?:\s+[\p{L}][\p{L}\-]{0,24}){0,2})\s+(?<verb>takes\s+over\s+as|serves\s+as)\s+(?:the\s+)?(?:owner|lead)\s+(?:of|for)\s+(?:the\s+)?(?<subject>[\p{L}\d][\p{L}\d_.\-\x20]{1,55}?)\s+project[.!]?$"),
    ("retry_limit", r"^(?:(?:从|自)\s*(?<date>\d{4}-\d\d-\d\d)\s*起[，,：:\s]*)?(?<subject>[\p{L}\d][\p{L}\d_.\- ]{1,55}?)\s*项目\s*(?<verb>改成最多|改为最多|最多|至多|至多允许)\s*重试\s*(?<value>\d{1,4})\s*次[。！]?$"),
    ("retry_limit", r"(?ix)^(?:(?:effective|as\s+of)\s+(?<date>\d{4}-\d\d-\d\d)[,，:\s]+)?(?:the\s+)?(?<subject>[\p{L}\d][\p{L}\d_.\-\x20]{1,55}?)\s+project\s+(?<verb>now\s+allows|allows)\s+at\s+most\s+(?<value>\d{1,4})\s+retries[.!]?$"),
].into_iter().map(|(field,pattern)|(field,Regex::new(pattern).expect("validated natural fact pattern"))).collect()
});

pub(crate) struct Entry<'a> {
    pub subject: String,
    pub field: &'static str,
    pub value: &'a str,
    pub effective: Option<NaiveDate>,
    pub handoff: bool,
    pub quote: &'a str,
}

pub(crate) fn parse(raw: &str) -> Option<Entry<'_>> {
    let quote = raw.trim();
    if quote.len() > 512 || quote.ends_with(['?', '？']) {
        return None;
    }
    let sentence = quote.trim_start_matches(['#', '-', '*', '>', ' ']);
    for (field, pattern) in PATTERNS.iter() {
        let Some(m) = pattern.captures(sentence) else {
            continue;
        };
        let subject = m
            .name("subject")?
            .as_str()
            .trim()
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" ")
            .to_lowercase();
        let value = m.name("value")?.as_str().trim();
        if subject.chars().count() < 2 || value.is_empty() {
            continue;
        }
        let lower = sentence.to_lowercase();
        // Reported, hypothetical and negated statements are never effective decisions.
        let weak = sentence.starts_with("拟由")
            || [
                "可能",
                "预计",
                "或将",
                "暂定",
                "拟为",
                "未确认",
                "尚未",
                "不是",
                "不是正式",
                "待确认",
                "据说",
                "如果",
                "否则",
                " might ",
                " may ",
                " draft ",
                " tbd",
                " not ",
                " proposed ",
                " supposed ",
            ]
            .iter()
            .any(|word| lower.contains(word));
        let effective = if weak || quote.starts_with('>') {
            None
        } else {
            m.name("date").and_then(|day| day.as_str().parse().ok())
        };
        let verb = m.name("verb")?.as_str().to_lowercase();
        let handoff = effective.is_some()
            && matches!(
                verb.as_str(),
                "changes to"
                    | "改为"
                    | "变更为"
                    | "接手"
                    | "接管"
                    | "takes over as"
                    | "改成最多"
                    | "改为最多"
                    | "now allows"
            );
        return Some(Entry {
            subject,
            field,
            value,
            effective,
            handoff,
            quote,
        });
    }
    None
}

pub(crate) fn requested_field(query: &str) -> Option<&'static str> {
    if [
        "owner", "lead", "负责", "交接", "接任", "牵头", "接手", "接管",
    ]
    .iter()
    .any(|cue| query.contains(cue))
    {
        Some("owner")
    } else if ["retry", "retries", "重试"]
        .iter()
        .any(|cue| query.contains(cue))
    {
        Some("retry_limit")
    } else {
        None
    }
}

static ALIASES: LazyLock<Vec<Regex>> = LazyLock::new(|| {
    [
    r"^(?<subject>[\p{L}\d][\p{L}\d_.\- ]{1,55}?)\s*项目\s*(?:[（(]\s*)?(?:又称|简称|代号(?:为)?|内部代号(?:为)?)\s*[：:]?\s*(?<alias>[\p{L}\d][\p{L}\d_.\- ]{1,55}?)\s*[）)]?[。.]?$",
    r"(?i)^(?<alias>[\p{L}\d][\p{L}\d_.\- ]{1,55}?)\s+is\s+(?:the|an)\s+(?:alias|codename)\s+for\s+(?:the\s+)?(?<subject>[\p{L}\d][\p{L}\d_.\- ]{1,55}?)\s+project[.]?$",
].into_iter().map(|rule|Regex::new(rule).expect("valid project alias expression")).collect()
});

pub(crate) fn alias(line: &str) -> Option<(String, String, &str)> {
    let quote = line.trim();
    if quote.starts_with('>')
        || quote.len() > 512
        || ["可能", "暂定", "拟", "待核对"]
            .iter()
            .any(|cue| quote.contains(cue))
    {
        return None;
    }
    let sentence = quote.trim_start_matches(['-', '*', '#', ' ']);
    let captures = ALIASES.iter().find_map(|r| r.captures(sentence))?;
    let normalize = |name| {
        captures.name(name).map(|part| {
            part.as_str()
                .split_whitespace()
                .collect::<Vec<_>>()
                .join(" ")
                .to_lowercase()
        })
    };
    let canonical = normalize("subject")?;
    let short = normalize("alias")?;
    (canonical != short).then_some((short, canonical, quote))
}

pub(crate) fn matches_subject(query: &str, subject: &str) -> bool {
    query.match_indices(subject).any(|(start, _)| {
        let end = start + subject.len();
        !query[..start]
            .chars()
            .next_back()
            .is_some_and(|c| c.is_ascii_alphanumeric())
            && !query[end..]
                .chars()
                .next()
                .is_some_and(|c| c.is_ascii_alphanumeric())
    })
}
