#[tokio::main]
async fn main() -> anyhow::Result<()> {
    let args = std::env::args_os().skip(1).collect::<Vec<_>>();
    match args.first().and_then(|v| v.to_str()) {
        Some("--profile" | "--desktop-profile" | "--remote") => {
            kb_agent_bridge::stdio(&args, None).await
        }
        Some("--desktop-memory") if args.len() == 2 => {
            use std::io::Read;
            let mut input = Vec::new();
            std::io::stdin().take(16385).read_to_end(&mut input)?;
            anyhow::ensure!(input.len() <= 16384, "request too large");
            let request = serde_json::from_slice(&input)?;
            let result =
                kb_agent_bridge::desktop_memory(std::path::Path::new(&args[1]), &request).await?;
            println!("{}", serde_json::to_string(&result)?);
            Ok(())
        }
        Some("--agent-capture") => kb_agent_bridge::capture_agent_event(&args[1..]),
        _ => kb_agent_bridge::remote(&args, None).await,
    }
}
