//! Pure calendar days. Refuse timestamps, partial dates and implicit "today".
use super::{Table, View, conditions::Condition};
use chrono::{Days, NaiveDate};
use regex::Regex;
use std::{collections::BTreeMap, sync::LazyLock};

fn day(value: &str) -> Option<NaiveDate> {
    if value.len() != 10 || value.starts_with("0000") {
        return None;
    }
    let date = value.parse::<NaiveDate>().ok()?;
    (date.to_string() == value).then_some(date)
}

pub(super) fn date_columns(t: &Table, columns: &[String]) -> BTreeMap<usize, bool> {
    columns
        .iter()
        .enumerate()
        .filter_map(|(i, name)| {
            let lower = name.to_ascii_lowercase();
            (["日", "日期", "时间"].iter().any(|s| name.ends_with(s))
                || lower == "date"
                || lower.ends_with("_date"))
            .then_some(i)
        })
        .map(|i| {
            let mut count = 0;
            for (_, row) in t.rows.iter().skip(1) {
                if let Some(v) = row.get(i).filter(|v| !v.is_empty()) {
                    if day(v).is_none() {
                        return (i, false);
                    }
                    count += 1;
                }
            }
            (i, count != 0)
        })
        .collect()
}

pub(super) fn starts_period(s: &str) -> bool {
    static START: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^(?:(?:截至|从|为|在|=)\s*)?[0-9]{4}[-/年][0-9]").unwrap());
    START.is_match(s)
}

impl View {
    // Parse a full period before considering categorical values: even an
    // endpoint absent from the ledger is a valid bound.
    pub(super) fn period(&self, s: &mut &str, named: Option<usize>) -> Option<Vec<Condition>> {
        static PERIOD: LazyLock<Regex> = LazyLock::new(|| {
            Regex::new(concat!(
                r"^(?:(截至|从|为|在|=)\s*)?([0-9]{4}-[0-9]{2}-[0-9]{2})",
                r"(?:\s*(?:至|到|~|～)\s*([0-9]{4}-[0-9]{2}-[0-9]{2})|\s*近\s*([0-9]{1,4})\s*天)?",
            ))
            .unwrap()
        });
        let captures = PERIOD.captures(s)?;
        // An invalid second date column is still ambiguous without a name.
        let i = named
            .or_else(|| (self.dates.len() == 1).then(|| *self.dates.keys().next().unwrap()))?;
        if !*self.dates.get(&i)? {
            return None;
        }
        let first = day(&captures[2])?;
        let prefix = captures.get(1).map(|m| m.as_str());
        let (lo, hi) = match (prefix, captures.get(3), captures.get(4)) {
            (Some("截至"), None, Some(n)) => {
                let n = n.as_str().parse::<u64>().ok()?.checked_sub(1)?;
                let lo = first.checked_sub_days(Days::new(n))?;
                day(&lo.to_string())?;
                (lo, Some(first))
            }
            (Some("截至"), _, _) | (_, _, Some(_)) => return None,
            (_, Some(end), None) => (first, Some(day(end.as_str())?)),
            (Some("从"), None, _) => return None,
            _ => (first, None),
        };
        let condition = |op: &str, date: NaiveDate| Condition {
            fixed: (op == "=").then_some(i),
            sql: format!("c{i}{op}?"),
            label: format!("{}{op}{date}", self.columns[i]),
            param: date.to_string(),
        };
        let terms = match hi {
            Some(hi) if hi < lo => return None,
            Some(hi) => vec![condition(">=", lo), condition("<=", hi)],
            None => vec![condition("=", lo)],
        };
        *s = s[captures[0].len()..].trim_start();
        if s.starts_with(['后', '前']) || starts_period(s) {
            return None;
        }
        Some(terms)
    }
}
