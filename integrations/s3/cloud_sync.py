"""Desktop-only binding of a local publication to one remote workspace."""

import json
import os
from pathlib import Path
import re
import tempfile
import time
from types import SimpleNamespace

from cloud_admin_client import Manager
from hub import Problem, protect, save
from kb_s3 import Bucket, ClientError, digest, oss_credentials, require, storage_client
from network import shutdown
from shards import db, leaves


def prefix_for(name, ident):
    slug = re.sub(r"[^\w-]+", "-", name, flags=re.UNICODE).strip("-_")[:40]
    return "hkb-libraries/" + (slug or "knowledge") + "-" + ident


def workspace_state(root):
    marker = root / ".knowledge-workspace"
    catalog = root / "catalog.db"
    require(
        marker.is_file()
        and not marker.is_symlink()
        and catalog.is_file()
        and not catalog.is_symlink(),
        "请选择已建好索引的本机知识库。",
    )
    identity = [
        [
            p.stat().st_dev,
            p.stat().st_ino,
            p.stat().st_birthtime_ns if os.name == "nt" else 0,
        ]
        for p in (marker, catalog)
    ]
    with db(catalog) as conn:
        active = conn.execute(
            "SELECT value FROM knowledge_state WHERE key='active_generation'"
        ).fetchone()
        sources = conn.execute(
            "SELECT source_id,kind,enabled FROM sources ORDER BY source_id"
        ).fetchall()
        require(
            not conn.execute(
                "SELECT 1 FROM knowledge_state WHERE key GLOB 'source_change:*'"
            ).fetchone(),
            "正在变更数据源，稍后重试。",
        )
    generation = int(active[0]) if active else 0
    layers = [
        (name, gen) for name, _, gen, _ in leaves(root, dict(generation=generation))
    ]
    require(layers, "请先完成一次本机扫描。")
    return identity, digest(json.dumps([sources, layers]).encode())


class Publisher(Bucket):
    """OSS already forbids overwrite. Avoid a HEAD for every new object."""

    def manifest(self, snapshot, cached=False):
        # The normal v3 delta traversal already fetches the root and the changed
        # leaves. Reuse their authenticated references without additional IO.
        doc = super().manifest(snapshot, cached)
        self.known.add(self.prefix + "snapshots/" + snapshot)
        if "shards" in doc:
            for page in doc.get("pages", []):
                self.known.add(self.prefix + "snapshots/" + page["sha"])
        elif "indexes" in doc:
            for group in doc["indexes"].values():
                self.known.update(
                    self.prefix + "blocks/" + sha for sha in group["parts"]
                )
            for _, _, sha in doc.get("original_pages", []):
                self.known.add(self.prefix + "snapshots/" + sha)
        entries = doc.get(
            "originals", doc if "indexes" not in doc and "shards" not in doc else {}
        )
        for entry in entries.values():
            if isinstance(entry, dict):
                self.known.update(
                    self.prefix + "blocks/" + sha for sha in entry.get("blocks", [])
                )
        return doc

    def put(self, data, group="blocks"):
        key = digest(data)
        path = self.prefix + group + "/" + key
        if path in self.known:
            return key
        try:
            self.client.put_object(
                Bucket=self.bucket, Key=path, Body=data, Metadata={"sha256": key}
            )
            self.uploaded += 1
        except ClientError as exc:
            if exc.response["ResponseMetadata"]["HTTPStatusCode"] != 409:
                raise
            existing = self.client.head_object(Bucket=self.bucket, Key=path)
            require(
                existing["ContentLength"] == len(data)
                and existing["Metadata"].get("sha256") == key,
                "云端内容与摘要不一致。",
            )
            self.reused += 1
        self.known.add(path)
        return key


class Sync:
    def __init__(self, data, kb, saved):
        self.data, self.kb, self.saved = data, kb, saved
        self.file = data / "cloud-bindings.bin"
        self.links = (
            json.loads(protect(self.file.read_bytes(), True))
            if self.file.exists()
            else {}
        )

    def persist(self):
        save(self.file, self.links)

    def credentials(self, profile, source):
        if source == "deployed":
            return oss_credentials()
        config = (self.saved or {}).get("config", {})
        require(
            config.get("provider") == "oss"
            and config["bucket"] == profile["bucket"]
            and config["region"] == profile["region"],
            "请在对象存储中保存与服务器同桶、同地域的 OSS 连接。",
        )
        return dict(
            aws_access_key_id=self.saved["access"],
            aws_secret_access_key=self.saved["secret"],
        )

    def publish(self, manager, item, root):
        profile = manager.profile
        require(
            [profile[k] for k in ("route", "bucket", "region")] == item["target"],
            "管理员连接已更改，请重新确认同步目标。",
        )
        credentials = self.credentials(profile, item["credential"])
        options = SimpleNamespace(
            oss_region=profile["region"],
            oss_internal=False,
            endpoint=None,
            bucket=profile["bucket"],
            prefix=item["prefix"],
            oss_windows_credential=False,
            layout="tiered",
            base=item["base"] or None,
            index_cache=None,
        )
        client = storage_client(options, credentials)
        store = Publisher(options, client)
        with tempfile.TemporaryDirectory(dir=self.data) as temp:
            return store.publish(self.kb, root, Path(temp) / "backup")

    def update(self, ident, item, force=False):
        root = Path(item["path"])
        identity, stamp = workspace_state(root)
        require(item["identity"] == identity, "本机知识库已被替换，请重新确认。")
        if not force and stamp == item.get("stamp") and not item.get("pending"):
            return False
        manager = Manager(self.data.parent, item["server"])
        remote = next(
            (x for x in manager.call("list")["spaces"] if x["id"] == ident), None
        )
        require(remote is not None, "云端工作区已移除。")
        require(
            remote["prefix"] in ("", item["prefix"]), "云端绑定已变化，已停止自动更新。"
        )
        if item.get("pending"):
            # A reply can be lost after the server committed the previous switch.
            if remote["snapshot"] == item["pending"]["snapshot"]:
                self.commit(item)
                if item["stamp"] == stamp:
                    return True
            elif item["pending"]["stamp"] != stamp:
                item.pop("pending")
        require(
            remote["snapshot"] == item["base"], "云端已由其他发布机更新，请核对版本。"
        )
        if not item.get("pending"):
            result = self.publish(manager, item, root)
            require(
                workspace_state(root) == (identity, stamp),
                "扫描期间索引有变化，稍后重试。",
            )
            item["pending"] = dict(
                snapshot=result["snapshot"],
                stamp=stamp,
                uploaded=result["uploaded"],
                changed=result["changed_shards"],
                reused=result["unchanged_shards"],
            )
            self.persist()
        manager.call(
            "advance",
            id=ident,
            prefix=item["prefix"],
            base=item["base"],
            snapshot=item["pending"]["snapshot"],
        )
        self.commit(item)
        return True

    def commit(self, item):
        info = item.pop("pending")
        item.update(
            base=info.pop("snapshot"),
            updated=int(time.time()),
            error="",
            retry=0,
            **info,
        )
        self.persist()

    def tick(self):
        changed = []
        for ident, item in self.links.items():
            if not item["auto"] or item.get("retry", 0) > time.time():
                continue
            try:
                if self.update(ident, item):
                    changed.append(ident)
                if item.get("error"):
                    item.update(error="", retry=0)
                    self.persist()
            except Exception as err:
                message = str(err)
                if not isinstance(err, (ValueError, Problem)) or not re.match(
                    "[一-鿿]", message
                ):
                    message = "同步未完成，请核对扫描状态、网络和凭据。"
                item.update(error=message, retry=int(time.time()) + 120)
                self.persist()
                changed.append(ident)
        return dict(
            changed=changed, enabled=any(x["auto"] for x in self.links.values())
        )

    def action(self, req):
        op = req["op"]
        if op == "tick":
            return self.tick()
        files = sorted(
            p.stem[12:]
            for p in self.data.parent.glob("cloud-admin-*.bin")
            if re.fullmatch(r"cloud-admin-\d{12}", p.stem)
        )
        if not files:
            return dict(servers=[])
        server = req.get("server") or files[0]
        manager = Manager(self.data.parent, server)
        profile = manager.profile
        ident = req.get("id")
        if op == "list":
            info = manager.call("list")
            config = (self.saved or {}).get("config", {})
            credential = (
                "desktop"
                if (
                    config.get("provider") == "oss"
                    and config["bucket"] == profile["bucket"]
                    and config["region"] == profile["region"]
                )
                else "deployed"
            )
            if credential == "deployed":
                try:
                    oss_credentials()
                except Exception:
                    credential = ""
            info.update(
                servers=files,
                bucket=profile["bucket"],
                region=profile["region"],
                gateway=profile["gateway"],
                credential=credential,
            )
            for space in info["spaces"]:
                item = self.links.get(space["id"])
                space["published"] = bool(space.pop("snapshot"))
                if item and item["server"] == server:
                    space["sync"] = {
                        k: item.get(k)
                        for k in (
                            "path",
                            "auto",
                            "error",
                            "updated",
                            "changed",
                            "uploaded",
                            "reused",
                        )
                    }
            return info
        if op == "invite":
            return dict(
                manager.call("invite", rotate=req.get("rotate") is True),
                gateway=profile["gateway"],
            )
        if op == "bind":
            require(req.get("confirmed") is True, "需要确认整个本机库的同步范围。")
            root = Path(req["workspace"]).resolve(strict=True)
            identity, _ = workspace_state(root)
            remote = next(
                (x for x in manager.call("list")["spaces"] if x["id"] == ident), None
            )
            require(remote is not None, "云端工作区已移除。")
            source = req.get("credential")
            require(source in ("desktop", "deployed"), "请先配置 OSS 连接。")
            self.credentials(profile, source)
            # Switching to another source must never inherit the old library's grants.
            require(
                not remote["snapshot"]
                or (
                    ident in self.links
                    and self.links[ident]["identity"] == identity
                    and self.links[ident]["path"] == str(root)
                    and self.links[ident]["base"] == remote["snapshot"]
                ),
                "该库已有其他发布来源，请新建云端工作区。",
            )
            item = dict(
                path=str(root),
                identity=identity,
                base=remote["snapshot"],
                server=server,
                prefix=remote["prefix"] or prefix_for(remote["name"], ident),
                target=[profile[k] for k in ("route", "bucket", "region")],
                credential=source,
                auto=True,
            )
            self.links[ident] = item
            self.persist()
            self.update(ident, item, True)
            return dict(ok=True)
        if op in ("toggle", "sync"):
            item = self.links.get(ident)
            require(item and item["server"] == server, "请先关联本机库。")
            if op == "toggle":
                item.update(auto=req["auto"] is True, retry=0)
                self.persist()
            if op == "sync" or item["auto"]:
                if not self.update(ident, item, op == "sync"):
                    item.update(error="", retry=0)
                    self.persist()
            return dict(ok=True)
        fields = dict(
            create=["name", "shared", "writable"],
            configure=["id", "name", "shared", "writable"],
            delete=["id", "confirm"],
            limits=["memory_mib", "cache_mib"],
            trim=[],
            revoke=["id"],
        )
        require(op in fields, "不支持的云端操作。")
        result = manager.call(op, **{k: req[k] for k in fields[op]})
        if op == "delete" and self.links.pop(ident, None):
            self.persist()
        return result


def perform(req, data, kb, saved):
    try:
        return Sync(data, kb, saved).action(req)
    except Problem as exc:
        raise ValueError(str(exc)) from None
    finally:
        shutdown()
