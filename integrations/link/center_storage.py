"""Center-only storage policy. Search, permissions and sync cursors always stay local."""

import asyncio
import base64
from hashlib import sha256
import json
import logging
import os
import re
import shutil
import sqlite3
from pathlib import Path
import sys
import time
import tempfile
import native

from federated_index import BLOCK, Index, db
from hub import Hub, Problem, encode, protect, require, save

# In source checkouts the S3 adapter is a sibling. Frozen builds bundle it.
if not getattr(sys, "frozen", False) and Path(__file__).is_file():
    sys.path.append(str(Path(__file__).resolve().parents[1] / "s3"))

MIB = 1024**2
# The Rust worker limits ciphertext (including nonce and tag) to 4 MiB.
# Source row sizes can vary between replica versions.
ARCHIVE_CHUNK = 3 * MIB
DEFAULT = dict(capacity_mib=20480, high=80, low=60, cache_mib=1024, enabled=True)
SECRET = "center-oss.bin"
POLICY = "center-policy.bin"


def failure(exc, key=None):
    """Only bounded, known diagnostics may reach the journal or administrators."""
    if isinstance(exc, ArchiveFailure):
        info = exc.info
    elif isinstance(exc, native.Rejected):
        code = exc.reason if isinstance(exc.reason, str) else ""
        http = re.fullmatch(r"(HEAD|PUT|GET)_([1-5][0-9]{2})", code)
        if http:
            status = int(http[2])
            reason = {
                401: "请检查 OSS 凭据和服务器时间",
                403: "请检查 OSS 凭据和桶权限",
                404: "请检查 OSS 桶、地域或对象是否存在",
                429: "OSS 请求过于频繁",
            }.get(status, "OSS 请求失败")
            info = dict(reason=reason, method=http[1], status=status)
        else:
            info = dict(reason={
                "settings": "OSS 配置无效",
                "oversize": "加密块超过 4 MiB 上限",
                "checksum": "数据块或文件摘要不匹配",
                "length": "OSS 返回的块长度无效",
                "conflict": "OSS 已有对象与待上传块不一致",
                "timeout": "OSS 请求超时",
                "network": "OSS 网络连接失败",
            }.get(code, "本地存储引擎拒绝请求"))
    elif isinstance(exc, sqlite3.Error):
        info = dict(reason="副本数据库操作失败", sqlite=getattr(exc, "sqlite_errorname", "SQLITE_ERROR"))
    elif isinstance(exc, OSError):
        info = dict(reason="本地文件操作失败", errno=exc.errno)
    else:
        info = dict(reason="归档处理异常")
    if key and re.fullmatch("[a-f0-9]{64}", key):
        info["file"] = key[:12]
    return info


class ArchiveFailure(Problem):
    def __init__(self, info):
        self.info = info
        super().__init__(info["reason"])


def load(home, name):
    path = home / name
    return json.loads(protect(path.read_bytes(), True)) if path.exists() else {}


def configure(home, settings):
    values = {k: settings[k] for k in DEFAULT}
    require(type(values["enabled"]) is bool)
    require(
        all(
            type(values[k]) is int for k in ("capacity_mib", "high", "low", "cache_mib")
        )
    )
    require(1 <= values["low"] < values["high"] <= 100)
    require(
        1 <= values["capacity_mib"] <= 2**32
        and 0 <= values["cache_mib"] <= values["capacity_mib"]
    )
    save(home / POLICY, values)


class Blocks:
    """The engine receives the credentials over a private pipe, never via argv."""

    def __init__(self, cfg):
        self.settings = dict(
            bucket=cfg["bucket"],
            region=cfg["region"],
            internal=cfg["internal"],
            namespace=cfg["namespace"],
            key_id=cfg["credentials"]["aws_access_key_id"],
            secret=cfg["credentials"]["aws_secret_access_key"],
        )
        native.storage.call("validate", store=self.settings)

    def put(self, data):
        return native.storage.call(
            "block",
            store=self.settings,
            key=sha256(data).hexdigest(),
            data=base64.b64encode(data).decode("ascii"),
        )

    def get(self, key):
        return base64.b64decode(
            native.storage.call("block", store=self.settings, key=key), validate=True
        )


def provision(home, data):
    # Never copy unrelated settings (model keys, invitations, legacy identities).
    old = load(home, SECRET)
    require(
        not old or (old["bucket"], old["region"]) == (data["bucket"], data["region"]),
        "禁止直接替换已有冷存储桶或区域",
    )
    credentials = {
        k: data["credentials"][k]
        for k in ("aws_access_key_id", "aws_secret_access_key")
    }
    require(all(isinstance(v, str) and v for v in credentials.values()))
    cfg = dict(
        credentials=credentials,
        bucket=data["bucket"],
        region=data["region"],
        internal=data.get("internal", True),
        namespace=old.get("namespace", os.urandom(16).hex()),
        secret=old.get("secret", os.urandom(32).hex()),
    )
    require(type(cfg["internal"]) is bool and cfg["region"])
    Blocks(cfg)
    save(home / SECRET, cfg)


def cache(home, size):
    from index_cache import IndexCache

    return IndexCache(home / "cold-cache", size * MIB)


class Archive:
    def __init__(self, home, store=None):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        cfg = load(home, SECRET)
        self.store = store or Blocks(cfg)
        self.cipher = AESGCM(bytes.fromhex(cfg["secret"]))
        settings = load(home, POLICY) or DEFAULT
        self.cache = cache(home, settings["cache_mib"])

    def seal(self, key, offset, raw):
        nonce = os.urandom(12)
        encrypted = nonce + self.cipher.encrypt(nonce, raw, encode([key, offset]))
        stage = "上传归档块"
        try:
            oid = self.store.put(encrypted)
            stage = "回读归档块"
            if self.store.get(oid) != encrypted:
                raise ArchiveFailure(dict(reason="OSS 回读校验失败"))
        except Exception as exc:
            raise ArchiveFailure(dict(failure(exc), stage=stage, offset=offset, bytes=len(encrypted))) from exc
        return [offset, len(raw), oid]

    def read(self, key, part):
        offset, n, oid = part
        encrypted = self.cache.read(oid, self.store.get)
        raw = self.cipher.decrypt(encrypted[:12], encrypted[12:], encode([key, offset]))
        require(len(raw) == n)
        return raw


def archive_file(path, key, archive):
    # No network IO while holding a SQLite transaction. Re-check every block
    # and the live generation before freeing any pages.
    with db(path, True) as c:
        row = c.execute(
            "SELECT sha,size FROM files WHERE key=? AND path IS NULL", (key,)
        ).fetchone()
    if not row:
        return 0
    sha, skip = row
    offset = 0
    parts = []
    original, payload = sha256(), sha256(sha.encode())
    while True:
        with db(path, True) as c:
            rows = c.execute(
                "SELECT offset,data FROM blobs WHERE key=? AND offset>=? ORDER BY offset LIMIT 16",
                (key, offset),
            ).fetchall()
        if not rows:
            break
        raw = bytearray()
        for pos, block in rows:
            if pos != offset + len(raw) or not block:
                raise ArchiveFailure(dict(reason="本地数据块缺失或偏移不连续", offset=offset + len(raw)))
            raw.extend(block)
        n = max(0, skip - offset)
        payload.update(raw[:n])
        original.update(raw[n:])
        for start in range(0, len(raw), ARCHIVE_CHUNK):
            parts.append(archive.seal(key, offset + start, bytes(raw[start:start + ARCHIVE_CHUNK])))
        offset += len(raw)
    if offset < skip or original.hexdigest() != sha or payload.hexdigest() != key:
        raise ArchiveFailure(dict(reason="数据块或文件摘要不匹配", stage="校验本地原件"))
    with db(path, existing=True) as c:
        c.execute("BEGIN IMMEDIATE")
        if not c.execute(
            "SELECT 1 FROM files WHERE key=? AND sha=? AND path IS NULL", (key, sha)
        ).fetchone():
            return 0
        if (
            c.execute(
                "SELECT sum(length(data)) FROM blobs WHERE key=?", (key,)
            ).fetchone()[0]
            != offset
        ):
            return 0
        c.execute(
            "INSERT OR REPLACE INTO cold VALUES(?,?,?,?,?)",
            (key, sha, skip, json.dumps(parts), int(time.time())),
        )
        c.execute("DELETE FROM blobs WHERE key=?", (key,))
    return offset


def read_original(home, path, args, archive=None):
    offset = args.get("offset", 0)
    require(type(offset) is int and 0 <= offset < 2**62)
    with db(path, True) as c:
        row = c.execute(
            """SELECT f.key,f.sha,f.size,d.blocks FROM files f JOIN refs r USING(key)
            LEFT JOIN cold d USING(key) WHERE f.path IS NULL AND r.oid=?
            AND json_extract(r.value,'$.file_version')=?""",
            (args["object_id"], args["file_version"]),
        ).fetchone()
        require(row and type(args["file_version"]) is int, "原件版本不可用")
        key, sha, skip, manifest = row
        start = skip + offset
        if manifest:
            parts = json.loads(manifest)
            total = parts[-1][0] + parts[-1][1]
        else:
            total = c.execute(
                "SELECT max(offset+length(data)) FROM blobs WHERE key=?", (key,)
            ).fetchone()[0]
            parts = c.execute(
                """SELECT offset,length(data),data FROM blobs WHERE key=? AND offset<?
                AND offset+length(data)>? ORDER BY offset""",
                (key, start + BLOCK, start),
            ).fetchall()
    require(total and (start < total or start == total == skip))
    result = bytearray()
    for part in parts:
        pos, size, data = part
        if pos < start + BLOCK and pos + size > start:
            if manifest:
                archive = archive or Archive(home)
                data = archive.read(key, part)
            result.extend(data[max(0, start - pos) : start + BLOCK - pos])
    require(len(result) == min(BLOCK, total - start))
    with db(path, existing=True) as c:
        require(c.execute("SELECT 1 FROM files WHERE key=?", (key,)).fetchone())
        c.execute("INSERT OR REPLACE INTO heat VALUES(?,?)", (key, int(time.time())))
    return dict(
        sha256=sha,
        size=total - skip,
        offset=offset,
        data=base64.b64encode(result).decode(),
        end=start + len(result) == total,
    )


def volume(root):
    return sum(
        p.stat().st_size for p in root.rglob("*") if p.is_file() and not p.is_symlink()
    )


def inventory(center, candidates=False):
    files = []
    used, cold, history, reclaimable = 0, 0, 0, 0
    with db(center.registry, True) as directory:
        keys = [
            k
            for (k,) in directory.execute("SELECT id FROM libraries WHERE mode!='off'")
        ]
    for lib in keys:
        path = center.path(lib)
        if not path.exists():
            continue
        # Upgrade an existing v1.7 replica before the first maintenance pass.
        with db(path, True) as c:
            exists = c.execute(
                "SELECT 1 FROM sqlite_master WHERE name='cold'"
            ).fetchone()
        if not exists:
            Index(path, existing=True)
        with db(path, True) as c:
            page = c.execute("PRAGMA page_size").fetchone()[0]
            free = c.execute("PRAGMA freelist_count").fetchone()[0]
            used += page * (c.execute("PRAGMA page_count").fetchone()[0] - free)
            reclaimable += page * free
            count, live = c.execute(
                "SELECT count(*),count(f.key) FROM cold LEFT JOIN files f USING(key)"
            ).fetchone()
            cold += live
            history += count - live
            if candidates:
                files.extend(
                    (age, path, key)
                    for key, age in c.execute("""
                    SELECT f.key,coalesce(h.accessed,0) FROM files f LEFT JOIN heat h USING(key)
                    WHERE f.path IS NULL AND NOT EXISTS(SELECT 1 FROM cold d WHERE d.key=f.key)
                    ORDER BY 2,1 LIMIT ?""", (128 + len(center.archive_retries),))
                )
        used += volume(path.with_suffix(".engines"))
    cached = volume(center.home / "cold-cache")
    policy = load(center.home, POLICY) or DEFAULT
    return dict(
        policy=policy,
        connected=(center.home / SECRET).is_file(),
        used=used + cached,
        cached=cached,
        reusable=reclaimable,
        free=shutil.disk_usage(center.replica_dir).free,
        replica_dir=str(center.replica_dir),
        cold=cold,
        history=history,
        **load(center.home, "center-run.bin"),
    ), sorted(files)


def report(home, archived, errors, draining, pinned=False):
    result = dict(
        checked=int(time.time()), failed=bool(errors), draining=draining, pinned=pinned,
        archived=archived, archive_failed=len(errors),
        archive_error=errors[0] if errors else None,
    )
    if errors:
        logging.warning("Center storage archived=%d failed=%d first=%s",
                        archived, len(errors), json.dumps(errors[0], ensure_ascii=False))
    save(home / "center-run.bin", result)
    return result


def maintain(center, archive=None):
    home = center.home
    state, files = inventory(center, True)
    policy = state["policy"]
    if not state["connected"] or not policy["enabled"]:
        return
    cap = policy["capacity_mib"] * MIB
    used = state["used"]
    target = cap * policy["low"] // 100
    trigger = target if state.get("draining") else cap * policy["high"] // 100
    changed = set()
    archived = 0
    errors = []
    retries = center.archive_retries
    if used >= trigger and used > target:
        if state["cached"]:
            cache(home, 0)
            used -= state["cached"]
        # A full batch of bad files must not permanently starve later candidates.
        # Preserve LRU order among untried files, then retry oldest failures first.
        files.sort(key=lambda item: retries.get(item[1:], 0))
        retries = {item[1:]: retries[item[1:]] for item in files if item[1:] in retries}
        for _, path, key in files[:32]:
            if used <= target:
                break
            archive = archive or Archive(home)
            try:
                released = archive_file(path, key, archive)
            except Exception as exc:
                errors.append(failure(exc, key))
                retries[path, key] = time.monotonic()
                continue
            retries.pop((path, key), None)
            if released:
                used -= released
                archived += 1
                changed.add(path)
    draining = bool((errors or changed) and used > target)
    center.archive_retries = retries if draining else {}
    for path in changed:
        with db(path, existing=True) as c:
            c.execute("PRAGMA incremental_vacuum(4096)").fetchall()
    return report(home, archived, errors, draining, not files and used >= cap * policy["high"] // 100)


async def scheduler(center):
    while True:
        if (center.home / SECRET).is_file():
            try:
                await asyncio.to_thread(maintain, center)
            except Exception as exc:
                try:
                    report(center.home, 0, [failure(exc)], True)
                except (OSError, Problem):
                    logging.warning("Cannot save center storage status")
        await asyncio.sleep(30)


def authorize(home, username):
    from federation import state

    # Persist the immutable account ID. Reusing a deleted name grants nothing.
    account = {}
    if username is not None:
        with db(state(home), True) as c:
            row = c.execute("SELECT principal FROM members WHERE name=?",
                            (username.strip().lower(),)).fetchone()
        require(row, "请指定已经加入中心的账号")
        account = dict(principal=row[0])
    save(home / "center-admin.bin", account)


def manage(center, device, args):
    from federation import state

    home = center.home
    principal = load(home, "center-admin.bin").get("principal")
    with db(state(home), True) as c:
        row = c.execute("""SELECT m.name FROM members m JOIN enrollments e USING(principal)
            JOIN devices d ON d.id=e.device WHERE d.id=? AND d.active=1
            AND e.share NOT LIKE 'private:%' AND m.principal=?""", (device, principal)).fetchone()
    require(row, "需要中心管理员账号的有效共享库授权")
    op = args["action"]
    if op == "progress":
        return dict(replicas=center.catalog(managed=True))
    if op == "limits":
        configure(home, args["policy"])
        cache(home, args["policy"]["cache_mib"])
    elif op == "trim":
        cache(home, 0)
    elif op == "pause-replica":
        center.pause_replica(args["workspace_id"], args["paused"])
    elif op in ("revoke", "join-code"):
        hub = Hub(home, center.runtime)
        if op == "join-code":
            return hub.admin(op, {})
        require(args["device_id"] != device)
        hub.admin(op, dict(device_id=args["device_id"]))
    else:
        require(op == "status")
    result = inventory(center)[0]
    result["replicas"] = center.catalog(managed=True)
    with db(state(home), True) as c:
        result["admin_user"] = row[0]
        result["devices"] = [
            dict(
                device_id=d,
                username=u,
                workspace_id=s,
                write=bool(w),
                admin=p == principal and not s.startswith("private:"),
                current=d == device,
            )
            for d, u, s, w, p in c.execute("""SELECT d.id,m.name,e.share,d.can_write,m.principal FROM devices d
                JOIN enrollments e ON d.id=e.device JOIN members m ON e.principal=m.principal WHERE d.active""")
        ]
    return result


def recover(home, path, key, directory, archive=None):
    """Local administrator only. Never use filenames supplied by an origin."""
    with db(path, True) as c:
        record = c.execute(
            "SELECT sha,size,blocks FROM cold WHERE key=?", (key,)
        ).fetchone()
    require(record and directory and directory.is_dir())
    sha, skip, manifest = record
    archive = archive or Archive(home)
    h = sha256()
    offset = 0
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as tmp:
        try:
            for part in json.loads(manifest):
                require(offset == part[0])
                data = archive.read(key, part)
                body = data[max(0, skip - offset) :]
                tmp.write(body)
                h.update(body)
                offset += len(data)
            require(offset >= skip and h.hexdigest() == sha)
            tmp.close()
            # No overwrite, even on a race with another local export.
            os.link(tmp.name, directory / (sha + ".original"))
            return sha
        finally:
            tmp.close()
            Path(tmp.name).unlink(missing_ok=True)


def command(args):
    import replica_store
    try:
        with replica_store.guard(args.home, args.replica_dir is not None):
            return _command(args)
    except (OSError, sqlite3.Error) as exc:
        raise Problem(f"副本存储操作失败 · {exc}") from exc


def _command(args):
    from federation import Center
    from replica_store import migrate

    center = Center(args.home)
    migration = migrate(center, args.replica_dir) if args.replica_dir is not None else None
    if args.admin_user is not None or args.clear_admin:
        authorize(args.home, args.admin_user)
    if args.oss_config:
        provision(args.home, json.loads(args.oss_config.read_bytes()))
    if args.policy:
        configure(args.home, json.loads(args.policy.read_bytes()))
    run = maintain(center) if args.run else None
    result = inventory(center)[0]
    if migration is not None:
        result["migration"] = migration
    result["replicas"] = center.local_status()
    account = load(args.home, "center-admin.bin")
    result["admin_user"] = None
    if account.get("principal"):
        from federation import state
        with db(state(args.home), True) as c:
            row = c.execute("SELECT name FROM members WHERE principal=?", (account["principal"],)).fetchone()
            result["admin_user"] = row[0] if row else None
    elif account.get("device") not in (None, "none"):
        result["admin_migration_required"] = True
    if args.recover:
        require(args.id and args.directory, "需指定 --id 和 --directory")
        result["restored_sha256"] = recover(
            args.home, center.path(args.id), args.recover, args.directory
        )
    elif args.id:
        with db(center.path(args.id), True) as c:
            result["archives"] = [
                dict(key=k, sha256=h, archived=t, current=bool(live))
                for k, h, t, live in c.execute("""SELECT d.key,d.sha,d.archived,f.key FROM cold d
                    LEFT JOIN files f USING(key) ORDER BY d.archived DESC""")
            ]
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if run and run["failed"]:
        raise Problem("本轮归档未全部成功 · " + run["archive_error"]["reason"])
