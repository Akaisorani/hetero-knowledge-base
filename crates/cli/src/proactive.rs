use std::{ffi::OsString, path::PathBuf};

use anyhow::{Context, Result, bail, ensure};
use kb_core::proactive::{self, Options};

pub(super) fn run(args: &[OsString]) -> Result<()> {
    let query = args.first().and_then(|value| value.to_str())
        .context("kb proactive QUERY --data-dir PATH [--as-of YYYY-MM-DD] [--since YYYY-MM-DD] [--graph on|off] [--limit N]")?;
    let mut workspace = None;
    let mut opts = Options {
        limit: 8,
        ..Default::default()
    };
    let mut pairs = args[1..].chunks_exact(2);
    for pair in &mut pairs {
        let name = pair[0].to_str().context("invalid proactive option")?;
        if name == "--data-dir" {
            workspace = Some(PathBuf::from(&pair[1]));
            continue;
        }
        let value = pair[1].to_str().context("invalid proactive option value")?;
        match name {
            "--as-of" => opts.as_of = Some(value.parse()?),
            "--since" => opts.since = Some(value.parse()?),
            "--limit" => opts.limit = value.parse()?,
            "--graph" => {
                ensure!(matches!(value, "on" | "off"), "--graph expects on or off");
                opts.expand = value == "on";
            }
            _ => bail!("unknown proactive option {name}"),
        }
    }
    ensure!(
        pairs.remainder().is_empty(),
        "expected proactive option value"
    );
    let workspace = workspace.context("expected --data-dir")?;
    let results = proactive::search(&workspace, query, opts)?;
    println!("{}", serde_json::to_string(&results)?);
    Ok(())
}
