//! The model sees a structural sketch, never the input path or sample.
use crate::llm::Client;
use anyhow::{Result, ensure};
use serde::{Deserialize, Serialize};
use std::io::Read;

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Sketch {
    layout: Vec<String>,
    nul_records: bool,
    truncated: bool,
    retry: bool,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Program {
    code: String,
}

const PROMPT: &str = r#"Design a small parser for one unfamiliar file structure. Return exactly one JSON object {"code":"..."}.
layout contains masked records. A = word, N = number, ... = omitted part. Actual words are unavailable.
Generate ONE Python expression using ONLY the functions below. No statements, comments, Markdown or arbitrary literals.
lines() yields all nonempty non-comment records, including a possible header, indexed from zero. It already splits NUL records.
skip(rows, n) drops n leading rows (1..8). Use only for clearly irrelevant banners.
where(rows, sep) keeps rows with sep. fields(rows, sep, [0,2]) emits the selected zero-based columns in each row. Indices 0..31. Only use fields as the final operation. For delimited records with double-quoted fields, use quoted(rows, sep, [0,1]) instead. A double quote is shown as Q in layout. Quoted columns retain their exact original text including quotes. Do not lose identifiers.
sep must be a single character from | , ; : = tab (escaped as \t). Preserve all useful text, especially values, skip columns dominated by repeated numeric measurements. Prefer a structured program over lines() for tables. For unstructured prose just use lines(). For an unsafe or uninterpretable layout return metadata(). Example: {"code":"fields(where(lines(), '|'), '|', [0,1])"}.
If retry is true, a previous attempt failed validation. Simplify your program."#;

pub(super) async fn run() -> Result<()> {
    let mut input = Vec::new();
    std::io::stdin().take(4097).read_to_end(&mut input)?;
    ensure!(input.len() <= 4096, "oversize format sketch");
    let sketch: Sketch = serde_json::from_slice(&input)?;
    ensure!(
        (1..=12).contains(&sketch.layout.len())
            && sketch.layout.iter().all(|row| {
                row.len() <= 96 && row.bytes().all(|b| b"ANQ. |,;:=\t[]{}()<>/-".contains(&b))
            }),
        "invalid structural sketch"
    );
    let Ok(client) = Client::new(Default::default(), 12_000) else {
        println!("{}", serde_json::json!({"unavailable":true}));
        return Ok(());
    };
    let program: Program = client
        .request(PROMPT, &serde_json::to_value(sketch)?, None)
        .await?;
    ensure!(program.code.len() <= 384, "oversize format program");
    println!("{}", serde_json::to_string(&program)?);
    Ok(())
}
