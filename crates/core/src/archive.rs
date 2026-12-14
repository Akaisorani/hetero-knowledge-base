//! A one-query, read-only snapshot. The parent process handles object storage
//! credentials. Only the expected digest crosses the request pipe, never a path.
use anyhow::{Result, ensure};
use std::{
    collections::HashSet,
    io::{Read, Write},
    sync::Mutex,
};

#[derive(Default)]
pub(crate) struct ArchiveReader(Mutex<HashSet<String>>);

impl ArchiveReader {
    pub fn verify(&self, hash: &str) -> Result<()> {
        ensure!(
            hash.len() == 64 && hash.bytes().all(|b| b.is_ascii_hexdigit()),
            "invalid original digest"
        );
        let mut seen = self
            .0
            .lock()
            .map_err(|_| anyhow::anyhow!("object reader unavailable"))?;
        if seen.contains(hash) {
            return Ok(());
        }
        // Serialize complete exchanges, including searches running on multiple threads.
        {
            let mut out = std::io::stdout().lock();
            writeln!(out, "KB-OBJECT/1 {hash}")?;
            out.flush()?;
        }
        let mut input = std::io::stdin().lock();
        let mut header = [0_u8; 8];
        input.read_exact(&mut header)?;
        let mut remaining = u64::from_le_bytes(header);
        let mut ctx = ring::digest::Context::new(&ring::digest::SHA256);
        let mut block = [0_u8; 65536];
        while remaining > 0 {
            let size = remaining.min(block.len() as u64) as usize;
            input.read_exact(&mut block[..size])?;
            ctx.update(&block[..size]);
            remaining -= size as u64;
        }
        use std::fmt::Write as _;
        let mut digest = String::with_capacity(64);
        for byte in ctx.finish().as_ref() {
            write!(digest, "{byte:02x}")?;
        }
        ensure!(digest == hash, "snapshot original digest mismatch");
        seen.insert(hash.into());
        Ok(())
    }

    pub fn source(&self, source: &crate::model::SourceRef) -> Result<()> {
        self.verify(&source.file_hash)?;
        if let Some((_, hash)) = source.visual.as_ref().and_then(|v| v.companion()) {
            self.verify(hash)?;
        }
        Ok(())
    }
}

// All leaves are staged by the same pinned snapshot reader. Never accept a
// caller-supplied path from an object manifest.
pub(crate) fn batch_root() -> Result<Option<(std::path::PathBuf, usize)>> {
    let Some(value) = std::env::var_os("HETEROKB_ARCHIVE_BATCH") else {
        return Ok(None);
    };
    let count = value.to_string_lossy().parse::<usize>()?;
    ensure!((2..=8).contains(&count), "invalid archive batch size");
    let root = std::env::var_os("HETEROKB_ARCHIVE_VIEW")
        .ok_or_else(|| anyhow::anyhow!("archive view required"))?;
    Ok(Some((
        crate::ingestion::canonical(std::path::Path::new(&root))?,
        count,
    )))
}

pub(crate) fn authorized(root: &std::path::Path, view: &std::path::Path) -> Result<bool> {
    if let Some((parent, n)) = batch_root()? {
        Ok((0..n).any(|i| root == parent.join(format!("leaf-{i}"))))
    } else {
        Ok(crate::ingestion::canonical(view)? == root)
    }
}
