//! A federated answer is restricted to the selected hits. No fallback to
//! the active workspace, no remote follow-up queries, no cross-library writes.
use super::{anchored, compose, locate_quote, supported_signs};
use anyhow::{Context, Result, ensure};
use serde_json::{Value, json};
use std::{path::Path, process::Stdio};
use tokio::{io::AsyncWriteExt, process::Command};

type Hit = (String, i64);

async fn originals(home: &Path, hits: &[Hit]) -> Result<Vec<String>> {
    let executable = std::env::current_exe()?
        .with_file_name("link")
        .join(if cfg!(windows) {
            "kb-link.exe"
        } else {
            "kb-link"
        });
    let mut cmd = Command::new(executable);
    #[cfg(windows)]
    cmd.creation_flags(0x08000000);
    let mut child = cmd
        .arg("desktop")
        .arg("--home")
        .arg(home)
        .kill_on_drop(true)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()?;
    let input = serde_json::to_vec(&json!({"action":"answer_evidence","hits":hits}))?;
    let mut stdin = child.stdin.take().context("missing link input")?;
    stdin.write_all(&input).await?;
    drop(stdin);
    let out = child.wait_with_output().await?;
    ensure!(
        out.status.success(),
        "Unable to verify the selected library references. Search again."
    );
    let response: Value = serde_json::from_slice(&out.stdout)?;
    let texts: Vec<String> = serde_json::from_value(response["texts"].clone())?;
    ensure!(texts.len() == hits.len(), "Missing library references");
    Ok(texts)
}

fn resolve(draft: &Value, packet: &[Value], hits: &[Hit]) -> Value {
    if anchored(draft, packet) {
        let refs = draft["evidence"]
            .as_array()
            .unwrap()
            .iter()
            .map(|item| {
                // anchored checked every index, range and literal quote.
                let i = item["source"].as_u64().unwrap() as usize;
                let quote = locate_quote(packet[i]["excerpt"].as_str().unwrap(), item).unwrap();
                json!({"object_id":hits[i].0,"file_version":hits[i].1,"quote":quote})
            })
            .collect::<Vec<_>>();
        if supported_signs(draft["statement"].as_str().unwrap(), &refs) {
            return json!({"status":"supported","statement":draft["statement"],"evidence":refs});
        }
    }
    json!({"status":"unsupported","question_part":draft["question_part"]})
}

pub(super) async fn answer(
    client: &crate::llm::Client,
    home: &Path,
    question: &str,
    hits: &[Hit],
) -> Result<Value> {
    ensure!(
        (1..=24).contains(&hits.len()) && question.len() <= 16384,
        "Invalid answer input"
    );
    let texts = originals(home, hits).await?;
    // Assign opaque source numbers, keeping library and object IDs off the wire.
    let budget = (12000 / texts.len()).min(1600);
    let packet = texts.iter().enumerate().map(|(i, text)| {
        json!({"source":i,"document":i,"excerpt":text.chars().take(budget).collect::<String>()})
    }).collect::<Vec<_>>();
    ensure!(
        texts.iter().any(|s| !s.trim().is_empty()),
        "No verified text"
    );
    let records = super::records::select(question, &packet);
    let restored_records = records.is_some();
    let drafts = match records {
        Some(rows) => rows,
        None => compose(client, question, None, &packet, None, None).await?,
    };
    let claims = drafts
        .iter()
        .map(|draft| resolve(draft, &packet, hits))
        .collect::<Vec<_>>();
    ensure!(
        texts == originals(home, hits).await?,
        "Source changed. Search again."
    );
    Ok(json!({"claims":claims,"restored_records":restored_records,
        "model_route":if restored_records {"verified_records"} else {"configured"},
        "basis":"verified_search_hits"}))
}

#[test]
fn same_object_in_two_libraries() {
    let hits = [
        ("linked:[\"a\",\"same\"]".to_owned(), 2),
        ("linked:[\"b\",\"same\"]".to_owned(), 2),
    ];
    let packet = [json!({"excerpt":"red"}), json!({"excerpt":"blue"})];
    let mut draft = json!({"statement":"blue","evidence":[{"source":1,"quote":"blue"}]});
    let result = resolve(&draft, &packet, &hits);
    assert_eq!(result["evidence"][0]["object_id"], hits[1].0);
    draft["evidence"][0]["source"] = json!(0);
    assert_eq!(resolve(&draft, &packet, &hits)["status"], "unsupported");
}
