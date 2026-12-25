"""Register the same stdio companion in all hosts. No server secrets enter host settings."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from hub import require


def install(agent, home, profile):
    frozen = getattr(sys, "frozen", False)
    exe = Path(sys.executable if frozen else sys.argv[0]).resolve()
    require(frozen or (sys.platform != "win32" and exe.name == "kb-link"),
            "请先运行打包后的 kb-link")
    if agent == "dsh":
        plugin = exe.parent / "dsh-heterokb.tgz"
        if not plugin.is_file():
            plugin = exe.parent.parent / "dsh-heterokb-1.3.3.tgz"
        if not plugin.is_file() and (exe.parent.parent / "cordis.patch.yml").is_file():
            plugin = exe.parent.parent
        require(plugin.exists(), "未找到配套的 DSH 插件包")
        cmd = ["dsh", "plugin", "--profile", profile, "add", str(plugin)]
    elif agent == "codex":
        cmd = ["codex", "mcp", "add", "heterokb", "--", str(exe), "mcp","--agent",agent]
    else:
        cmd = ["claude", "mcp", "add", "--scope", "user", "heterokb", "--", str(exe), "mcp","--agent",agent]
    tool = shutil.which(cmd[0])
    require(tool, "未找到对应的 Agent 命令，请检查安装或使用桌面版接入。")
    subprocess.run([tool, *cmd[1:]], check=True)
    if agent == "dsh":
        home.mkdir(parents=True, exist_ok=True, mode=0o700)
        (home/"knowledge-links-dsh.json").write_text(json.dumps({"path":str(exe)}),encoding="utf8")
    print("已注册 heterokb。重新启动 Agent 即可使用已选的知识库。")
