"""Windows sidecar. Exactly one UTF-8 JSON request over stdin. No command-line keys."""

import ctypes
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile
from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.parse import urlsplit

import win32cred
import pywintypes
from botocore.exceptions import ClientError
from kb_s3 import Bucket, check_digest, require, storage_client
import tiered  # noqa: F401
import resident  # noqa: F401


def atomic(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(json.dumps(value, ensure_ascii=False).encode("utf8"))
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def key(text):
    return hashlib.sha256(text.encode()).hexdigest()


def validate(raw):
    data = {
        k: str(raw.get(k, "")).strip()
        for k in ("account", "provider", "endpoint", "bucket", "region", "prefix")
    }
    if not data["prefix"]:
        data["prefix"] = "hkb-libraries"
    require(
        len(data["account"]) <= 100 and data["provider"] in ("oss", "s3"),
        "请检查账号备注和服务类型。",
    )
    require(
        re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", data["bucket"])
        and ".." not in data["bucket"],
        "请填写正确的桶名称。",
    )
    require(
        re.fullmatch(r"[a-z][a-z0-9-]{1,48}", data["region"]),
        "请填写地域 ID，例如 cn-beijing。",
    )
    require(
        re.fullmatch(r"[\w/-]{1,120}", data["prefix"])
        and all(data["prefix"].split("/")),
        "请使用独立前缀，不能以 / 开头或结尾。",
    )
    internal = raw.get("internal") is True
    if data["provider"] == "oss":
        require("." not in data["bucket"], "OSS 桶名不能包含点号。")
        data["endpoint"] = (
            "https://oss-"
            + data["region"]
            + ("-internal" if internal else "")
            + ".aliyuncs.com"
        )
    else:
        url = urlsplit(data["endpoint"])
        require(
            url.hostname
            and not url.username
            and not url.password
            and not url.query
            and not url.fragment
            and url.path in ("", "/")
            and (
                url.scheme == "https"
                or (url.hostname == "127.0.0.1" and url.scheme == "http")
            ),
            "请填写 HTTPS 端点，不要包括桶名、路径或密钥。",
        )
        data["endpoint"] = data["endpoint"].rstrip("/")
    data["internal"] = internal and data["provider"] == "oss"
    data["cache"] = int(raw.get("cache", 512))
    require(0 <= data["cache"] <= 65536, "缓存范围为 0 至 65536 MiB。")
    return data


def read_credential(target):
    try:
        item = win32cred.CredRead(target, win32cred.CRED_TYPE_GENERIC)
        return json.loads(item["CredentialBlob"].decode("utf-16le"))
    except pywintypes.error as e:
        if e.winerror != 1168:
            raise
        return None


def identity(config):
    return [config[k] for k in ("provider", "endpoint", "bucket", "region", "prefix")]


def perform(req, data, kb):
    action = req["action"]
    if action == "metadata_catalog":
        from metadata_catalog import build

        root = Path(req["root"])
        if not root.is_absolute():
            raise ValueError("请选择本地目录。")
        try:
            # One request per process. Ask Windows to give foreground I/O priority too.
            kernel = ctypes.windll.kernel32
            kernel.GetCurrentProcess.restype = ctypes.c_void_p
            background = bool(
                kernel.SetPriorityClass(
                    ctypes.c_void_p(kernel.GetCurrentProcess()), 0x00100000
                )
            )
            if req.get("git_history") is True:
                from git_catalog import build as git_build
                return git_build(root, data.parent / "catalogs", req["scope"], req.get("limit",50),
                                 req.get("exclude",""), req.get("titles") is True)
            result = build(
                root,
                data.parent / "catalogs",
                req["scope"],
                exclude=req.get("exclude",""),
                discover=req.get("discover") is True,
                large=req.get("large") is True,
                unknown=req.get("unknown") is not False,
                parser_dir=data.parent / "parsers",
                kb=kb,
                allow_model=req.get("allow_model") is True,
                refresh=req.get("refresh") is True,
            )
            result["resources"]["background_mode"] = background
            return result
        except OSError as exc:
            raise ValueError(
                "无法完整读取目录或更新清单，请检查权限与磁盘空间。"
            ) from exc
    data.mkdir(parents=True, exist_ok=True)
    target = "HeteroKB/Storage/" + key(str(data).casefold())[:24]
    saved = read_credential(target)
    if action == "cloud_admin":
        from cloud_sync import perform as admin
        return admin(req, data, kb, saved)
    if action == "forget":
        if saved:
            win32cred.CredDelete(target, win32cred.CRED_TYPE_GENERIC)
        return {"configured": False}
    if action == "save":
        config = validate(req["config"])
        access = req.get("access", "").strip()
        secret = req.get("secret", "").strip()
        if (
            not access
            and not secret
            and saved
            and identity(saved["config"]) == identity(config)
        ):
            access, secret = saved["access"], saved["secret"]
        require(
            1 <= len(access) <= 128
            and 1 <= len(secret) <= 256
            and access.isascii()
            and secret.isascii(),
            "请输入 AccessKey ID 和 Secret。更换连接目标后需重新填写。",
        )
        saved = dict(config=config, access=access, secret=secret)
        win32cred.CredWrite(
            dict(
                Type=win32cred.CRED_TYPE_GENERIC,
                TargetName=target,
                UserName="HeteroKB",
                CredentialBlob=json.dumps(saved, ensure_ascii=False),
                Persist=win32cred.CRED_PERSIST_LOCAL_MACHINE,
            ),
            0,
        )
    if not saved:
        require(action == "status", "请先保存连接。")
        return dict(configured=False)
    config = saved["config"]
    workspace = Path(req["workspace"]).resolve()
    scope = key(json.dumps(identity(config) + [saved["access"]]))
    if config["prefix"] == "hkb-libraries":
        from cloud_sync import prefix_for
        config = dict(config, prefix=prefix_for(workspace.name,key(str(workspace).casefold())[:16]), automatic=True)
    home = data / scope
    home.mkdir(exist_ok=True)
    location = home / (key(str(workspace).casefold()) + ".json")
    counters = home / "usage.json"
    cache = home / "cache"
    state = (
        json.loads(location.read_bytes())
        if location.exists()
        else dict(history=[], active="")
    )
    usage = (
        json.loads(counters.read_bytes())
        if counters.exists()
        else dict(requests=0, upload=0, download=0)
    )
    reply = {}

    def status():
        return dict(
            configured=True,
            connection=scope,
            config=config,
            access_hint="••••" + saved["access"][-4:]
            if len(saved["access"]) > 6
            else "••••",
            state=state,
            usage=usage,
            cache_bytes=sum(
                f.stat().st_size for f in cache.glob("*.kb-block") if f.is_file()
            ),
            **reply,
        )

    if action in ("status", "save"):
        return status()
    require(
        req.get("connection") == scope, "连接已在其他窗口更改，请重新展开对象存储。"
    )
    require(
        action == "select" or req.get("snapshot", "") == state["active"],
        "当前版本已变化，请重新展开对象存储。",
    )
    if action == "clear_cache":
        from index_cache import IndexCache

        IndexCache(cache, 0)
        return status()
    oss = config["provider"] == "oss"
    options = SimpleNamespace(
        bucket=config["bucket"],
        prefix=config["prefix"],
        oss_region=config["region"] if oss else None,
        s3_region=config["region"],
        oss_internal=config["internal"],
        oss_windows_credential=False,
        endpoint=None if oss else config["endpoint"],
        layout="tiered",
        adaptive=req.get("adaptive") is True,
        index_cache=cache,
        cache_mib=config["cache"],
        base=state["active"] or None,
        no_retry=True,
        model_dir=req.get("model_dir") and Path(req["model_dir"]),
    )
    credentials = dict(
        aws_access_key_id=saved["access"], aws_secret_access_key=saved["secret"]
    )
    client = storage_client(options, credentials)

    def measure(name):
        method = getattr(client, name)

        def wrapped(**kw):
            usage["requests"] += 1
            result = method(**kw)
            if name == "get_object":
                usage["download"] += result["ContentLength"]
            if name == "put_object":
                usage["upload"] += len(kw["Body"])
            return result

        setattr(client, name, wrapped)

    for name in ("get_object", "list_objects_v2", "head_object", "put_object"):
        measure(name)
    store = Bucket(options, client)
    active = state["active"]
    try:
        if action in ("test", "usage"):
            params = dict(
                Bucket=store.bucket,
                Prefix=store.prefix,
                MaxKeys=1 if action == "test" else 1000,
            )
            size = count = 0
            for _ in range(1 if action == "test" else 10):
                page = client.list_objects_v2(**params)
                for obj in page.get("Contents", []):
                    size += obj["Size"]
                    count += 1
                if not page.get("IsTruncated"):
                    break
                params["ContinuationToken"] = page["NextContinuationToken"]
            if action == "usage":
                usage["remote"] = dict(
                    size=size,
                    count=count,
                    partial=bool(page.get("IsTruncated")),
                    time=datetime.now(timezone.utc).isoformat(),
                )
        elif action == "publish":
            require(req.get("confirmed") is True, "需要确认上传范围。")
            with tempfile.TemporaryDirectory(dir=home) as tmp:
                info = store.publish(kb, workspace, Path(tmp) / "backup")
            reply["published"] = info
            active = info["snapshot"]
        elif action == "select":
            active = check_digest(req["snapshot"])
            require(store.manifest(active)["version"] == 3, "只支持新版分层快照。")
        elif action in ("search", "read"):
            require(active and req["snapshot"] == active, "当前快照已变化，请刷新。")
            if action == "search":
                text = req["query"].strip()
                require(
                    0 < len(text) <= 512 and not text.startswith("-"),
                    "请输入检索内容。",
                )
                cmd = [
                    "search",
                    text,
                    "--retrieval-mode",
                    "hybrid" if req.get("hybrid") else "lexical",
                    "--top-k",
                    "5",
                    "--limit",
                    "5",
                    "--hops",
                    "0",
                ]
            else:
                require(
                    re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9._:-]{0,159}", req["object_id"])
                    and 0 < int(req["version"]) < 2**63,
                    "引用格式不正确。",
                )
                cmd = [
                    "evidence",
                    "--object-id",
                    req["object_id"],
                    "--file-version",
                    str(req["version"]),
                ]
            with tempfile.TemporaryDirectory(dir=home) as tmp:
                response = store.query(kb, active, cmd, Path(tmp))["result"]
            if action == "read":
                require(response["status"] == "current", "引用失效，请重新检索。")
                reply["evidence"] = response["text"]
            else:
                reply["approximate"] = response.get("approximate", False)
                reply["hits"] = [
                    dict(
                        id=r["object_id"],
                        name=Path(r["source"]["path"]).name,
                        version=r["source"]["version"],
                        excerpt=r["excerpt"][:480],
                    )
                    for r in response["evidence"]
                ]
        else:
            raise ValueError("不支持的存储操作。")
        if action in ("select", "publish"):
            state["history"] = [active] + [s for s in state["history"] if s != active][
                :49
            ]
            state["active"] = active
            atomic(location, state)
        return status()
    finally:
        store.close()
        atomic(counters, usage)


def main():
    if getattr(sys, "frozen", False):
        ctypes.windll.kernel32.SetDllDirectoryW(None)
    try:
        req = json.loads(sys.stdin.buffer.read(65537))
        value = perform(
            req, Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(strict=True)
        )
    except ClientError as err:
        code = err.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        value = {
            "error": f"服务返回 HTTP {code}，请核对地域、密钥与桶权限。统计和连接测试需要列举此前缀。"
        }
    except ValueError as err:
        msg = str(err)
        value = {
            "error": msg
            if msg and "\u4e00" <= msg[0] <= "\u9fff"
            else "快照、配置或数据校验失败。请确认扫描已完成，来源均已启用且原件未变。"
        }
    except ModuleNotFoundError as err:
        value = {"error": "组件缺失，请重新安装。 " + str(err.name)}
    except Exception:
        value = {
            "error": "连接或操作未完成。请检查端点、网络、凭据、模型和工作区。现有快照保持不变。"
        }
    sys.stdout.buffer.write(json.dumps(value, ensure_ascii=False).encode("utf8"))


if __name__ == "__main__":
    main()
