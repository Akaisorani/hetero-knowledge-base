#[tokio::main]
async fn main() -> anyhow::Result<()> {
    let args = std::env::args_os().skip(1).collect::<Vec<_>>();
    match args.first().and_then(|v| v.to_str()) {
        Some("--profile" | "--desktop-profile" | "--remote") => {
            kb_agent_bridge::stdio(&args, None).await
        }
        Some("--agent-capture") => kb_agent_bridge::capture_agent_event(&args[1..]),
        _ => kb_agent_bridge::remote(&args, None).await,
    }
}
