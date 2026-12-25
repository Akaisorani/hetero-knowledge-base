//! Independent, bounded ONNX sessions for indexing only. Queries keep their
//! single warm provider. A managed scan reuses this pool across partitions.
use super::{Provider, batch::Stats, remote};
use crate::{model::Snapshot, work_budget};
use anyhow::{Context, Result};
use std::sync::{Arc, Mutex};

#[cfg(windows)]
fn available_bytes() -> Option<u64> {
    use windows_sys::Win32::System::SystemInformation::{GlobalMemoryStatusEx, MEMORYSTATUSEX};
    let mut info = MEMORYSTATUSEX {
        dwLength: std::mem::size_of::<MEMORYSTATUSEX>() as u32,
        ..Default::default()
    };
    // SAFETY: info is writable for exactly the size reported in dwLength.
    (unsafe { GlobalMemoryStatusEx(&mut info) } != 0).then_some(info.ullAvailPhys)
}

#[cfg(target_os = "linux")]
fn available_bytes() -> Option<u64> {
    use std::{fs::read_to_string, path::Path};
    let info = read_to_string("/proc/meminfo").ok()?;
    let mut free = info.lines().find_map(|line| {
        line.strip_prefix("MemAvailable:")?
            .split_whitespace()
            .next()?
            .parse::<u64>()
            .ok()
    })? * 1024;
    // Check both the container root and nested cgroup limits.
    let root = Path::new("/sys/fs/cgroup");
    let groups = read_to_string("/proc/self/cgroup").ok()?;
    for line in groups.lines() {
        let mut parts = line.splitn(3, ':');
        parts.next()?;
        let (base, limit, usage) = match parts.next()? {
            "" => (root.to_owned(), "memory.max", "memory.current"),
            names if names.split(',').any(|name| name == "memory") => (
                root.join("memory"),
                "memory.limit_in_bytes",
                "memory.usage_in_bytes",
            ),
            _ => continue,
        };
        let rel = parts.next()?.trim_start_matches('/');
        let leaf = if rel.split('/').any(|s| s == "..") {
            base.clone()
        } else {
            base.join(rel)
        };
        for path in leaf.ancestors().take_while(|p| p.starts_with(&base)) {
            if let Ok(value) = read_to_string(path.join(limit))
                && let Ok(max) = value.trim().parse::<u64>()
            {
                let used = read_to_string(path.join(usage))
                    .ok()?
                    .trim()
                    .parse::<u64>()
                    .ok()?;
                free = free.min(max.saturating_sub(used));
            }
        }
    }
    Some(free)
}

#[cfg(not(any(target_os = "linux", windows)))]
fn available_bytes() -> Option<u64> {
    None
}

fn target(
    cpus: usize,
    intra: usize,
    free: u64,
    rows: usize,
    bytes: usize,
    requested: Option<usize>,
) -> usize {
    // Leave at least half the available memory for the workspace, runtime and OS.
    // Reserve 1.5 GiB per *extra* 470 MB model including initialization scratch.
    let memory = 1 + (free / (3 << 30)) as usize;
    // A cold extra session costs more than many short texts. The 16-thread
    // Windows sweep also showed contention at 4 x 4 compared with 2 x 4.
    let auto = if rows < 192 || bytes < 128 * 1024 {
        1
    } else if cpus <= 16 {
        2
    } else {
        rows.div_ceil(32).min(bytes.div_ceil(32 * 1024))
    };
    requested
        .filter(|n| *n > 0)
        .unwrap_or(auto)
        .min(memory)
        .min(cpus / intra)
        .min(rows)
        .clamp(1, 32)
}

pub(crate) struct Pool {
    workers: Vec<Provider>,
    remote: Option<(String, remote::Target, Option<remote::Client>)>,
}

impl Pool {
    pub fn open(snapshot: &Snapshot) -> Result<Self> {
        Ok(Self {
            workers: vec![Provider::open(snapshot)?],
            remote: None,
        })
    }

    pub fn ssh(target: remote::Target, source: String) -> Self {
        Self {
            workers: vec![],
            remote: Some((source, target, None)),
        }
    }

    pub fn remote_source(&self) -> Option<&str> {
        self.remote.as_ref().map(|(source, _, _)| source.as_str())
    }

    pub fn prepare(&mut self, rows: usize, bytes: usize) -> Result<()> {
        if let Some((_, target, client)) = &mut self.remote {
            if client.is_none() {
                *client = Some(remote::Client::connect(target.clone())?);
            }
            return Ok(());
        }
        if self.backend() != "cpu" {
            return Ok(());
        }
        let count = target(
            work_budget::scan_threads(),
            work_budget::threads(),
            available_bytes().unwrap_or(0),
            rows,
            bytes,
            std::env::var("KB_E5_WORKERS")
                .ok()
                .and_then(|n| n.parse().ok()),
        );
        if count <= self.workers.len() {
            return Ok(());
        }
        let first = self.workers[0]
            .local
            .as_ref()
            .context("missing CPU provider")?
            .lock()
            .map_err(|_| anyhow::anyhow!("model session unavailable"))?;
        // Bound simultaneous model initialization, which temporarily needs extra memory.
        let mut extra = Vec::new();
        for block in (self.workers.len()..count).collect::<Vec<_>>().chunks(4) {
            std::thread::scope(|scope| -> Result<()> {
                let jobs = block
                    .iter()
                    .map(|_| scope.spawn(|| first.sibling()))
                    .collect::<Vec<_>>();
                for job in jobs {
                    let encoder = job
                        .join()
                        .map_err(|_| anyhow::anyhow!("E5 session init failed"))??;
                    extra.push(Provider {
                        local: Some(Arc::new(Mutex::new(encoder))),
                    });
                }
                Ok(())
            })?;
        }
        drop(first);
        self.workers.extend(extra);
        Ok(())
    }

    pub fn len(&self) -> usize {
        if let Some((_, _, Some(c))) = &self.remote {
            c.workers
        } else {
            self.workers.len()
        }
    }
    pub fn batch_size(&self) -> usize {
        if self.remote.is_some() {
            512
        } else {
            128.max(32 * self.len())
        }
    }
    pub fn backend(&self) -> String {
        if self.remote.is_some() {
            "ssh-e5".into()
        } else {
            self.workers[0].backend()
        }
    }

    pub fn passages(&mut self, texts: &[&str]) -> Result<Vec<Vec<f32>>> {
        if let Some((_, _, client)) = &mut self.remote {
            return client
                .as_mut()
                .context("E5 worker not connected")?
                .passages(texts);
        }
        if self.len() == 1 || texts.len() < 2 {
            return self.workers[0].passages(texts);
        }
        let chunk = texts.len().div_ceil(self.len());
        std::thread::scope(|scope| {
            let jobs = self
                .workers
                .iter_mut()
                .zip(texts.chunks(chunk))
                .map(|(provider, part)| scope.spawn(move || provider.passages(part)))
                .collect::<Vec<_>>();
            let mut output = Vec::with_capacity(texts.len());
            for job in jobs {
                output.extend(
                    job.join()
                        .map_err(|_| anyhow::anyhow!("E5 worker failed"))??,
                );
            }
            Ok(output)
        })
    }

    pub fn take_stats(&mut self) -> Stats {
        if let Some((_, _, Some(client))) = &mut self.remote {
            return std::mem::take(&mut client.stats);
        }
        let mut total = Stats::default();
        for worker in &self.workers {
            total.merge(worker.take_stats());
        }
        total
    }
}

#[test]
fn cpu_pool_limits() {
    let free = 128 << 30;
    assert_eq!(target(16, 4, free, 384, 512 << 10, None), 2);
    assert_eq!(target(16, 4, free, 512, 48 << 10, None), 1);
    assert_eq!(target(96, 4, free, 2048, 2 << 20, None), 24);
    assert_eq!(target(128, 4, free, 2048, 2 << 20, None), 32);
    assert_eq!(target(128, 4, 0, 2048, 2 << 20, Some(32)), 1);
    assert_eq!(target(16, 4, free, 20, 1 << 20, None), 1);
    assert_eq!(target(16, 4, free, 512, 1 << 20, Some(2)), 2);
    assert_eq!(target(16, 4, free, 512, 1 << 20, Some(1)), 1);
}
