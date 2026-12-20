//! PDFium document lifetime, per-page extraction and optional OCR.
use super::parse_file;
use crate::model::{FileRecord, id};
use anyhow::{Context, Result, ensure};
use std::path::PathBuf;

#[allow(clippy::too_many_arguments)]
pub(super) fn parse_pdf(
    file_id: &str,
    source_id: &str,
    path: &str,
    relative: &str,
    digest: &str,
    version: i64,
    bytes: &[u8],
    ocr: Option<&crate::office::Ocr>,
) -> Result<(FileRecord, usize, usize)> {
    ensure!(bytes.starts_with(b"%PDF-"), "invalid PDF header");
    use pdfium_render::prelude::*;
    // Serialize initialization/document lifetimes as well as native calls.
    // The pinned library has no V8/JavaScript or XFA support.
    let guard = pdf_engine()?;
    let pdfium = guard.as_ref().context("PDF engine initialization failed")?;
    let doc = pdfium
        .load_pdf_from_byte_slice(bytes, None)
        .context("open PDF (password-protected or damaged PDFs are unsupported)")?;
    ensure!(
        matches!(
            doc.permissions().security_handler_revision()?,
            PdfSecurityHandlerRevision::Unprotected
        ),
        "encrypted PDF is unsupported; no password was requested"
    );
    let page_count = doc.pages().len() as usize;
    ensure!(
        page_count > 0 && page_count <= 500,
        "PDF page budget exceeded (1..500)"
    );
    let mut record = parse_file(
        file_id,
        source_id,
        path,
        relative,
        digest,
        version,
        "pdfium-7881-text-v2",
        "",
        &[],
    )?;
    let mut total = 0;
    let mut empty = 0;
    let mut ocr_pages = 0;
    for index in 0..page_count {
        let page = index + 1;
        let pdf_page = doc
            .pages()
            .get(index as i32)
            .with_context(|| format!("load PDF page {page}"))?;
        let page_text = pdf_page
            .text()
            .with_context(|| format!("extract PDF page {page}"))?;
        ensure!(
            (0..=128 * 1024).contains(&page_text.len()),
            "PDF page character budget exceeded"
        );
        // Text coordinates are in PDF user space. page_size() swaps axes
        // after rotation and assumes a zero origin, clipping landscape slides.
        // Keep the visible crop/media intersection, including its offset.
        let bounds = pdf_page
            .boundaries()
            .bounding()
            .context("PDF visible area")?;
        let mut text = page_text.inside_rect(bounds.bounds);
        let mut recognized = false;
        if let Some(ocr) = ocr.filter(|_| text.trim().is_empty() && ocr_pages < 32) {
            ocr_pages += 1;
            text = ocr
                .page(&pdf_page)
                .with_context(|| format!("OCR failed on page {page}"))?;
            recognized = true;
        }
        ensure!(text.len() <= 256 * 1024, "PDF page text exceeds 256 KiB");
        total += text.len();
        ensure!(total <= 8 * 1024 * 1024, "PDF extracted text exceeds 8 MiB");
        if text.trim().is_empty() {
            empty += 1;
            continue;
        }
        let page_record = parse_file(
            file_id,
            source_id,
            path,
            relative,
            digest,
            version,
            "pdfium-7881-text-v2",
            &text,
            &[],
        )?;
        for mut object in page_record.objects.into_iter().skip(2) {
            object.id = id("pdf-chunk", &[file_id, &page.to_string(), &object.id]);
            object.source.page = Some(page);
            object.source.offset_basis = if recognized {
                "tesseract-page-utf8-v1"
            } else {
                "pdfium-7881-page-utf8-v1"
            }
            .into();
            record.objects.push(object);
        }
        ensure!(
            record.objects.len() <= 2_000,
            "PDF exceeds 2000-object budget"
        );
    }
    record.objects[0].source.start_line = 0;
    record.objects[0].source.end_line = 0;
    record.objects[1].source.start_line = 0;
    record.objects[1].source.end_line = 0;
    for object in record.objects.iter_mut().take(2) {
        object.source.offset_basis = "pdf-container".into();
    }
    Ok((record, page_count, empty))
}

fn pdfium_path() -> Result<PathBuf> {
    Ok(std::env::current_exe()?
        .parent()
        .context("executable directory missing")?
        .join(if cfg!(target_os = "linux") {
            "libpdfium.so"
        } else {
            "pdfium.dll"
        }))
}

pub(super) fn pdf_engine()
-> Result<std::sync::MutexGuard<'static, Option<pdfium_render::prelude::Pdfium>>> {
    use pdfium_render::prelude::Pdfium;
    static ENGINE: std::sync::Mutex<Option<Pdfium>> = std::sync::Mutex::new(None);
    let mut guard = ENGINE
        .lock()
        .map_err(|_| anyhow::anyhow!("PDF parser lock poisoned; restart the process"))?;
    if guard.is_none() {
        let bindings = Pdfium::bind_to_library(pdfium_path()?)
            .context("PDFium runtime missing/incompatible; run scripts/setup-pdfium.ps1 then scripts/build.ps1")?;
        *guard = Some(Pdfium::new(bindings));
    }
    Ok(guard)
}
