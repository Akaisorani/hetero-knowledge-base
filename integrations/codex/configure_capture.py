"""Generate Codex hooks for an existing, explicitly authorized HeteroKB profile."""

import argparse
import json
import os
from pathlib import Path
import shlex


def configuration(bridge: Path, profile: Path):
    bridge = bridge.resolve(strict=True)
    profile = profile.resolve(strict=True)
    settings = json.loads(profile.read_text(encoding="utf-8"))
    if not (settings.get("auto_capture_root") and settings.get("allow_write") and settings.get("allow_memory")):
        raise ValueError("Enable auto_capture_root, allow_write and allow_memory in the HeteroKB profile.")
    if not Path(settings["auto_capture_root"]).is_absolute():
        raise ValueError("auto_capture_root must be an absolute project path.")
    if any(any(ch in str(path) for ch in ('%', '!', '"', '\r', '\n')) for path in (bridge, profile)):
        raise ValueError("Hook paths may not contain shell expansion characters.")
    args = [str(bridge), "--agent-capture", "codex", str(profile)]
    windows = f'cmd.exe /d /c call "{bridge}" --agent-capture codex "{profile}"'
    handler = {
        "type": "command",
        "command": windows if os.name == "nt" else shlex.join(args),
        "commandWindows": windows,
        "timeout": 15,
        "async": True,
    }
    return {"hooks": {
        "UserPromptSubmit": [{"hooks": [dict(handler, **{"async": False})]}],
        "PreToolUse": [{"matcher": "Bash|exec_command|shell_command", "hooks": [dict(handler, **{"async": False})]}],
        "PostToolUse": [{"matcher": "Bash|exec_command|shell_command|apply_patch|Edit|Write", "hooks": [dict(handler, **{"async": False})]}],
        "Stop": [{"hooks": [dict(handler, **{"async": False})]}],
        "SessionStart": [{"matcher": "startup|resume", "hooks": [handler]}],
    }}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bridge", type=Path, required=True)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    data = json.dumps(configuration(args.bridge, args.profile), ensure_ascii=False, indent=2) + "\n"
    if args.output:
        with args.output.open("x", encoding="utf-8") as target:
            target.write(data)
    else:
        print(data, end="")


if __name__ == "__main__":
    main()
