//! One explicitly labelled measurement, with the same unit in every record.
//! Unknown syntax or ambiguous fields invalidate the entire shortcut.
pub(super) struct Filter<'a> {
    left: &'a str,
    op: &'a str,
    target: i128,
    unit: &'a str,
    kind: &'a str,
}

// Compare up to eight decimal places without rounding or interpreting IDs.
fn scaled(value: &str) -> Option<i128> {
    let unsigned = value.strip_prefix(['+', '-', '−']).unwrap_or(value);
    let (whole, frac) = unsigned.split_once('.').unwrap_or((unsigned, ""));
    if whole.is_empty()
        || (whole.len() > 1 && whole.starts_with('0'))
        || unsigned.ends_with('.')
        || frac.len() > 8
        || !whole
            .bytes()
            .chain(frac.bytes())
            .all(|b| b.is_ascii_digit())
    {
        return None;
    }
    let n = format!("{whole}{frac:0<8}").parse::<i128>().ok()?;
    Some(if value.starts_with(['-', '−']) {
        -n
    } else {
        n
    })
}

impl<'a> Filter<'a> {
    pub(super) fn parse(question: &'a str) -> Option<Self> {
        let body = question
            .trim()
            .trim_end_matches('。')
            .strip_prefix("逐条列出")?;
        let (condition, kind) = body.rsplit_once('的')?;
        if !matches!(kind, "记录" | "报告" | "日报") {
            return None;
        }
        let op = [
            "不超过",
            "不低于",
            "大于",
            "小于",
            "超过",
            "等于",
            ">=",
            "<=",
            "≥",
            "≤",
            ">",
            "<",
            "=",
        ]
        .into_iter()
        .find(|op| condition.contains(op))?;
        let (left, rhs) = condition.split_once(op)?;
        let rhs = rhs.trim();
        let (value, unit) = rhs.split_at(rhs.find(|c: char| !super::numeric(c))?);
        let unit = unit.trim();
        if unit.is_empty() || !unit.chars().all(char::is_alphabetic) {
            return None;
        }
        Some(Self {
            left: left.trim(),
            op,
            target: scaled(value)?,
            unit,
            kind,
        })
    }

    pub(super) fn matches(&self, name: &str, text: &str) -> Option<bool> {
        let field = self.left.strip_prefix(name)?.trim();
        if field.is_empty()
            || !field.chars().all(char::is_alphabetic)
            || (self.kind != "记录" && !text.contains(self.kind))
        {
            return None;
        }
        let mut fields = text
            .split(['，', '；', '。', ';', '\n'])
            .filter_map(|part| part.trim().strip_prefix(field));
        let raw = fields.next()?;
        if fields.next().is_some() {
            return None;
        }
        let raw = raw
            .trim()
            .strip_prefix(['：', ':'])
            .unwrap_or(raw.trim())
            .trim();
        let value = raw.strip_suffix(self.unit)?.trim();
        if matches!(value, "缺失" | "未记录" | "N/A") {
            return Some(false);
        }
        let n = scaled(value)?;
        Some(match self.op {
            "不超过" | "<=" | "≤" => n <= self.target,
            "不低于" | ">=" | "≥" => n >= self.target,
            "大于" | "超过" | ">" => n > self.target,
            "小于" | "<" => n < self.target,
            "等于" | "=" => n == self.target,
            _ => return None,
        })
    }
}
