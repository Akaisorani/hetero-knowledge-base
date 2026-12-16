//! Local, operator-provided background for the built-in Agent.
use std::{
    fs,
    io::{Read, Write},
    path::Path,
};

use anyhow::{Context, Result, ensure};

use crate::{ingestion::is_link, store::Workspace};

pub(crate) const FILE: &str = ".agent-domain-context.txt";
pub const MAX_BYTES: usize = 8192;

fn context_exists(file: &Path) -> Result<bool> {
    match fs::symlink_metadata(file) {
        Ok(meta) => {
            ensure!(
                meta.is_file() && !is_link(&meta),
                "invalid domain context file"
            );
            Ok(true)
        }
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(false),
        Err(error) => Err(error).context("check workspace domain context"),
    }
}

pub fn read(data: &Path) -> Result<Option<String>> {
    if !context_exists(&data.join(FILE))? {
        return Ok(None);
    }
    let workspace = Workspace::open_parent(data)?;
    read_root(&workspace.root)
}

pub(crate) fn read_root(root:&Path) -> Result<Option<String>> {
    let file = root.join(FILE);
    if !context_exists(&file)? {
        return Ok(None);
    }
    let input = match fs::File::open(file) {
        Ok(input) => input,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(error).context("open workspace domain context"),
    };
    let mut text = String::new();
    input
        .take(MAX_BYTES as u64 + 1)
        .read_to_string(&mut text)
        .context("cannot read UTF-8 domain context")?;
    ensure!(
        text.len() <= MAX_BYTES,
        "domain context exceeds {MAX_BYTES} UTF-8 bytes"
    );
    Ok((!text.trim().is_empty()).then_some(text))
}

pub fn save(data: &Path, text: &str) -> Result<()> {
    ensure!(
        text.len() <= MAX_BYTES,
        "domain context exceeds {MAX_BYTES} UTF-8 bytes"
    );
    let text = text.trim();
    if text.is_empty() && !context_exists(&data.join(FILE))? {
        return Ok(());
    }
    let workspace = Workspace::open(data, None, !text.is_empty())?;
    let _writer = workspace.lock()?;
    let destination = workspace.root.join(FILE);
    let exists = context_exists(&destination)?;
    if text.is_empty() {
        if exists {
            fs::remove_file(destination)?;
        }
    } else {
        let mut stage = tempfile::NamedTempFile::new_in(&workspace.root)?;
        stage.write_all(text.as_bytes())?;
        stage.as_file().sync_all()?;
        stage.persist(destination)?;
    }
    Ok(())
}
