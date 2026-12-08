"""Build a private ChatGPT desktop marketplace using an existing KB connection."""
import argparse
import json
import shutil
from pathlib import Path


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


def build(output, bridge, connection, use_remote):
    output = output.resolve()
    name = "heterokb"
    root = output / "plugins" / name
    bridge = bridge.resolve(strict=True)
    connection = connection.resolve(strict=True)
    if not bridge.is_file() or not connection.is_file():
        raise ValueError("The bridge and connection must be files.")
    output.mkdir(parents=True, exist_ok=False)
    installed = root / "bin" / bridge.name
    installed.parent.mkdir(parents=True)
    shutil.copy2(bridge, installed)
    servers = {
        "mcpServers": {name: {
            "type": "stdio",
            "command": str(installed),
            "args": ["--remote" if use_remote else "--desktop-profile", str(connection)],
            "cwd": str(installed.parent),
        }},
    }
    write_json(root / ".mcp.json", servers)
    write_json(root / ".codex-plugin/plugin.json", {
        "name": name,
        "version": "0.9.5",
        "description": "Query and cite a connected HeteroKB project workspace.",
        "skills": "./skills/",
        "mcpServers": "./.mcp.json",
        "requires_local_executor": True,
    })
    skill = Path(__file__).resolve().parents[1] / "skills" / "heterokb-query"
    shutil.copytree(skill, root / "skills" / skill.name)
    write_json(output / ".agents/plugins/marketplace.json", {
        "name": "heterokb-local",
        "plugins": [{
            "name": name,
            "source": {"source": "local", "path": "./plugins/heterokb"},
            "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
        }],
    })
    return root.resolve()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--bridge", type=Path, required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--profile", type=Path)
    group.add_argument("--remote", type=Path)
    args = parser.parse_args()
    print(build(args.output, args.bridge, args.remote or args.profile, args.remote is not None))
