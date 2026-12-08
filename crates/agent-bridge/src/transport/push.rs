use super::Client;
use crate::snapshots::{CHUNK, MAX_BINARY, binary_ext, hash, valid_path};
use anyhow::{Context, Result, ensure};
use base64::{Engine as _, engine::general_purpose::STANDARD};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{fs, io::Read, path::Path};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    op: String,
    path: String,
}

fn plain(path: &Path) -> Result<fs::Metadata> {
    let meta = fs::symlink_metadata(path)?;
    ensure!(!meta.is_symlink(), "linked source paths are excluded");
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        ensure!(
            meta.file_attributes() & 0x400 == 0,
            "source reparse points are excluded"
        );
    }
    Ok(meta)
}
pub(super) async fn entries(
    client: &Client,
    source: &str,
    key: &str,
    root: &Path,
    manifest: &Path,
) -> Result<Vec<Value>> {
    ensure!(plain(root)?.is_dir(), "source root must be a directory");
    let root = root.canonicalize()?;
    let mut buf = Vec::new();
    fs::File::open(manifest)?
        .take(16_385)
        .read_to_end(&mut buf)?;
    ensure!(buf.len() <= 16_384, "source manifest too large");
    let items: Vec<Input> = serde_json::from_slice(&buf)?;
    ensure!(
        (1..=8).contains(&items.len()),
        "a source delta accepts 1..8 entries"
    );
    let mut out = Vec::new();
    let mut budget = 24 * 1024;
    for i in items {
        ensure!(valid_path(&i.path), "invalid relative source path");
        let mut entry = json!({"op":i.op,"path":i.path});
        match i.op.as_str() {
            "delete" => {}
            "put" => {
                let mut absolute = root.clone();
                for component in i.path.split('/') {
                    absolute.push(component);
                    plain(&absolute)?;
                }
                ensure!(
                    absolute.canonicalize()?.starts_with(&root) && absolute.is_file(),
                    "file must be inside source root"
                );
                if binary_ext(&i.path).is_some() {
                    buf.clear();
                    fs::File::open(&absolute)?
                        .take(MAX_BINARY as u64 + 1)
                        .read_to_end(&mut buf)?;
                    ensure!(
                        !buf.is_empty() && buf.len() <= MAX_BINARY,
                        "binary file must contain 1..32 MiB"
                    );
                    let sha = hash(&buf);
                    let upload = hash(&serde_json::to_vec(&json!([key, source, i.path, sha]))?);
                    let mut offset = 0;
                    while offset < buf.len() {
                        let end = (offset + CHUNK).min(buf.len());
                        let reply=client.call("push_binary_chunk",&json!({"source_id":source,"upload":upload,
                          "offset":offset,"total":buf.len(),"sha256":sha,"data":STANDARD.encode(&buf[offset..end])})).await?;
                        let next = reply["next_offset"]
                            .as_u64()
                            .context("invalid chunk acknowledgement")?
                            as usize;
                        ensure!(
                            next >= end
                                && next <= buf.len()
                                && (next == buf.len() || next.is_multiple_of(CHUNK)),
                            "invalid chunk acknowledgement"
                        );
                        offset = next;
                    }
                    out.push(json!({"op":"binary","path":i.path,"upload":upload,"sha256":sha}));
                    continue;
                }
                buf.clear();
                fs::File::open(&absolute)?
                    .take(budget as u64 + 1)
                    .read_to_end(&mut buf)?;
                ensure!(buf.len() <= budget, "source delta exceeds 24 KiB");
                budget -= buf.len();
                entry["sha256"] = json!(hash(&buf));
                entry["text"] =
                    json!(std::str::from_utf8(&buf).context("push accepts UTF-8 text")?);
            }
            _ => anyhow::bail!("source entry must be put or delete"),
        }
        out.push(entry);
    }
    Ok(out)
}
