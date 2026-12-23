"""Local interactive management. Does not register any admin tools with agents."""

import json
import os
from pathlib import Path
import sys

from hub import fetch, protect, require, Problem
from network import endpoint_id


def home():
    return (
        Path(os.getenv("LOCALAPPDATA", str(Path.home() / ".local/share")))
        / "com.heterokb.desktop"
    )


class Manager:
    def __init__(self, root, server=None):
        files = list(root.glob("cloud-admin-*.bin"))
        if server:
            files = [f for f in files if f.stem == "cloud-admin-" + server]
        require(
            len(files) == 1, "未找到唯一管理员配置，请指定 --id 或在本机运行部署工具。"
        )
        path = files[0]
        require(os.name == "nt" or path.stat().st_mode & 0o077 == 0)
        self.profile = json.loads(protect(path.read_bytes(), True))
        self.url = endpoint_id(self.profile["route"], self.profile["gateway"])

    def call(self, op, **kw):
        return fetch(self.url, "/v1/admin", self.profile["admin"], dict(op=op, **kw))


def choose(items):
    n = input("输入序号 > ").strip()
    require(n.isdecimal() and 1 <= int(n) <= len(items), "无效序号")
    return items[int(n) - 1]


def console(args):
    require(
        sys.stdin.isatty() and sys.stdout.isatty(), "请在受信任的本机终端管理服务器。"
    )
    manager = Manager(args.home, args.id)
    while True:
        info = manager.call("list")
        spaces = info["spaces"]
        print("\nHetero KB 云端管理 ·", info["server_id"])
        for i, s in enumerate(spaces, 1):
            print(
                i,
                s["name"],
                "共享" if s["shared"] else "停用",
                "允许发布" if s["writable"] else "只读",
                s["prefix"],
                s["snapshot"][:12],
            )
        op = input(
            "1 新建  2 配置  3 删除  4 查看邀请  5 轮换加入码  6 设备授权  7 清缓存  0 退出 > "
        ).strip()
        try:
            if op == "0":
                return
            if op in ("4", "5"):
                if (
                    op == "5"
                    and input("旧码将失效，已有授权保留。输入 YES 确认 > ") != "YES"
                ):
                    continue
                invitation = manager.call("invite", rotate=op == "5")
                print("服务器 ID", invitation["server_id"])
                print("加入码", invitation["join_code"])
                print("网关地址", manager.profile["gateway"])
            elif op == "6":
                for i, d in enumerate(info["devices"], 1):
                    name = next(
                        (s["name"] for s in spaces if s["id"] == d["space"]), "个人库"
                    )
                    print(i, d["username"], name, d["id"])
                if info["devices"] and input("撤销一项授权？输入 YES 继续 > ") == "YES":
                    manager.call("revoke", id=choose(info["devices"])["id"])
            elif op == "7":
                manager.call("trim")
            elif op == "3":
                item = choose(spaces)
                name = input(
                    "将撤销该库授权并移除工作区，保留 OSS 数据。输入完整库名确认 > "
                )
                if name == item["name"]:
                    manager.call("delete", id=item["id"], confirm=name)
            elif op in ("1", "2"):
                fields = {} if op == "1" else dict(id=choose(spaces)["id"])
                print("回车保留当前值。停用或更换快照会撤销该库授权。")
                for k, label in [
                    ("name", "名称"),
                    ("prefix", "专用 OSS 前缀"),
                    ("snapshot", "快照摘要"),
                ]:
                    value = input(label + " > ").strip()
                    if value:
                        fields[k] = value
                for k, label in [
                    ("shared", "启用共享"),
                    ("writable", "允许成员从原文发布记忆"),
                ]:
                    value = input(label + " y/n > ").strip().lower()
                    if value:
                        require(value in ("y", "n"))
                        fields[k] = value == "y"
                if input("输入 YES 保存 > ") == "YES":
                    manager.call("create" if op == "1" else "configure", **fields)
        except Problem as exc:
            print(exc)
