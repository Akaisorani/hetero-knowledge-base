"""Enroll without a HeteroKB installation. Uses only Python's standard library."""
import argparse
from getpass import getpass
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from urllib.parse import urlsplit
from uuid import UUID


def endpoint(url):
    origin = urlsplit(url)
    if not origin.hostname or origin.username is not None or origin.path not in ("", "/") or origin.query or origin.fragment:
        raise ValueError("Expected a bare origin")
    if origin.scheme == "https":
        return http.client.HTTPSConnection(origin.hostname, origin.port, timeout=30)
    if origin.scheme == "http" and origin.hostname == "127.0.0.1" and origin.port:
        return http.client.HTTPConnection(origin.hostname, origin.port, timeout=30)
    raise ValueError("Use HTTPS or http://127.0.0.1:PORT")


def request(url, host, code, enrollment=None):
    conn = endpoint(url)
    headers = {"X-HeteroKB-Version": "1", "X-HeteroKB-Host": str(UUID(host)),
               "Authorization": "Bearer " + code, "Content-Type": "application/json"}
    try:
        if enrollment is None:
            conn.request("GET", "/v1/workspaces", headers=headers)
        else:
            conn.request("POST", "/v1/enroll", json.dumps(enrollment), headers)
        response = conn.getresponse()
        if response.status == 409:
            raise SystemExit("用户名已登记。请换名，或填写自己的恢复密钥。")
        if response.status != 200:
            raise SystemExit(f"连接失败 HTTP {response.status}，请核对服务器、加入码或恢复密钥。")
        data = json.loads(response.read(1024 * 1024))
        if data["host_id"] != host:
            raise ValueError("Unexpected host")
        return data
    finally:
        conn.close()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("file", type=Path, help="device JSON in a private directory outside indexed sources")
    p.add_argument("--url")
    p.add_argument("--host-id")
    p.add_argument("--run", nargs=argparse.REMAINDER)
    args = p.parse_args()
    if args.run:
        if os.name == "posix" and args.file.stat().st_mode & 0o077:
            raise SystemExit("设备文件应仅自己可读")
        data = json.loads(args.file.read_text(encoding="utf8"))
        endpoint(data["url"])
        env = dict(os.environ, HETEROKB_MCP_URL=data["url"] + "/mcp", HETEROKB_MCP_TOKEN=data["token"])
        command = shutil.which(args.run[0])
        if not command:
            raise SystemExit("未找到宿主程序，请填写完整路径")
        raise SystemExit(subprocess.call([command, *args.run[1:]], env=env))
    if not args.url or not args.host_id or args.file.exists():
        p.error("provide --url and --host-id and a new device file")
    if not os.isatty(1):
        raise SystemExit("Use an interactive terminal for enrollment")
    url = args.url.removesuffix("/")
    code = getpass("服务器加入码（隐藏输入） ")
    spaces = request(url, args.host_id, code)["workspaces"]
    for i, item in enumerate(spaces, 1):
        print(i, item["name"], "读写" if item["write"] else "只读")
    if not spaces:
        raise SystemExit("服务器没有共享工作区")
    idx = int(input("工作区序号 "))
    if not 1 <= idx <= len(spaces):
        raise SystemExit("无效序号")
    username = input("用户名 ").strip()
    key = getpass("首次加入请留空，换设备或切换工作区请输入恢复密钥 ")
    item = spaces[idx - 1]
    data = request(url, args.host_id, code, dict(workspace_id=item["workspace_id"],
                                                username=username, recovery_key=key or None))
    if not re.fullmatch(r"[a-f0-9]{64}", data["token"]) or data["workspace_id"] != item["workspace_id"]:
        raise ValueError("Invalid enrollment")
    if data["recovery_key"]:
        print("恢复密钥只显示一次，请存入密码管理器", data["recovery_key"])
    with os.fdopen(os.open(args.file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf8") as out:
        json.dump({k: data[k] for k in ("host_id", "workspace_id", "device_id", "token")} | {"url": url}, out)
    print("设备已登记", data["device_id"])
    print('[mcp_servers.heterokb]\nurl = ' + json.dumps(url + '/mcp') +
          '\nbearer_token_env_var = "HETEROKB_MCP_TOKEN"')


if __name__ == "__main__":
    main()
