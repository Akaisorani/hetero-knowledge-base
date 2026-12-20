//! Do not delegate exact multiplication to the language model. Recompute
//! only explicit, complete products in base units from user-supplied factors.
//! No expression evaluation, unit conversions, or edits to original quotes.
pub(super) fn verify_product(question: &str, statement: &str) -> String {
    verify(question, statement).unwrap_or_else(|| statement.to_owned())
}

fn verify(question: &str, statement: &str) -> Option<String> {
    let (left, right) = statement.split_once(['=', '＝'])?;
    if right.contains(['=', '＝']) || left.contains(['“', '"', '「', '\x60']) {
        return None;
    }
    let expression = left
        .rsplit(['。', '，', '：', ':', '；', ';', '\n'])
        .next()?
        .trim();
    // Permit a natural-language lead-in, but never strip a preceding
    // operator, sign, exponent, decimal point, or another number.
    let expression = expression
        .rsplit_once(['共', '为'])
        .map_or(expression, |(_, v)| v.trim());
    let start = expression.find(|c: char| c.is_ascii_digit())?;
    let prefix = &expression[..start];
    if !prefix
        .chars()
        .all(|c| ('一'..='龥').contains(&c) || c.is_whitespace())
    {
        return None;
    }
    let factors = expression[start..]
        .split(['×', '*'])
        .map(str::trim)
        .collect::<Vec<_>>();
    if !(2..=8).contains(&factors.len()) {
        return None;
    }
    let numbers = question
        .split(|c: char| !c.is_ascii_digit() && c != '.')
        .collect::<Vec<_>>();
    let explicit_count = |factor: &str| {
        let Some(n) = factor.parse::<usize>().ok().filter(|v| (1..=9).contains(v)) else {
            return false;
        };
        let digit = "〇一二三四五六七八九".chars().nth(n).unwrap();
        question.match_indices(digit).any(|(i, _)| {
            let before = &question[..i];
            let after = &question[i + digit.len_utf8()..];
            !before.ends_with(['十', '百', '千', '点', '零'])
                && ["字节", "个", "次", "项", "条", "像素"]
                    .iter()
                    .any(|u| after.starts_with(u))
        })
    };
    let mut total = 1u128;
    for factor in factors {
        if !factor.bytes().all(|c| c.is_ascii_digit())
            || (factor != "1" && !numbers.contains(&factor) && !explicit_count(factor))
        {
            return None;
        }
        total = total.checked_mul(factor.parse::<u128>().ok()?)?;
    }
    let rhs = right.trim_start();
    let end = rhs.find(|c: char| !c.is_ascii_digit() && c != ',')?;
    let unit = rhs[end..].trim_start();
    if !["字节", "bytes", "个", "次", "项", "条", "像素"]
        .iter()
        .any(|u| unit.starts_with(u) && question.contains(u))
    {
        return None;
    }
    let value = &rhs[..end];
    if value.replace(',', "").parse::<u128>().ok()? == total {
        return None;
    }
    if value.contains(',')
        && (value.split(',').next()?.len() > 3 || value.split(',').skip(1).any(|s| s.len() != 3))
    {
        return None;
    }
    let index = statement.len() - rhs.len();
    let mut result = statement.to_owned();
    result.replace_range(index..index + end, &total.to_string());
    Some(result)
}

#[test]
fn exact_product_and_fences() {
    let q = "352×288、25 帧/秒、每像素三字节，1 秒多少字节？";
    assert_eq!(
        verify_product(
            q,
            "每秒 25 帧、每帧 352×288 个像素、每像素 3 字节，1 秒共 25×352×288×3＝7592400 字节，课件记作约 7.25 Mbyte。"
        ),
        "每秒 25 帧、每帧 352×288 个像素、每像素 3 字节，1 秒共 25×352×288×3＝7603200 字节，课件记作约 7.25 Mbyte。"
    );
    let q = "352×288、25 帧/秒、每像素3字节，1 秒多少字节？";
    assert_eq!(
        verify_product(q, "1 秒共 25×352×288×3＝7592400 字节。"),
        "1 秒共 25×352×288×3＝7603200 字节。"
    );
    for s in [
        "25×352×288×3=7.25 MiB",
        "25×352×288×3=7,603,200 字节",
        "5+25×352=4 字节",
        "-25×352=4 字节",
        "25×352=4.34 字节",
        "25×352=4×3 字节",
        "25×33=44 字节",
    ] {
        assert!(verify(q, s).is_none(), "{s}");
    }
}
