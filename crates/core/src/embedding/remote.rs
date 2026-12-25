//! Explicit, one-shot SSH transport for E5 indexing. The remote side is a
//! trusted processor: it receives plaintext passages, never workspace paths.
use super::{E5_DIMENSIONS, E5_ID, LocalModel, batch::Stats, pool::Pool};
use crate::model::{Snapshot, hash};
use anyhow::{Context, Result, ensure};
use serde::{Deserialize, Serialize};
use std::{
    io::{BufRead, BufReader, Read, Write},
    path::PathBuf,
    process::{Child, Command, Stdio},
    sync::mpsc,
    time::Duration,
};

const PROTOCOL: &str = "hkb-e5-stdio-v1";
const MAX_LINE: u64 = 8 << 20;
const MAX_ROWS: usize = 512;
const MAX_BYTES: usize = 1 << 20;

#[derive(Clone)]
pub struct Target {
    config: PathBuf,
    alias: String,
}

impl Target {
    pub fn new(config: PathBuf, alias: &str) -> Result<Self> {
        ensure!(
            config.is_absolute() && config.is_file(),
            "require absolute SSH config path"
        );
        ensure!(
            (1..=128).contains(&alias.len())
                && alias.as_bytes()[0].is_ascii_alphanumeric()
                && alias
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || b"._-".contains(&c)),
            "use one host alias from the SSH config"
        );
        Ok(Self {
            config,
            alias: alias.to_owned(),
        })
    }
}

#[derive(Serialize, Deserialize)]
struct Reply {
    request: String,
    vectors: Vec<Vec<f32>>,
    workers: usize,
    stats: Stats,
}

fn frame(input: &mut impl BufRead) -> Result<Option<Vec<u8>>> {
    let mut data = vec![];
    if input.take(MAX_LINE + 1).read_until(b'\n', &mut data)? == 0 {
        return Ok(None);
    }
    ensure!(
        data.len() as u64 <= MAX_LINE && data.pop() == Some(b'\n'),
        "invalid E5 frame"
    );
    Ok(Some(data))
}

fn check_reply(reply: &Reply, digest: &str, count: usize) -> Result<()> {
    ensure!(
        reply.request == digest
            && reply.vectors.len() == count
            && (1..=32).contains(&reply.workers),
        "mismatched E5 reply"
    );
    for v in &reply.vectors {
        let norm = v.iter().map(|x| x * x).sum::<f32>();
        ensure!(
            v.len() == E5_DIMENSIONS && (norm - 1.).abs() < 0.002,
            "invalid E5 vector"
        );
    }
    ensure!(
        reply.stats.calls <= reply.stats.windows
            && reply.stats.windows <= MAX_BYTES * 2
            && reply.stats.tokens <= MAX_BYTES * 4
            && reply.stats.padded <= MAX_BYTES * 4
            && reply.stats.max_rows <= 64,
        "invalid E5 metrics"
    );
    Ok(())
}

pub fn serve() -> Result<()> {
    let dir = std::env::var_os("KB_E5_WORKER_MODEL")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(".local/models/multilingual-e5-small"));
    super::assets::enable();
    let model = LocalModel::from_directory(&dir)?;
    let mut pool = Pool::open(&Snapshot {
        model: model.id.clone(),
        local_model: Some(model),
        ..Snapshot::empty()
    })?;
    let mut input = std::io::stdin().lock();
    let mut out = std::io::stdout().lock();
    writeln!(out, "{PROTOCOL} {E5_ID}")?;
    out.flush()?;
    while let Some(line) = frame(&mut input)? {
        let texts: Vec<String> = serde_json::from_slice(&line).context("expected E5 passages")?;
        ensure!(
            (1..=MAX_ROWS).contains(&texts.len())
                && texts.iter().map(String::len).sum::<usize>() <= MAX_BYTES,
            "E5 batch exceeds limit"
        );
        pool.prepare(texts.len(), texts.iter().map(String::len).sum())?;
        let vectors = pool.passages(&texts.iter().map(String::as_str).collect::<Vec<_>>())?;
        let reply = Reply {
            request: hash(&line),
            vectors,
            workers: pool.len(),
            stats: pool.take_stats(),
        };
        let bytes = serde_json::to_vec(&reply)?;
        ensure!(bytes.len() < MAX_LINE as usize, "E5 reply too large");
        out.write_all(&bytes)?;
        out.write_all(b"\n")?;
        out.flush()?;
    }
    Ok(())
}

pub(crate) struct Client {
    child: Child,
    tx: Option<mpsc::Sender<Vec<u8>>>,
    rx: mpsc::Receiver<Result<Vec<u8>>>,
    pub workers: usize,
    pub stats: Stats,
}

impl Drop for Client {
    fn drop(&mut self) {
        self.tx.take();
        for _ in 0..10 {
            if matches!(self.child.try_wait(), Ok(Some(_))) {
                return;
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

impl Client {
    pub fn connect(target: Target) -> Result<Self> {
        #[cfg(windows)]
        let ssh = PathBuf::from(std::env::var_os("SystemRoot").context("missing Windows path")?)
            .join("System32/OpenSSH/ssh.exe");
        #[cfg(not(windows))]
        let ssh = "/usr/bin/ssh";
        let mut child = Command::new(ssh)
            .arg("-F")
            .arg(target.config)
            .args([
                "-T",
                "-a",
                "-x",
                "-oBatchMode=yes",
                "-oStrictHostKeyChecking=yes",
                "-oClearAllForwardings=yes",
                "-oConnectTimeout=15",
                "-oServerAliveInterval=15",
                "-oServerAliveCountMax=2",
                "-oControlMaster=no",
                "-oControlPath=none",
                &target.alias,
                "kb",
                "e5-worker",
            ])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .context("unable to start OpenSSH")?;
        let mut input = BufReader::new(child.stdout.take().context("missing E5 stdout")?);
        let mut out = child.stdin.take().context("missing E5 stdin")?;
        let (tx, outgoing) = mpsc::channel::<Vec<u8>>();
        let (incoming, rx) = mpsc::channel();
        // A silent or wedged worker cannot keep the generation lock indefinitely.
        std::thread::spawn(move || {
            loop {
                let result = frame(&mut input).and_then(|data| data.context("E5 session closed"));
                if incoming.send(result).is_err() {
                    break;
                }
                let Ok(bytes) = outgoing.recv() else { break };
                if out
                    .write_all(&bytes)
                    .and_then(|_| out.write_all(b"\n"))
                    .and_then(|_| out.flush())
                    .is_err()
                {
                    break;
                }
            }
        });
        let client = Self {
            child,
            tx: Some(tx),
            rx,
            workers: 1,
            stats: Stats::default(),
        };
        ensure!(
            client.read()? == format!("{PROTOCOL} {E5_ID}").as_bytes(),
            "unexpected remote E5 identity"
        );
        Ok(client)
    }

    fn read(&self) -> Result<Vec<u8>> {
        self.rx
            .recv_timeout(Duration::from_secs(180))
            .context("remote E5 timeout or disconnect")?
    }

    pub fn passages(&mut self, texts: &[&str]) -> Result<Vec<Vec<f32>>> {
        let mut result = vec![];
        let mut rest = texts;
        while !rest.is_empty() {
            let mut size = 0;
            let n = rest
                .iter()
                .take(MAX_ROWS)
                .take_while(|t| {
                    size += t.len();
                    size <= MAX_BYTES
                })
                .count();
            ensure!(n > 0, "individual E5 passage exceeds transfer limit");
            let bytes = serde_json::to_vec(&rest[..n])?;
            let digest = hash(&bytes);
            self.tx
                .as_ref()
                .context("E5 session closed")?
                .send(bytes)
                .map_err(|_| anyhow::anyhow!("E5 session closed"))?;
            let reply: Reply = serde_json::from_slice(&self.read()?)
                .map_err(|_| anyhow::anyhow!("invalid E5 response"))?;
            check_reply(&reply, &digest, n)?;
            self.workers = self.workers.max(reply.workers);
            self.stats.merge(reply.stats);
            result.extend(reply.vectors);
            rest = &rest[n..];
        }
        Ok(result)
    }
}

#[test]
fn reject_bad_worker_output() {
    let mut v = vec![0.; E5_DIMENSIONS];
    v[0] = 1.;
    let mut reply = Reply {
        request: "r".into(),
        vectors: vec![v],
        workers: 1,
        stats: Stats::default(),
    };
    assert!(check_reply(&reply, "r", 1).is_ok());
    assert!(check_reply(&reply, "x", 1).is_err());
    assert!(check_reply(&reply, "r", 2).is_err());
    reply.vectors[0][0] = f32::NAN;
    assert!(check_reply(&reply, "r", 1).is_err());
    reply.vectors[0].clear();
    assert!(check_reply(&reply, "r", 1).is_err());
    assert!(frame(&mut &b"truncated"[..]).is_err());
}
