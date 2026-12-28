//! Bounded grammar for requests where a partial match could invert the answer.
//! All operators and column numbers are internal. User values stay parameters.
use super::{View, decimal, periods::starts_period};
use regex::Regex;
use std::sync::LazyLock;

pub(super) struct Condition {
    pub fixed: Option<usize>,
    pub sql: String,
    pub label: String,
    pub param: String,
}

fn category(i: usize, name: &str, value: &str, exclude: bool) -> Condition {
    // “排除 X” removes only X. A missing category is not X.
    let (op, label) = if exclude {
        (" IS NOT ", format!("{name}≠{value}（含空值）"))
    } else {
        ("=", format!("{name}={value}"))
    };
    Condition {
        fixed: (!exclude).then_some(i),
        sql: format!("c{i}{op}?"),
        label,
        param: value.into(),
    }
}

fn take(s: &mut &str, choices: &[&str]) -> bool {
    for prefix in choices {
        if let Some(tail) = s.strip_prefix(prefix) {
            *s = tail.trim_start();
            return true;
        }
    }
    false
}

fn numeric(s: &mut &str, i: usize, name: &str, scale: u32) -> Option<Condition> {
    let (op, raw) = if take(s, &["为负数", "为负", "是负数"]) {
        ("<", "0")
    } else if take(s, &["为正数", "为正", "是正数"]) {
        (">", "0")
    } else {
        let op = if take(s, &["大于等于", "不低于", "不少于", ">=", "≥"]) {
            ">="
        } else if take(s, &["小于等于", "不高于", "不超过", "<=", "≤"]) {
            "<="
        } else if take(s, &["大于", "高于", "超过", ">"]) {
            ">"
        } else if take(s, &["小于", "低于", "少于", "<"]) {
            "<"
        } else if take(s, &["等于", "为", "="]) {
            "="
        } else {
            return None;
        };
        let end = s
            .bytes()
            .take_while(|c| c.is_ascii_digit() || matches!(c, b'+' | b'-' | b'.'))
            .count();
        let raw = &s[..end];
        *s = s[end..].trim_start();
        (op, raw)
    };
    let (n, places) = decimal(raw)?;
    let param = n.checked_mul(10i64.pow(scale.checked_sub(places)?))?;
    Some(Condition {
        fixed: None,
        sql: format!("n{i}{op}?"),
        label: format!("{name}{op}{raw}"),
        param: param.to_string(),
    })
}

impl View {
    pub(super) fn conditions(
        &self,
        q: &str,
        hits: Vec<(usize, String)>,
    ) -> Option<(Vec<Condition>, bool)> {
        if q.is_empty() {
            return Some((vec![], false));
        }
        // General summaries can request both the entire ledger and a subtotal.
        // Explicit restrictions must instead consume the whole request or abstain.
        static RISK: LazyLock<Regex> = LazyLock::new(|| {
            Regex::new(concat!(
                "排除|剔除|去掉|扣除|不含|不包含|不计|不算|不要|不考虑|除去|除.{0,80}外|不等|不为|不是|以外|之外|未含|",
                "上月|本月|上个月|这个月|本年|今年|去年|上周|本周|昨天|今天|最近|近[0-9]+[天月年]|",
                "[0-9]{4}[-/年][0-9]|[0-9]+月份?|财年|季度|财务月|自然月|近[一二两三四五六七八九十]+天|",
                "至|[0-9]日?到|之间|以前|以后|截至|或者|或|[<>=≥≤≠]|",
                "大于|小于|高于|低于|超过|少于|不少于|等于|为负|为正|是负数|是正数"
            ))
            .unwrap()
        });
        // “未撤销” can itself be a category. Only negate when the recorded
        // match is the shorter value, otherwise keep the full literal.
        let negated = hits.iter().any(|(_, v)| {
            q.match_indices(v)
                .any(|(p, _)| q[..p].trim_end().ends_with(['未', '非', '不']))
        });
        let numeric_assignment = self.scales.keys().any(|&i| {
            q.split(&self.columns[i]).skip(1).any(|tail| {
                tail.trim_start().strip_prefix('为').is_some_and(|v| {
                    v.trim_start()
                        .starts_with(|c: char| c.is_ascii_digit() || matches!(c, '-' | '+'))
                })
            })
        });
        if !negated && !numeric_assignment && !RISK.is_match(q) {
            for (i, name) in self.columns.iter().enumerate() {
                if self.scales.contains_key(&i) {
                    continue;
                }
                for suffix in q.split(name).skip(1) {
                    let mut tail = suffix.trim_start();
                    if take(&mut tail, &["为", "是"])
                        && !hits.iter().any(|(j, v)| i == *j && tail.starts_with(v))
                    {
                        return None;
                    }
                }
            }
            return Some((
                hits.iter()
                    .map(|(i, v)| category(*i, &self.columns[*i], v, false))
                    .collect(),
                false,
            ));
        }
        let mut s = q.trim();
        let mut conditions = Vec::new();
        // A final reminder to include zero or signed values is redundant
        // only when no numeric restriction has been applied.
        static INCLUSIVE_NOTE: LazyLock<Regex> = LazyLock::new(|| {
            Regex::new(
                r"^(?:零值?|正数|负数)(?:[及和、](?:零值?|正数|负数))*(?:都|均|也)计入[。？?]?$",
            )
            .unwrap()
        });
        while !s.is_empty() {
            if INCLUSIVE_NOTE.is_match(s)
                && conditions
                    .iter()
                    .all(|c: &Condition| c.sql.starts_with('c'))
            {
                break;
            }
            let except =
                s.starts_with('除') && !s.starts_with("除去") && take(&mut s, &["除了", "除"]);
            let exclude = except
                || take(
                    &mut s,
                    &[
                        "排除",
                        "剔除",
                        "除去",
                        "去掉",
                        "不包含",
                        "不含",
                        "不计入",
                        "不计",
                        "不考虑",
                        "不要",
                    ],
                )
                || (negated && take(&mut s, &["未", "非"]));
            let column = self
                .columns
                .iter()
                .enumerate()
                .filter(|(_, name)| s.starts_with(name.as_str()))
                .max_by_key(|(_, name)| name.len());
            if let Some((i, name)) = column {
                s = s[name.len()..].trim_start();
                if starts_period(s) {
                    if exclude {
                        return None;
                    }
                    conditions.extend(self.period(&mut s, Some(i))?);
                    continue;
                }
                if let Some(&scale) = self.scales.get(&i) {
                    if exclude {
                        return None;
                    }
                    let mut remainder = s;
                    if let Some(term) = numeric(&mut remainder, i, name, scale) {
                        s = remainder;
                        conditions.push(term);
                    }
                    continue;
                }
                let neg = take(&mut s, &["不等于", "不是", "不为", "!=", "≠"]);
                if neg && exclude {
                    return None;
                }
                let assigned = !neg && take(&mut s, &["等于", "为", "是", "="]);
                if let Some((_, v)) = hits.iter().find(|(j, v)| *j == i && s.starts_with(v)) {
                    conditions.push(category(i, name, v, exclude || neg));
                    s = s[v.len()..].trim_start();
                    if except && !take(&mut s, &["以外", "之外", "外"]) {
                        return None;
                    }
                } else if assigned || neg || exclude {
                    return None;
                }
                continue;
            }
            if starts_period(s) {
                if exclude {
                    return None;
                }
                conditions.extend(self.period(&mut s, None)?);
                continue;
            }
            let mut values = hits.iter().filter(|(_, v)| s.starts_with(v));
            if let Some((i, v)) = values.next() {
                if values.next().is_some() {
                    return None;
                }
                conditions.push(category(*i, &self.columns[*i], v, exclude));
                s = s[v.len()..].trim_start();
                if except && !take(&mut s, &["以外", "之外", "外"]) {
                    return None;
                }
                continue;
            }
            if exclude
                || !(take(
                    &mut s,
                    &[
                        "请", "在", "中", "仅", "统计", "的", "后", "并且", "且", "和", "与",
                        "当天", "、",
                    ],
                ) || take(
                    &mut s,
                    &[
                        "记录", "所有", "按", "各", "分组", "分布", "笔数", "行数", "总数",
                    ],
                ) || take(
                    &mut s,
                    &[
                        "合计", "总计", "总额", "汇总", "总和", "平均", "最大", "最小", "最高",
                        "最低",
                    ],
                ) || take(
                    &mut s,
                    &["是多少", "多少", "几行", "，", ",", "。", "？", "?"],
                ))
            {
                return None;
            }
        }
        (!conditions.is_empty() && conditions.len() <= 32).then_some((conditions, true))
    }
}
