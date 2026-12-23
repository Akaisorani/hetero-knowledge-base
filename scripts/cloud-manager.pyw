"""Desktop operator console. Admin credentials never enter the knowledge client or browser."""

import os
from pathlib import Path
import queue
import re
import sys
import tempfile
import threading
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog, filedialog
import uuid

if getattr(sys, "frozen", False):
    ROOT = Path(sys.executable).resolve().parent
else:
    ROOT = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(ROOT / "integrations" / name) for name in ("link", "s3")]
from cloud_admin_client import Manager, home  # noqa: E402
from hub import Problem  # noqa: E402
from network import shutdown  # noqa: E402


def publish(profile, workspace, kb):
    from kb_s3 import Bucket, oss_credentials, storage_client
    from types import SimpleNamespace

    prefix = "hkb-publications/" + uuid.uuid4().hex
    args = SimpleNamespace(
        oss_region=profile["region"],
        oss_internal=False,
        endpoint=None,
        oss_windows_credential=False,
        bucket=profile["bucket"],
        prefix=prefix,
        index_cache=None,
        layout="tiered",
    )
    credentials = oss_credentials() if os.name == "nt" else None
    store = Bucket(args, storage_client(args, credentials))
    with tempfile.TemporaryDirectory() as folder:
        result = store.publish(kb, workspace, Path(folder) / "backup")
    return prefix, result["snapshot"]


class Panel:
    def __init__(self, window, manager):
        self.manager = manager
        self.window = window
        self.tasks = queue.Queue()
        self.busy = False
        self.items = {}
        self.current = None
        self.status = tk.StringVar(value="正在连接…")
        self.name = tk.StringVar()
        self.prefix = tk.StringVar()
        self.sha = tk.StringVar()
        self.shared = tk.BooleanVar()
        self.write = tk.BooleanVar()
        window.title("Hetero KB   ·   云端知识库管理")
        window.minsize(800, 550)
        window.protocol("WM_DELETE_WINDOW", self.close)
        frame = ttk.Frame(window, padding=20)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(1, weight=1)
        frame.rowconfigure(1, weight=1)
        top = ttk.Frame(frame)
        top.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 15))
        self.header = ttk.Label(
            top, text="云端知识库", font=("Microsoft YaHei UI", 14, "bold")
        )
        self.header.pack(side="left")
        for label, fn in [
            ("刷新", self.refresh),
            ("清缓存", self.trim),
            ("成员授权", self.devices),
            ("轮换加入码", lambda: self.invite(True)),
            ("查看邀请", self.invite),
        ]:
            ttk.Button(top, text=label, command=fn).pack(side="right", padx=3)
        left = ttk.Frame(frame)
        left.grid(row=1, column=0, sticky="nsew", padx=(0, 18))
        self.list = tk.Listbox(
            left,
            width=29,
            borderwidth=0,
            highlightthickness=1,
            activestyle="none",
            exportselection=False,
            font=("Microsoft YaHei UI", 10),
        )
        self.list.pack(fill="both", expand=True)
        self.list.bind("<<ListboxSelect>>", self.select)
        ttk.Button(left, text="＋ 新建工作区", command=lambda: self.edit(None)).pack(
            fill="x", pady=8
        )
        form = ttk.Frame(frame)
        form.grid(row=1, column=1, sticky="nsew")
        self.heading = ttk.Label(form, font=("Microsoft YaHei UI", 11, "bold"))
        self.heading.pack(anchor="w", pady=(0, 6))
        for label, var in [
            ("工作区名称", self.name),
            ("OSS 前缀", self.prefix),
            ("快照摘要", self.sha),
        ]:
            ttk.Label(form, text=label).pack(anchor="w", pady=(7, 2))
            ttk.Entry(form, textvariable=var, width=64).pack(fill="x", ipady=3)
        ttk.Label(
            form, text="前缀和摘要均留空时，只启用记忆服务。", foreground="#506075"
        ).pack(anchor="w", pady=6)
        ttk.Button(
            form, text="从本机选择已建好的知识库并发布到 OSS…", command=self.upload
        ).pack(anchor="w", pady=(0, 10))
        ttk.Checkbutton(
            form, text="启用共享，允许持加入码的人加入", variable=self.shared
        ).pack(anchor="w")
        ttk.Checkbutton(
            form, text="允许成员从已核验的共享原文发布记忆", variable=self.write
        ).pack(anchor="w")
        ttk.Label(
            form,
            text="停用或切换快照会撤销此库授权。切换后旧快照的记忆不可见。",
            wraplength=475,
            foreground="#815310",
        ).pack(anchor="w", pady=8)
        bar = ttk.Frame(form)
        bar.pack(fill="x", pady=6)
        ttk.Button(bar, text="保存到服务器", command=self.save).pack(side="right")
        ttk.Button(bar, text="删除工作区", command=self.delete).pack(side="left")
        ttk.Separator(frame).grid(row=2, column=0, columnspan=2, sticky="ew", pady=8)
        ttk.Label(frame, textvariable=self.status).grid(
            row=3, column=0, columnspan=2, sticky="w"
        )
        window.after(100, self.poll)
        self.refresh()

    def close(self):
        if self.busy:
            return messagebox.showinfo("请稍候", "正在执行操作，完成后再关闭窗口。")
        self.window.destroy()

    def run(self, job, done):
        if self.busy:
            return
        self.busy = True
        if os.name == "nt":
            self.window.attributes("-disabled", True)
        self.status.set("正在处理，请稍候…")

        def task():
            try:
                self.tasks.put((done, job(), None))
            except Exception as exc:
                self.tasks.put((done, None, exc))

        threading.Thread(target=task, daemon=True).start()

    def poll(self):
        self.window.after(100, self.poll)
        if self.tasks.empty():
            return
        done, result, err = self.tasks.get()
        self.busy = False
        if os.name == "nt":
            self.window.attributes("-disabled", False)
        if err:
            self.status.set("操作未完成，请刷新确认服务器状态。")
            messagebox.showerror(
                "操作失败",
                str(err)
                if isinstance(err, Problem)
                else "请检查网络、工作区、OSS 凭据和快照版本。",
            )
        else:
            self.status.set("已连接  ·  " + self.manager.profile["gateway"])
            done(result)

    def refresh(self, ident=None):
        def show(info):
            self.header.configure(text="云端知识库  ·  " + info["server_id"])
            self.items = {s["id"]: s for s in info["spaces"]}
            self.grants = info["devices"]
            self.list.delete(0, "end")
            for s in self.items.values():
                self.list.insert(
                    "end", ("  共享   " if s["shared"] else "  停用   ") + s["name"]
                )
            self.edit(ident if ident in self.items else next(iter(self.items), None))

        self.run(lambda: self.manager.call("list"), show)

    def select(self, event):
        if self.list.curselection():
            self.edit(list(self.items)[self.list.curselection()[0]])

    def edit(self, ident):
        self.current = ident
        item = self.items.get(ident, {})
        self.list.selection_clear(0, "end")
        if ident:
            self.list.selection_set(list(self.items).index(ident))
        self.heading.configure(text="配置工作区" if ident else "新建工作区")
        for field, var in [
            ("name", self.name),
            ("prefix", self.prefix),
            ("snapshot", self.sha),
        ]:
            var.set(item.get(field, ""))
        self.shared.set(bool(item.get("shared")))
        self.write.set(bool(item.get("writable")))

    def save(self):
        data = dict(
            name=self.name.get().strip(),
            prefix=self.prefix.get().strip(),
            snapshot=self.sha.get().strip(),
            shared=self.shared.get(),
            writable=self.write.get(),
        )
        if (
            not 0 < len(data["name"]) <= 40
            or bool(data["prefix"]) != bool(data["snapshot"])
            or (data["snapshot"] and not re.fullmatch("[a-f0-9]{64}", data["snapshot"]))
        ):
            return messagebox.showerror(
                "请检查输入",
                "名称为 1 到 40 个字符。OSS 前缀和 64 位快照摘要需同时填写或同时留空。",
            )
        if not messagebox.askokcancel(
            "确认保存",
            "将当前配置应用到服务器。启用共享后，持有加入码的成员可访问整个库。",
        ):
            return
        if self.current:
            data.update(id=self.current)
        self.run(
            lambda: self.manager.call(
                "configure" if "id" in data else "create", **data
            ),
            lambda result: self.refresh(result["id"]),
        )

    def delete(self):
        if not self.current:
            return
        name = self.items[self.current]["name"]
        if (
            simpledialog.askstring(
                "删除工作区",
                f"将撤销授权并移除工作区，保留 OSS 数据。\n输入完整名称「{name}」确认",
            )
            == name
        ):
            self.run(
                lambda: self.manager.call("delete", id=self.current, confirm=name),
                lambda _: self.refresh(),
            )

    def invite(self, rotate=False):
        if rotate and not messagebox.askyesno(
            "轮换加入码", "旧码将立即失效，已加入设备保留授权。继续吗？"
        ):
            return

        def show(info):
            popup = tk.Toplevel(self.window)
            popup.title("成员邀请  ·  仅分享给信任的人")
            text = tk.Text(popup, width=46, height=4, padx=16, pady=14)
            text.insert(
                "1.0",
                "服务器 ID "
                + info["server_id"]
                + "\n加入码 "
                + info["join_code"]
                + "\n网关地址 "
                + self.manager.profile["gateway"],
            )
            text.configure(state="disabled")
            text.pack()
            popup.grab_set()

        self.run(lambda: self.manager.call("invite", rotate=rotate), show)

    def devices(self):
        if not getattr(self, "grants", []):
            return messagebox.showinfo("成员授权", "当前没有设备授权。")
        popup = tk.Toplevel(self.window)
        popup.title("设备授权  ·  一台设备可有多项授权")
        box = tk.Listbox(popup, width=85, height=12, exportselection=False)
        for row in self.grants:
            label = self.items.get(row["space"], {}).get("name", "个人库")
            box.insert("end", f"{row['username']}   /   {label}   /   {row['id']}")
        box.pack(padx=16, pady=16)

        def revoke():
            if box.curselection() and messagebox.askyesno(
                "确认撤销", "立即撤销选中的单项授权？", parent=popup
            ):
                ident = self.grants[box.curselection()[0]]["id"]
                popup.destroy()
                self.run(
                    lambda: self.manager.call("revoke", id=ident),
                    lambda _: self.refresh(),
                )

        ttk.Button(popup, text="撤销所选授权", command=revoke).pack(pady=(0, 14))
        popup.grab_set()

    def trim(self):
        self.run(
            lambda: self.manager.call("trim"),
            lambda _: self.status.set("服务端缓存已清空，后续查询将按需回读。"),
        )

    def upload(self):
        path = filedialog.askdirectory(title="选择已建好的知识库目录（含 catalog.db）")
        if not path:
            return
        workspace = Path(path)
        if not (workspace / "catalog.db").is_file():
            return messagebox.showerror(
                "目录无效", "请选择工作区目录，不能直接选择原始资料文件夹。"
            )
        kb = next(
            (
                p
                for p in [
                    Path(self.manager.profile.get("kb", "")),
                    ROOT
                    / ".local/github-release-v1.4.0/unpacked-offline/runtime/kb.exe",
                    ROOT / "target/release/kb.exe",
                    ROOT / "target/release/kb",
                ]
                if p.is_file()
            ),
            None,
        )
        if not kb:
            path = filedialog.askopenfilename(
                title="选择可信的 Hetero KB 引擎 kb.exe 或 kb"
            )
            if not path:
                return
            kb = Path(path)
        if not messagebox.askokcancel(
            "确认发布整个知识库",
            f"{workspace}\n\n将上传全部已索引原件、索引、路径和可能的历史内容到 "
            + self.manager.profile["bucket"]
            + " 的新前缀。请确认该库可完整共享，并暂停扫描和写入。\n发布后仍需保存工作区配置。",
        ):
            return

        def ready(result):
            self.prefix.set(result[0])
            self.sha.set(result[1])
            if not self.name.get():
                self.name.set(workspace.name[:40])
            self.status.set("已发布到 OSS，请核对共享权限后点击「保存到服务器」。")

        self.run(lambda: publish(self.manager.profile, workspace, kb), ready)


if __name__ == "__main__":
    window = tk.Tk()
    try:
        if sys.argv[1:] == ["--check"]:
            window.withdraw()
            from kb_s3 import Bucket
            from shards import publish as publish_shards
            from tiered import Directory

            if not all(callable(f) for f in (Bucket, publish_shards, Directory)):
                sys.exit(3)
            Manager(home()).call("list")
            window.destroy()
            sys.exit(0)
        Panel(window, Manager(home(), sys.argv[1] if len(sys.argv) > 1 else None))
        window.mainloop()
    except Problem as exc:
        if sys.argv[1:] == ["--check"]:
            sys.exit(2)
        messagebox.showerror("云端管理", str(exc))
    finally:
        shutdown()
