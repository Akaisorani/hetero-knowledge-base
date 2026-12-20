use anyhow::{Context, Result, ensure};
use roxmltree::Document;
use std::{
    collections::BTreeMap,
    fs,
    io::{Cursor, Read, Write},
    path::{Path, PathBuf},
    process::{Command, Stdio},
    time::{Duration, Instant},
};

#[path="office_slide.rs"]
mod slide_parts;
const XML_LIMIT: usize = 4 * 1024 * 1024;
type Zip<'a> = zip::ZipArchive<Cursor<&'a [u8]>>;

fn xml(zip: &mut Zip<'_>, name: &str) -> Result<String> {
    let file = zip
        .by_name(name)
        .with_context(|| format!("read Office part {name}"))?;
    ensure!(
        file.size() <= XML_LIMIT as u64,
        "Office XML part exceeds 4 MiB"
    );
    let mut text = String::new();
    file.take(XML_LIMIT as u64 + 1).read_to_string(&mut text)?;
    ensure!(text.len() <= XML_LIMIT, "Office XML part exceeds 4 MiB");
    Ok(text)
}

fn document(text: &str) -> Result<Document<'_>> {
    Ok(Document::parse_with_options(
        text,
        roxmltree::ParsingOptions {
            allow_dtd: false,
            nodes_limit: 250_000,
            ..Default::default()
        },
    )?)
}

fn paragraphs(text: &str, outline: bool) -> Result<(String, Vec<(usize, u8)>)> {
    let doc = document(text)?;
    let mut out = String::new();
    let mut headings = Vec::new();
    for item in doc.descendants().filter(|node| node.is_element()) {
        if !outline && item.has_tag_name("tbl") {
            // Preserve cell boundaries including empty and merged placeholders.
            if !out.is_empty() && !out.ends_with('\n') {
                out.push('\n');
            }
            for row in item.children().filter(|n| n.has_tag_name("tr")) {
                out.push('|');
                for cell in row.children().filter(|n| n.has_tag_name("tc")) {
                    let value = cell
                        .descendants()
                        .filter(|n| n.has_tag_name("p"))
                        .map(|p| {
                            p.descendants()
                                .filter(|n| n.has_tag_name("t"))
                                .filter_map(|n| n.text())
                                .collect::<String>()
                        })
                        .collect::<Vec<_>>()
                        .join(" ");
                    out.push_str(&value.trim().replace('|', "\\|").replace(['\r', '\n'], " "));
                    out.push('|');
                }
                out.push('\n');
            }
            continue;
        }
        if !outline && item.ancestors().any(|n| n.has_tag_name("tbl")) {
            continue;
        }
        if !outline && item.has_tag_name("oMath"){
            out.push_str(&slide_parts::math(item,0));
            continue;
        }
        if !outline && item.ancestors().any(|n|n.has_tag_name("oMath")) {continue;}
        match item.tag_name().name() {
            "t" => {
                if let Some(text) = item.text() {
                    out.push_str(text);
                }
            }
            "tab" => out.push('\t'),
            "br" | "p" => {
                if !out.is_empty() && !out.ends_with('\n') {
                    out.push('\n');
                }
                if outline
                    && item.has_tag_name("p")
                    && let Some(props) = item.children().find(|node| node.has_tag_name("pPr"))
                {
                    let value = |name| {
                        props
                            .children()
                            .find(|node| node.has_tag_name(name))?
                            .attributes()
                            .find(|attribute| attribute.name() == "val")
                            .map(|attribute| attribute.value())
                    };
                    let level = value("outlineLvl")
                        .and_then(|value| value.parse::<u8>().ok())
                        .filter(|level| *level < 9)
                        .map(|level| level + 1)
                        .or_else(|| {
                            value("pStyle")?
                                .to_ascii_lowercase()
                                .strip_prefix("heading")?
                                .parse::<u8>()
                                .ok()
                        });
                    if let Some(level) = level.filter(|level| (1..=9).contains(level)) {
                        headings.push((out.len(), level));
                    }
                }
            }
            _ => {}
        }
    }
    ensure!(
        out.len() <= XML_LIMIT,
        "Office extracted text exceeds 4 MiB"
    );
    Ok((out, headings))
}

pub(super) fn docx(bytes: &[u8]) -> Result<(String, Vec<(usize, u8)>)> {
    let mut zip = zip::ZipArchive::new(Cursor::new(bytes))?;
    ensure!(zip.len() <= 4096, "Office package exceeds part budget");
    paragraphs(&xml(&mut zip, "word/document.xml")?, true)
}

fn slides(bytes: &[u8], requested: Option<usize>) -> Result<Vec<(String, Vec<String>)>> {
    let mut zip = zip::ZipArchive::new(Cursor::new(bytes))?;
    ensure!(zip.len() <= 4096, "Office package exceeds part budget");
    let rels = xml(&mut zip, "ppt/_rels/presentation.xml.rels")?;
    let rels = document(&rels)?;
    let mut targets = BTreeMap::new();
    for rel in rels
        .descendants()
        .filter(|n| n.has_tag_name("Relationship"))
    {
        let (Some(id), Some(target)) = (rel.attribute("Id"), rel.attribute("Target")) else {
            continue;
        };
        let target = target.strip_prefix("/ppt/").unwrap_or(target);
        let Some(number) = target
            .strip_prefix("slides/slide")
            .and_then(|s| s.strip_suffix(".xml"))
        else {
            continue;
        };
        if rel.attribute("TargetMode") != Some("External")
            && !number.is_empty()
            && number.bytes().all(|b| b.is_ascii_digit())
        {
            ensure!(
                targets.insert(id, target).is_none(),
                "duplicate Office slide relationship"
            );
        }
    }
    let order = xml(&mut zip, "ppt/presentation.xml")?;
    let order = document(&order)?;
    let mut slides = Vec::new();
    let mut total = 0;
    // Office 2010 section extensions also contain sldId lists. Their
    // numeric ids are references, not entries in the slide order.
    let root = order.root_element();
    let ns = root.tag_name().namespace();
    let list = root
        .children()
        .find(|n| n.has_tag_name("sldIdLst") && n.tag_name().namespace() == ns)
        .context("missing presentation slide list")?;
    for slide in list
        .children()
        .filter(|n| n.has_tag_name("sldId") && n.tag_name().namespace() == ns)
    {
        ensure!(slides.len() < 500, "presentation exceeds 500 slides");
        let id = slide
            .attributes()
            .find(|attr| {
                attr.name() == "id"
                    && attr
                        .namespace()
                        .is_some_and(|ns| ns.ends_with("/relationships"))
            })
            .context("slide relationship is missing")?
            .value();
        let path = targets
            .get(id)
            .context("slide relationship is unavailable")?;
        if requested.is_some_and(|page| page != slides.len() + 1) {
            slides.push((String::new(), vec![]));
            continue;
        }
        let raw = xml(&mut zip, &format!("ppt/{path}"))?;
        let (mut text, _) = paragraphs(&raw, false)?;
        let mut images = Vec::new();
        if raw.contains("blip") || raw.contains("chart") {
            let relfile = format!("ppt/slides/_rels/{}.rels", &path["slides/".len()..]);
            if let Ok(rels) = xml(&mut zip, &relfile) {
                let links = document(&rels)?;
                if raw.contains("chart") { slide_parts::charts(&mut zip,&document(&raw)?,&links,&mut text); }
                let map = links
                    .descendants()
                    .filter(|n| {
                        n.has_tag_name("Relationship")
                            && n.attribute("Type").is_some_and(|t| t.ends_with("/image"))
                            && n.attribute("TargetMode") != Some("External")
                    })
                    .filter_map(|n| {
                        let target = n.attribute("Target")?;
                        let name = target
                            .strip_prefix("../media/")
                            .or_else(|| target.strip_prefix("/ppt/media/"))?;
                        if name.contains(['/', '\\']) || name.starts_with('.') {
                            return None;
                        }
                        Some((n.attribute("Id")?, format!("ppt/media/{name}")))
                    })
                    .collect::<BTreeMap<_, _>>();
                for node in document(&raw)?
                    .descendants()
                    .filter(|n| n.has_tag_name("blip"))
                {
                    if let Some(key) = node.attributes().find(|a| a.name() == "embed")
                        && let Some(path) = map.get(key.value())
                        && !images.contains(path)
                    {
                        images.push(path.clone());
                    }
                    if images.len() == 32 {
                        break;
                    }
                }
            }
        }
        if !images.is_empty() {
            text.push_str(&format!("\n[嵌入图片 × {}]", images.len()));
        }
        total += text.len();
        ensure!(total <= 8 * 1024 * 1024, "slide text budget exceeded");
        slides.push((text, images));
    }
    ensure!(!slides.is_empty(), "no slides in presentation");
    Ok(slides)
}

pub(super) struct Ocr {
    command: PathBuf,
    language: String,
}

impl Ocr {
    pub fn configured() -> Result<Option<Self>> {
        let Some(path) = std::env::var_os("KB_OCR_TESSERACT") else {
            return Ok(None);
        };
        let command = PathBuf::from(path);
        ensure!(
            command.is_absolute() && command.is_file(),
            "KB_OCR_TESSERACT must name a local executable"
        );
        let language = std::env::var("KB_OCR_LANG").unwrap_or_else(|_| "eng".into());
        ensure!(
            !language.is_empty()
                && language.len() <= 64
                && language
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'+')),
            "invalid KB_OCR_LANG"
        );
        Ok(Some(Self { command, language }))
    }

    pub fn profile(&self) -> String {
        format!("pdfium-7881-ocr-v1:{}", self.language)
    }

    pub fn image(&self, jpg: &[u8]) -> Result<String> {
        let dir = tempfile::tempdir()?;
        let input = dir.path().join("frame.jpg");
        fs::write(&input, jpg)?;
        recognize(
            &self.command,
            &self.language,
            &input,
            &dir.path().join("text"),
        )
    }

    pub fn page(&self, page: &pdfium_render::prelude::PdfPage<'_>) -> Result<String> {
        use pdfium_render::prelude::PdfRenderConfig;
        let rendered = page.render_with_config(
            &PdfRenderConfig::new()
                .set_target_width(1800)
                .set_maximum_width(1800)
                .set_maximum_height(2400),
        )?;
        let (width, height) = (
            usize::try_from(rendered.width())?,
            usize::try_from(rendered.height())?,
        );
        ensure!(
            (1..=1800).contains(&width) && (1..=2400).contains(&height),
            "OCR render exceeds pixel budget"
        );
        let raster = rendered.as_rgba_bytes();
        ensure!(
            raster.len() == width * height * 4,
            "invalid OCR bitmap stride"
        );
        let dir = tempfile::tempdir()?;
        let input = dir.path().join("page.pgm");
        let output = dir.path().join("text");
        let mut image = fs::File::create(&input)?;
        write!(image, "P5\n{width} {height}\n255\n")?;
        let mut gray = vec![0; width];
        for row in raster.chunks_exact(width * 4) {
            for (pixel, value) in row.chunks_exact(4).zip(&mut gray) {
                let brightness = (77 * u16::from(pixel[0])
                    + 150 * u16::from(pixel[1])
                    + 29 * u16::from(pixel[2]))
                    >> 8;
                *value = brightness as u8;
            }
            image.write_all(&gray)?;
        }
        drop(image);
        recognize(&self.command, &self.language, &input, &output)
    }
}

fn recognize(command: &Path, language: &str, input: &Path, output: &Path) -> Result<String> {
    let mut executable = Command::new(command);
    executable
        .arg(input)
        .arg(output)
        .args(["-l", language, "--psm", "3"])
        .env("OMP_THREAD_LIMIT", "1")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        executable.creation_flags(0x08000000);
    }
    let mut child = executable.spawn().context("start Tesseract")?;
    let deadline = Instant::now() + Duration::from_secs(12);
    let text_path = output.with_extension("txt");
    loop {
        if let Some(status) = child.try_wait()? {
            ensure!(
                status.success(),
                "Tesseract failed; verify the requested language pack"
            );
            let mut text = String::new();
            fs::File::open(text_path)?
                .take(256 * 1024 + 1)
                .read_to_string(&mut text)?;
            ensure!(text.len() <= 256 * 1024, "OCR output exceeds 256 KiB");
            return Ok(text);
        }
        if Instant::now() >= deadline || text_path.metadata().is_ok_and(|m| m.len() > 256 * 1024) {
            let _ = child.kill();
            let _ = child.wait();
            anyhow::bail!("OCR time or output budget exceeded");
        }
        std::thread::sleep(Duration::from_millis(30));
    }
}

#[cfg(test)]
mod structure_tests {
    use super::paragraphs;

    #[test]
    fn word_outline_preserves_decoded_paragraph_offsets() {
        let xml = r#"<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>
          <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>总标题</w:t></w:r></w:p>
          <w:p><w:r><w:t>Original description.</w:t></w:r></w:p>
          <w:p><w:pPr><w:outlineLvl w:val="1"/></w:pPr><w:r><w:t>Approval</w:t></w:r></w:p>
          <w:p><w:r><w:t>Review the signed index.</w:t></w:r></w:p>
        </w:body></w:document>"#;
        let (text, headings) = paragraphs(xml, true).unwrap();
        assert_eq!(
            text,
            "总标题\nOriginal description.\nApproval\nReview the signed index."
        );
        assert_eq!(headings, vec![(0, 1), (text.find("Approval").unwrap(), 2)]);
    }
}

/// Read saved cells only. Never run macros, formulas, links or notebook code.
pub(super) fn xlsx(bytes: &[u8]) -> Result<Vec<crate::tables::Table>> {
    let mut zip = zip::ZipArchive::new(Cursor::new(bytes))?;
    ensure!(zip.len() <= 4096, "too many workbook parts");
    let workbook = xml(&mut zip, "xl/workbook.xml")?;
    let links = xml(&mut zip, "xl/_rels/workbook.xml.rels")?;
    let links = document(&links)?;
    let mut targets = BTreeMap::new();
    for rel in links
        .descendants()
        .filter(|n| n.has_tag_name("Relationship"))
    {
        if rel
            .attribute("TargetMode")
            .is_some_and(|mode| mode != "Internal")
        {
            continue;
        }
        if let Some((id, target)) = rel.attribute("Id").zip(rel.attribute("Target")) {
            ensure!(
                targets.insert(id, target).is_none(),
                "duplicate workbook relationship"
            );
        }
    }
    let runs = |node: roxmltree::Node<'_, '_>| {
        node.descendants()
            .filter(|n| n.has_tag_name("t"))
            .filter_map(|n| n.text())
            .collect::<String>()
    };
    let mut strings = Vec::new();
    if zip.file_names().any(|name| name == "xl/sharedStrings.xml") {
        let shared = xml(&mut zip, "xl/sharedStrings.xml")?;
        strings.extend(
            document(&shared)?
                .descendants()
                .filter(|n| n.has_tag_name("si"))
                .map(runs),
        );
    }
    let mut out = Vec::new();
    let epoch_1904 = document(&workbook)?.descendants().any(|n| n.has_tag_name("workbookPr")
        && matches!(n.attribute("date1904"), Some("true" | "1")));
    let mut dates = Vec::new();
    if zip.file_names().any(|n| n=="xl/styles.xml") {
        let styles = xml(&mut zip,"xl/styles.xml")?;
        let doc = document(&styles)?;
        let custom = doc.descendants().filter(|n|n.has_tag_name("numFmt"))
            .filter_map(|n|Some((n.attribute("numFmtId")?,n.attribute("formatCode")?.to_ascii_lowercase())))
            .collect::<BTreeMap<_,_>>();
        if let Some(formats)=doc.descendants().find(|n|n.has_tag_name("cellXfs")){
            for xf in formats.children().filter(|n|n.has_tag_name("xf")){
                let id=xf.attribute("numFmtId").unwrap_or("");
                dates.push(matches!(id,"14"|"15"|"16"|"17"|"22") ||
                    custom.get(id).is_some_and(|f| f.contains('y') && f.contains('d') && f.contains('m')));
            }
        }
    }
    let mut allocated=0usize;
    let mut total = 0;
    for (idx, sheet) in document(&workbook)?
        .descendants()
        .filter(|n| n.has_tag_name("sheet"))
        .enumerate()
    {
        ensure!(idx < 128, "too many worksheets");
        if sheet.attribute("state").is_some_and(|s| s != "visible") {
            continue;
        }
        let name = sheet.attribute("name").context("missing sheet name")?;
        ensure!(name.len() <= 256, "oversized sheet name");
        let id = sheet
            .attributes()
            .find(|a| a.name() == "id")
            .context("missing sheet id")?
            .value();
        let target = *targets.get(id).context("missing internal worksheet")?;
        let path = target.strip_prefix("/xl/").unwrap_or(target);
        ensure!(
            path.starts_with("worksheets/") && !path.contains("..") && !path.contains('\\'),
            "invalid worksheet path"
        );
        let mut data = String::new();
        let sheet_file=zip.by_name(&format!("xl/{path}"))?;
        ensure!(sheet_file.size() <= (XML_LIMIT*4) as u64,"worksheet exceeds 16 MiB");
        sheet_file.take((XML_LIMIT*4+1) as u64).read_to_string(&mut data)?;
        ensure!(data.len()<=XML_LIMIT*4,"worksheet exceeds 16 MiB");
        total += data.len();
        ensure!(total <= XML_LIMIT * 8, "workbook XML exceeds 32 MiB");
        let mut rows = Vec::new();
        let xml_rows = Document::parse_with_options(&data,roxmltree::ParsingOptions{
            allow_dtd:false,nodes_limit:1_200_000,..Default::default()
        })?;
        for row in xml_rows
            .descendants()
            .filter(|n| n.has_tag_name("row"))
        {
            if matches!(row.attribute("hidden"), Some("1" | "true")) {
                continue;
            }
            let mut cells=Vec::new();
            let mut line=0usize;
            for cell in row.children().filter(|n| n.has_tag_name("c")) {
                let addr = cell.attribute("r").context("missing cell address")?;
                let col = addr.trim_end_matches(|c: char| c.is_ascii_digit());
                ensure!(
                    !col.is_empty()
                        && col.len() <= 3
                        && col.bytes().all(|c| c.is_ascii_uppercase())
                        && addr[col.len()..].parse::<u32>().is_ok(),
                    "invalid cell address"
                );
                let raw = cell
                    .children()
                    .find(|n| n.has_tag_name("v"))
                    .and_then(|n| n.text())
                    .unwrap_or("");
                let mut value = match cell.attribute("t") {
                    Some("s") => strings
                        .get(raw.parse::<usize>()?)
                        .context("invalid shared string")?
                        .clone(),
                    Some("inlineStr") => runs(cell),
                    _ => raw.to_owned(),
                }
                .replace(['\r', '\n'], " ");
                if value.is_empty() {
                    continue;
                }
                let index=col.bytes().fold(0usize,|n,c|n*26+usize::from(c-b'A'+1));
                let coord=addr[col.len()..].parse::<usize>()?;
                ensure!(index<=16384 && coord>0 && (line==0||line==coord),"invalid worksheet coordinate");
                line=coord;
                if matches!(cell.attribute("t"),None|Some("n")) &&
                    cell.attribute("s").and_then(|s|s.parse::<usize>().ok()).and_then(|i|dates.get(i))==Some(&true)
                    && let Ok(days)=value.parse::<f64>() && (0.0..2958466.0).contains(&days) {
                    let base=if epoch_1904 {(1904,1,1)}else if days<60. {(1899,12,31)}else{(1899,12,30)};
                    let start=chrono::NaiveDate::from_ymd_opt(base.0,base.1,base.2).unwrap().and_hms_opt(0,0,0).unwrap();
                    let dt=start+chrono::Duration::milliseconds((days*86400000.).round() as i64);
                    value=if days.fract()==0. {dt.date().to_string()} else {dt.to_string()};
                }
                if cell.children().any(|n|n.has_tag_name("f")) {
                    value = format!("[cached] {value}");
                }
                allocated+=value.len()+index.saturating_sub(cells.len())*24;
                ensure!(allocated<=64*1024*1024,"worksheet cells exceed memory budget");
                cells.resize(cells.len().max(index),String::new());
                cells[index-1]=value;
            }
            if !cells.is_empty(){ rows.push((line,cells)); }
        }
        if !rows.is_empty(){ out.push(crate::tables::Table{name:name.to_owned(),rows}); }
    }
    Ok(out)
}

pub(super) fn notebook(bytes: &[u8]) -> Result<String> {
    ensure!(bytes.len() <= XML_LIMIT * 4, "notebook exceeds 16 MiB");
    let value: serde_json::Value = serde_json::from_slice(bytes)?;
    let mut out = String::new();
    for (i, cell) in value["cells"]
        .as_array()
        .context("missing notebook cells")?
        .iter()
        .enumerate()
    {
        let kind = cell["cell_type"].as_str().unwrap_or("");
        if !matches!(kind, "markdown" | "code" | "raw") {
            continue;
        }
        let source = &cell["source"];
        let text = if let Some(lines) = source.as_array() {
            lines
                .iter()
                .map(|line| line.as_str().context("invalid notebook line"))
                .collect::<Result<String>>()?
        } else {
            source
                .as_str()
                .context("invalid notebook source")?
                .to_owned()
        };
        out.push_str(&format!("Cell #{} ({kind})\n", i + 1));
        for line in text.lines() {
            out.push_str("  ");
            out.push_str(line);
            out.push('\n');
        }
        ensure!(out.len() <= XML_LIMIT, "notebook text exceeds 4 MiB");
    }
    Ok(out)
}

pub(super) fn pptx(bytes: &[u8]) -> Result<Vec<String>> {
    Ok(slides(bytes, None)?.into_iter().map(|s| s.0).collect())
}

pub(super) fn slide_images(bytes: &[u8], page: usize) -> Result<Vec<Vec<u8>>> {
    let slide = slides(bytes, Some(page))?
        .into_iter()
        .nth(page.saturating_sub(1))
        .context("slide missing")?;
    let mut zip = zip::ZipArchive::new(Cursor::new(bytes))?;
    let mut images = Vec::new();
    let mut remaining = 12 * 1024 * 1024;
    for name in slide.1.iter().take(8) {
        let Ok(file) = zip.by_name(name) else {
            continue;
        };
        if file.size() > remaining || file.size() > 4 * 1024 * 1024 {
            continue;
        }
        let mut data = Vec::new();
        file.take(remaining + 1).read_to_end(&mut data)?;
        if data.len() as u64 > remaining {
            break;
        }
        remaining -= data.len() as u64;
        images.push(data);
    }
    Ok(images)
}
