//! Conservative accelerator for a single ASCII lexical token. A filter is built
//! from the actual FTS vocabulary, not a second approximation of its tokenizer.
use super::*;
use sha2::{Digest, Sha256};
const SIZE: usize = 32 * 1024;

fn positions(token: &str) -> [usize; 4] {
    let digest = Sha256::digest(token.as_bytes());
    std::array::from_fn(|i| {
        let j = i * 3;
        ((usize::from(digest[j]) << 16)
            | (usize::from(digest[j + 1]) << 8)
            | usize::from(digest[j + 2]))
            % (SIZE * 8)
    })
}
pub(super) fn build(generation: &Path) -> Result<Vec<u8>> {
    let db = Connection::open_with_flags(
        generation.join(crate::lexical::INDEX),
        OpenFlags::SQLITE_OPEN_READ_ONLY,
    )?;
    db.execute_batch("CREATE VIRTUAL TABLE temp.words USING fts5vocab(main,chunks,row)")?;
    let mut q = db.prepare("SELECT term FROM words")?;
    let mut bits = vec![0u8; SIZE];
    for word in q.query_map([], |r| r.get::<_, String>(0))? {
        for bit in positions(&word?) {
            bits[bit / 8] |= 1 << (bit % 8);
        }
    }
    let digest = Sha256::digest(&bits);
    bits.extend_from_slice(&digest);
    Ok(bits)
}

pub(crate) fn prune(
    ws: &Workspace,
    scope: Option<&str>,
    query: &str,
    leaves: &mut Vec<PathBuf>,
) -> Result<()> {
    let token = query.trim().to_ascii_lowercase();
    if leaves.len() < 2
        || token.is_empty()
        || !token
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_')
    {
        return Ok(());
    }
    let required = positions(&token);
    let mut excluded = BTreeSet::new();
    for entry in registrations(ws, scope)?.into_iter().filter(|e| e.enabled) {
        let Some(db) = plan_db(&entry.directory, false)? else {
            continue;
        };
        if !db.table_exists(None, "keyword_filters")? {
            continue;
        }
        let mut q=db.prepare("SELECT p.id, f.bits FROM partitions p JOIN keyword_filters f ON p.id=f.part AND f.generation=p.generation WHERE p.pending=0")?;
        let mut rows = q.query([])?;
        while let Some(row) = rows.next()? {
            let bits: Vec<u8> = row.get(1)?;
            if bits.len() != SIZE + 32 || Sha256::digest(&bits[..SIZE])[..] != bits[SIZE..] {
                continue;
            }
            if required
                .iter()
                .any(|&bit| bits[bit / 8] & (1 << (bit % 8)) == 0)
            {
                excluded.insert(partition(&entry.directory, row.get(0)?));
            }
        }
    }
    let first = leaves[0].clone();
    leaves.retain(|path| !excluded.contains(path));
    // Keep one generation for an empty result's metadata and validation.
    if leaves.is_empty() {
        leaves.push(first);
    }
    Ok(())
}
