//! Gateway registration and heartbeat. The identity key stays in the parent.
use super::{read, write};
use anyhow::{Context, Result, ensure};
use serde::Deserialize;
use serde_json::json;
use std::time::Duration;
use tokio::{
    io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader, Stdout},
    net::TcpStream,
    sync::mpsc,
    time::{Instant, sleep, timeout, timeout_at},
};

#[derive(Deserialize)]
struct Gateway {
    host: String,
    port: u16,
}

fn valid_role(role: &str) -> bool {
    role == "host"
        || role.strip_prefix("host.").is_some_and(|s| {
            s.len() == 32
                && s.bytes()
                    .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
        })
}

async fn connected(
    cfg: &Gateway,
    input: &mut mpsc::Receiver<Vec<u8>>,
    out: &mut Stdout,
    delay: &mut u64,
) -> Result<()> {
    let stream = timeout(
        Duration::from_secs(10),
        TcpStream::connect((cfg.host.as_str(), cfg.port)),
    )
    .await??;
    let (reader, mut writer) = stream.into_split();
    let mut reader = BufReader::new(reader);
    let mut nonce = [0; 32];
    timeout(Duration::from_secs(8), reader.read_exact(&mut nonce)).await??;
    write(out, &serde_json::to_vec(&json!({"nonce":nonce}))?).await?;
    // Bind a delayed signature to its original challenge, even across reconnects.
    let proof = timeout(Duration::from_secs(8), async {
        while let Some(raw) = input.recv().await {
            #[derive(Deserialize)]
            struct Signature {
                nonce: [u8; 32],
                proof: String,
            }
            let signed: Signature = serde_json::from_slice(&raw)?;
            if signed.nonce == nonce {
                return Ok(signed.proof);
            }
        }
        anyhow::bail!("parent closed")
    })
    .await??;
    ensure!(
        proof.ends_with('\n')
            && !proof[..proof.len() - 1].contains(['\n', '\r'])
            && proof.len() < 4096,
        "invalid proof"
    );
    writer.write_all(proof.as_bytes()).await?;
    let mut ack = [0; 3];
    timeout(Duration::from_secs(8), reader.read_exact(&mut ack)).await??;
    ensure!(&ack == b"OK\n", "registration rejected");
    *delay = 1;
    write(out, br#"{"online":true}"#).await?;
    loop {
        let until = Instant::now() + Duration::from_secs(12);
        timeout_at(until, writer.write_all(b"ping\n")).await??;
        let mut pong = false;
        loop {
            // Reject partial control lines when the heartbeat timer fires.
            let mut raw = Vec::new();
            let mut capped = (&mut reader).take(257);
            match timeout_at(until, capped.read_until(b'\n', &mut raw)).await {
                Err(_) => {
                    ensure!(raw.is_empty() && pong, "incomplete heartbeat");
                    break;
                }
                Ok(n) => {
                    ensure!(
                        n? > 0 && raw.ends_with(b"\n") && raw.len() <= 256,
                        "invalid response"
                    );
                }
            }
            let line = std::str::from_utf8(&raw[..raw.len() - 1])?;
            if line == "pong" {
                pong = true;
            } else if valid_role(line) {
                write(out, &serde_json::to_vec(&json!({"role":line}))?).await?;
            } else {
                anyhow::bail!("unknown gateway response")
            }
        }
    }
}
pub(super) async fn run() -> Result<()> {
    let mut src = tokio::io::stdin();
    let mut out = tokio::io::stdout();
    let cfg: Gateway = serde_json::from_slice(&read(&mut src, 4096).await?)?;
    ensure!(!cfg.host.is_empty() && cfg.port > 0, "invalid destination");
    let (tx, mut rx) = mpsc::channel(2);
    tokio::select! {
        r=read_signatures(&mut src,tx)=>r,
        r=register(&cfg,&mut rx,&mut out)=>r,
    }
}
async fn read_signatures(src: &mut tokio::io::Stdin, tx: mpsc::Sender<Vec<u8>>) -> Result<()> {
    loop {
        let frame = read(src, 4096).await?;
        tx.send(frame).await.context("controller stopped")?;
    }
}
async fn register(cfg: &Gateway, rx: &mut mpsc::Receiver<Vec<u8>>, out: &mut Stdout) -> Result<()> {
    let mut delay = 1;
    loop {
        let _ = connected(cfg, rx, out, &mut delay).await;
        write(out, br#"{"online":false}"#).await?;
        sleep(Duration::from_secs(delay)).await;
        delay = (delay * 2).min(15);
    }
}

#[test]
fn only_gateway_roles() {
    assert!(valid_role("host"));
    assert!(valid_role(&format!("host.{}", "a".repeat(32))));
    assert!(!valid_role("host.invalid"));
    assert!(!valid_role("host extra"));
}
