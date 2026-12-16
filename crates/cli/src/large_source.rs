use std::{
    ffi::OsString,
    path::{Path, PathBuf},
};

use anyhow::{Context, Result, bail, ensure};
use kb_core::{
    embedding::LocalModel,
    large_source::{self, Configuration, Status},
};

fn progress(status: &Status) {
    if let Ok(json) = serde_json::to_string(status) {
        eprintln!("KB_LARGE_SCAN_STATUS {json}");
    }
}

pub async fn run(args: &[OsString]) -> Result<()> {
    let [command, data, tail @ ..] = args else {
        bail!("usage: kb large-source register|list|scan WORKSPACE ...")
    };
    let workspace = Path::new(data);
    match (command.to_str(), tail) {
        (Some("list"), []) => println!(
            "{}",
            serde_json::to_string(&large_source::list(workspace)?)?
        ),
        (Some("register"), [root, extensions, model, settings @ ..]) => {
            let model = model.to_str().context("invalid model argument")?;
            let mut conf = Configuration {
                extensions: super::extensions(extensions.to_str())?,
                model_dir: (!matches!(model, "test" | "auto")).then(|| PathBuf::from(model)),
                test_model: model == "test",
                ..Configuration::default()
            };
            if let [flag, value] = settings
                && flag == "--exclude"
            {
                conf.exclude = value
                    .to_str()
                    .context("invalid exclusion rules")?
                    .to_owned();
            } else if let [flag, value] = settings {
                ensure!(flag == "--files-per-part", "expected --files-per-part");
                conf.files_per_part = value.to_str().context("invalid partition size")?.parse()?;
            } else {
                ensure!(settings.is_empty(), "invalid partition options");
            }
            let id = large_source::register(workspace, Path::new(root), conf)?;
            println!("{}", serde_json::json!({"source_id":id}));
        }
        (Some("scan"), [id, options @ ..]) => {
            println!("{}", scan(workspace, id, options).await?);
        }
        _ => bail!(
            "usage: kb large-source register WORKSPACE ROOT EXTENSIONS MODEL|auto|test | list WORKSPACE | scan WORKSPACE ID [--refresh] [--steps N]"
        ),
    }
    Ok(())
}

pub(super) async fn scan(
    workspace: &Path,
    id: &OsString,
    options: &[OsString],
) -> Result<serde_json::Value> {
    let id = id.to_str().context("invalid source ID")?;
    let (mut refresh, mut limit) = (false, usize::MAX);
    let mut args = options.iter();
    while let Some(next) = args.next() {
        match next.to_str() {
            Some("--refresh") => refresh = true,
            Some("--steps") => {
                limit = args
                    .next()
                    .and_then(|n| n.to_str())
                    .context("expected limit")?
                    .parse()?;
                ensure!(limit > 0, "partition limit must be positive");
            }
            _ => bail!("expected --refresh and/or --steps N"),
        }
    }
    let conf = large_source::configuration(workspace, id)?;
    let model = if conf.test_model {
        None
    } else {
        let dir = super::model_setup::prepare(None, conf.model_dir, true)
            .await?
            .context("local model required")?;
        Some(LocalModel::from_directory(&dir)?)
    };
    let report = large_source::run(
        workspace,
        id,
        model,
        refresh,
        limit,
        Some(super::emit_scan_progress),
        Some(progress),
    )
    .await?;
    Ok(serde_json::to_value(report)?)
}
