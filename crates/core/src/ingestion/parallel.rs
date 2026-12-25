//! Bounded file workers. Workers never publish, retain prior IDs, update global
//! counters, or invoke progress callbacks. The caller consumes in inventory order.
use super::{ScanReport, SourceFile};
use anyhow::{Context, Result};
use std::{
    collections::VecDeque,
    sync::{Arc, Mutex, mpsc},
    thread,
};

const IN_FLIGHT_BYTES: u64 = 16 * 1024 * 1024;

// Each reader uses one 64 KiB hashing buffer. Charge larger formats extra
// to avoid starting dozens of long reads before a preceding error is seen.
pub(super) fn read_weight(path: &std::path::PathBuf) -> u64 {
    if crate::media::format(path).is_some() {
        IN_FLIGHT_BYTES / 4
    } else if super::is_document_container(path) {
        IN_FLIGHT_BYTES / 16
    } else {
        64 * 1024
    }
}

// The byte budget covers input in flight, not parser heaps. Keep big files,
// unmeasured reuse, PDFium, external processes and checkpoints on the caller.
// Compressed Office containers expand significantly, so allow at most two.
pub(super) fn parse_weight(file: &SourceFile) -> u64 {
    let Some(size) = file.size.filter(|&n| n <= 2 * 1024 * 1024) else {
        return 0;
    };
    if crate::media::format(&file.path).is_some() {
        return 0;
    }
    let ext = file
        .path
        .extension()
        .unwrap_or_default()
        .to_string_lossy()
        .to_ascii_lowercase();
    match ext.as_str() {
        "pdf" => 0,
        "docx" | "xlsx" | "pptx" => IN_FLIGHT_BYTES / 2,
        "json" | "jsonl" | "ipynb" | "csv" | "tsv" => size.max(IN_FLIGHT_BYTES / 8),
        _ => size.max(1),
    }
}

// Only counters produced by isolated parsers. Apply diagnostic caps globally,
// including earlier directory and read errors.
pub(super) fn merge(report: &mut ScanReport, local: ScanReport) {
    report.added += local.added;
    report.updated += local.updated;
    report.unchanged += local.unchanged;
    report.moved += local.moved;
    report.invalid_text += local.invalid_text;
    report.unsupported += local.unsupported;
    report.excluded += local.excluded;
    report.office_files += local.office_files;
    report.office_failed += local.office_failed;
    report.failed_paths += local.failed_paths;
    let available = 1000usize.saturating_sub(report.failures.len());
    report
        .failures
        .extend(local.failures.into_iter().take(available));
    let available = 20usize.saturating_sub(report.warnings.len());
    report
        .warnings
        .extend(local.warnings.into_iter().take(available));
}

type Job<T, O> = (T, mpsc::Sender<(T, Result<O>)>);

/// A zero weight drains the pipeline and lets the caller process that item
/// inline. Limit both queued input and completed results waiting on an earlier
/// item. Returning an error drops reply receivers and shuts down the workers.
pub(super) fn ordered<T: Send, O: Send>(
    items: Vec<T>,
    workers: usize,
    weight: impl Fn(&T) -> u64,
    prepare: impl Fn(&T) -> Result<O> + Sync,
    mut accept: impl FnMut(usize, T, Option<O>) -> Result<()>,
) -> Result<()> {
    let workers = workers.min(items.len());
    if workers < 2 || !items.iter().any(|item| weight(item) != 0) {
        for (index, item) in items.into_iter().enumerate() {
            accept(index, item, None)?;
        }
        return Ok(());
    }
    let prepare = &prepare;
    thread::scope(move |scope| {
        let (send, receive) = mpsc::channel::<Job<T, O>>();
        let receive = Arc::new(Mutex::new(receive));
        for _ in 0..workers {
            let queue = receive.clone();
            thread::Builder::new()
                .name("kb-scan".into())
                .spawn_scoped(scope, move || {
                    loop {
                        let next = queue.lock().expect("scan queue poisoned").recv();
                        let Ok((item, reply)) = next else { break };
                        let output = prepare(&item);
                        if reply.send((item, output)).is_err() {
                            break;
                        }
                    }
                })?;
        }
        drop(receive);
        let mut pending = VecDeque::new();
        let mut bytes = 0;
        let mut input = items
            .into_iter()
            .enumerate()
            .map(|(i, item)| {
                let size = weight(&item);
                (i, item, size)
            })
            .peekable();
        loop {
            while pending.len() < 2 * workers
                && let Some(&(_, _, size)) = input.peek()
                && size > 0
                && bytes + size <= IN_FLIGHT_BYTES
            {
                let (index, item, _) = input.next().unwrap();
                let (reply, ready) = mpsc::channel();
                send.send((item, reply))
                    .map_err(|_| anyhow::anyhow!("scan workers stopped"))?;
                pending.push_back((index, size, ready));
                bytes += size;
            }
            if let Some((index, size, ready)) = pending.pop_front() {
                let (item, result) = ready.recv().context("scan worker stopped")?;
                accept(index, item, Some(result?))?;
                bytes -= size;
            } else if let Some((index, item, _)) = input.next() {
                accept(index, item, None)?;
            } else {
                return Ok(());
            }
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ingestion::{ScanOptions, canonical, scan_using};
    use std::{fs, sync::Barrier};

    #[test]
    fn ordered_workers_barrier_and_errors() -> Result<()> {
        let barrier = Barrier::new(2);
        let mut accepted = vec![];
        let error = ordered(
            (0..20).collect(),
            2,
            |&i| if i == 2 { 0 } else { IN_FLIGHT_BYTES / 2 },
            |&i| {
                if i < 2 {
                    barrier.wait();
                }
                assert_ne!(i, 2);
                anyhow::ensure!(i < 4, "item {i}");
                Ok(i * 2)
            },
            |i, item, value| {
                assert_eq!(item, i);
                assert_eq!(value, (i != 2).then_some(i * 2));
                accepted.push(item);
                Ok(())
            },
        )
        .unwrap_err();
        assert_eq!(error.to_string(), "item 4");
        assert_eq!(accepted, [0, 1, 2, 3]);
        Ok(())
    }

    #[test]
    fn serial_parallel_reconcile_identically() -> Result<()> {
        let tmp = tempfile::tempdir()?;
        let root = canonical(tmp.path())?;
        let options = ScanOptions::default();
        for i in 0..32 {
            fs::write(
                root.join(format!("step{i}.md")),
                format!("# Step {i}\nControl {i}"),
            )?;
        }
        fs::write(root.join("pricing.csv"), "item,price\nnew,12\n")?;
        fs::write(root.join("policy.py"), "def approve():\n    return True\n")?;
        fs::write(root.join("report.docx"), b"broken")?;
        fs::write(root.join("secrets.json"), "excluded")?;
        for i in 0..24 {
            fs::write(root.join(format!("image{i}.txt")), b"GIF89a")?;
        }
        let (prior, initial) = scan_using(&root, "src", &[], &options, 4)?;
        assert_eq!(initial.added, 34);
        assert_eq!(initial.office_failed, 1);
        assert_eq!(initial.warnings.len(), 20);
        fs::rename(root.join("step0.md"), root.join("new.md"))?;
        fs::write(root.join("step1.md"), "changed")?;
        fs::remove_file(root.join("step2.md"))?;
        let serial = scan_using(&root, "src", &prior, &options, 1)?;
        let parallel = scan_using(&root, "src", &prior, &options, 8)?;
        assert_eq!(serial.1.moved, 1);
        assert_eq!(serial.1.deleted, 1);
        assert_eq!(serial.1.updated, 1);
        assert_eq!(
            serde_json::to_value(serial)?,
            serde_json::to_value(parallel)?
        );
        for workers in [1, 8] {
            let tiny = ScanOptions {
                max_total_bytes: 1,
                ..ScanOptions::default()
            };
            assert!(
                scan_using(&root, "src", &[], &tiny, workers)
                    .unwrap_err()
                    .to_string()
                    .contains("byte budget")
            );
            let tiny = ScanOptions {
                workspace_remaining: Some((1, 1)),
                ..ScanOptions::default()
            };
            assert!(
                scan_using(&root, "src", &[], &tiny, workers)
                    .unwrap_err()
                    .to_string()
                    .contains("object budget")
            );
        }
        Ok(())
    }
}
