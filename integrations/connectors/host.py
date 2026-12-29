"""Connector control plane shared by the CLI and desktop stdio service."""

from concurrent.futures import ThreadPoolExecutor
import re
import os
import shutil
import threading
import time
import uuid

from . import federation, handoff, im_adapters, stream, templates
from .publication import lease, load, save, filename

ONLINE = {"wiki.rest", "wiki.mcp", "wiki.mediawiki"}


def validate(cfg):
    if not isinstance(cfg, dict):
        raise ValueError("expected connector configuration")
    kind = cfg.get("template")
    if kind in ONLINE:
        return federation.validate(cfg)
    if kind == "im.push":
        if cfg.keys() - {"template", "port", "senders", "queue_limit", "adapter"}:
            raise ValueError("unexpected IM setting")
        return stream.validate(cfg)
    if kind == "plugin":
        if cfg.keys() - {"template", "plugin", "source", "every_minutes"}:
            raise ValueError("unexpected plugin setting")
        for key in ("plugin", "source"):
            if not re.fullmatch(r"[\w-][\w.-]{0,127}", cfg.get(key, "")):
                raise ValueError("expected installed plugin ID and source")
        interval = cfg.get("every_minutes", 30)
        if type(interval) is not int or not 1 <= interval <= 10080:
            raise ValueError("invalid interval")
        return dict(cfg, every_minutes=interval)
    return templates.validate(cfg)


def error_message(exc):
    if isinstance(exc, (ValueError, RuntimeError)):
        return str(exc)[:320]
    return type(exc).__name__


class Host:
    def __init__(self, engine):
        self.engine = engine
        self.base = engine.base
        self.listeners = {}
        self.listener_errors = {}
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.stopping = False

    def directory(self, name):
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[\w-]{1,64}", name)
            or name.lower() in {"local", "tasks"}
        ):
            raise ValueError("use 1–64 letters, digits, underscores or hyphens")
        path = self.base / name
        reserved = (
            os.path.isreserved(name)
            if hasattr(os.path, "isreserved")
            else path.is_reserved()
        )
        if path.resolve() != path or reserved:
            raise ValueError("invalid instance directory")
        return path

    def instances(self):
        return sorted(
            p.parent.name
            for p in self.base.glob("*/instance.json")
            if p.parent == self.directory(p.parent.name)
        )

    def instance(self, name):
        row = load(self.directory(name) / "instance.json")
        if not row or row["name"] != name:
            raise ValueError("unknown connector")
        return row

    def summary(self, name):
        path = self.directory(name)
        item = self.instance(name)
        status = load(path / "status.json", {})
        meta = load(path / "manifest.json", {})
        status.update(
            {key: meta[key] for key in ("source_id", "generation") if key in meta}
        )
        status["objects"] = len(meta.get("files", {}))
        if item["config"]["template"] == "im.push":
            status.update(stream.status(path))
            if name in self.listener_errors:
                status["listen_error"] = self.listener_errors[name]
            if name in self.listeners:
                status["url"] = self.listeners[name].url
                if getattr(self.listeners[name], "error", None):
                    status["listen_error"] = self.listeners[name].error
        return dict(item, **status)

    def checked(self, config):
        cfg = validate(config)
        if "adapter" in cfg:
            im_adapters.resolve(self.base, cfg)
        return cfg

    def control(self, op, name, config=None):
        path = self.directory(name)
        with self.lock, lease(path):
            if op == "add":
                if any(p.name != "writer.lock" for p in path.iterdir()):
                    raise ValueError("instance already exists")
                row = dict(name=name, config=self.checked(config), enabled=True)
            else:
                row = self.instance(name)
                row["enabled"] = op == "resume"
            save(path / "instance.json", row)
            if not row["enabled"] and name in self.listeners:
                self.listeners.pop(name).close()
            self.listener_errors.pop(name, None)
            if op == "remove":
                manifest = self.engine.recover(path)
                registered = self.engine.registration(path / "input")
                if registered:
                    if manifest and manifest["source_id"] != registered["source_id"]:
                        raise ValueError("registration changed")
                    with self.engine.publisher:
                        self.engine.call(
                            "source-remove",
                            "--source-id",
                            registered["source_id"],
                            "--data-dir",
                            self.engine.workspace,
                            timeout=1800,
                        )
                (path / "instance.json").unlink()
            if op == "resume":
                save(path / "status.json", {})
            self.wake.set()
        if op == "remove":
            # Only instance-owned files are removed; external content is never modified.
            shutil.rmtree(path)
            return dict(removed=name)
        return self.summary(name)

    def run(self, name, rebuild=False, scheduled=False):
        directory = self.directory(name)
        with lease(directory):
            row = self.instance(name)
            if not row["enabled"]:
                raise ValueError("connector paused")
            cfg = row["config"]
            if cfg["template"] in ONLINE:
                raise ValueError("online sources are queried on demand")
            last = load(directory / "status.json", {})
            if scheduled and last.get("next_run", 0) > time.time():
                return
            try:
                result = self.engine.sync(directory, cfg, rebuild)
            except Exception as exc:
                failures = min(last.get("failures", 0) + 1, 10)
                last.update(
                    error=error_message(exc),
                    failures=failures,
                    next_run=time.time() + min(300, 2**failures),
                )
                save(directory / "status.json", last)
                raise
            interval = 1 if cfg["template"] == "im.push" else cfg["every_minutes"] * 60
            now = time.time()
            save(
                directory / "status.json",
                dict(last_success=now, next_run=now + interval),
            )
            return result

    def tick(self, pool, jobs):
        with self.lock:
            for name in list(jobs):
                if jobs[name].done():
                    jobs.pop(name)
            names = set(self.instances())
            for name in list(self.listeners):
                row = load(self.directory(name) / "instance.json", {})
                if name not in names or not row.get("enabled"):
                    self.listeners.pop(name).close()
            for name in sorted(names - jobs.keys()):
                # A CLI client may remove an instance between listing and dispatch.
                row = load(self.directory(name) / "instance.json")
                if not row:
                    continue
                cfg = row["config"]
                path = self.directory(name)
                if not row["enabled"] or cfg["template"] in ONLINE:
                    continue
                state = load(path / "status.json", {})
                if cfg["template"] == "im.push":
                    if name not in self.listeners:
                        try:
                            self.listeners[name] = (
                                im_adapters.listen(self.base,path,cfg)
                                if "adapter" in cfg else stream.listen(path,cfg)
                            )
                            self.listener_errors.pop(name, None)
                        except Exception as exc:
                            self.listener_errors[name] = error_message(exc)
                    if (
                        not (path / "pending.json").exists()
                        and not stream.status(path)["pending"]
                    ):
                        continue
                if state.get("next_run", 0) <= time.time():
                    jobs[name] = pool.submit(self.run, name, scheduled=True)

    def serve(self):
        # One scheduler owns listeners and serializes index writes for a workspace.
        jobs = {}
        with lease(self.base), ThreadPoolExecutor(max_workers=4) as pool:
            try:
                while not self.stopping:
                    self.wake.clear()
                    self.tick(pool, jobs)
                    self.wake.wait(1)
            finally:
                for future in jobs.values():
                    future.cancel()
                for listener in self.listeners.values():
                    listener.close()

    def online(self, selected):
        sources = {}
        if not isinstance(selected, list) or not selected:
            raise ValueError("select an online source")
        for name in selected:
            row = self.instance(name)
            if not row["enabled"] or row["config"]["template"] not in ONLINE:
                raise ValueError("online source unavailable")
            sources[name] = row["config"]
        return sources

    def dispatch(self, request):
        op = request["op"]
        name = request.get("name")
        if op == "list":
            with self.lock:
                return {"instances": [self.summary(n) for n in self.instances()]}
        if op in ("add", "pause", "resume", "remove"):
            return self.control(op, name, request.get("config"))
        if op in ("run", "rebuild"):
            return self.run(name, rebuild=op == "rebuild")
        if op == "install-im":
            return im_adapters.install(self.base, request["package"], request.get("sha256"))
        if op == "preview":
            config = self.checked(request["config"])
            if config["template"] in ONLINE or config["template"] == "im.push":
                return dict(
                    config=config,
                    mode="on_demand" if config["template"] in ONLINE else "listener",
                )
            rows = self.engine.pull(config, {}, preview=True)["upserts"]
            return dict(
                config=config, sample=[dict(r, text=r["text"][:320]) for r in rows[:3]]
            )
        if op == "plan":
            description = request["description"]
            payload = templates.plan_request(description)
            provider = handoff.im_provider(description)
            if provider and not templates.URL.search(description):
                return dict(planner="local",config=dict(template="custom",description=description,
                                                       capability="push",provider=provider))
            if not request.get("local"):
                try:
                    candidate = self.engine.call(
                        "__connector-plan", payload=payload, timeout=38
                    )
                    return dict(
                        planner="llm",
                        config=templates.validate_plan(candidate, description),
                    )
                except Exception:
                    pass
            return dict(planner="local", config=templates.local_plan(description))
        if op == "export":
            destination = (
                request.get("destination")
                or self.base.parent.parent / "connector-tasks" / uuid.uuid4().hex
            )
            return handoff.export_task(
                request["description"], destination, request.get("capability", "pull")
            )
        if op == "develop":
            return handoff.invoke_agent(request["destination"], request["agent"])
        if op == "search":
            sources = self.online(request.get("sources"))
            query = request["query"]

            def local():
                result = self.engine.call(
                    "search",
                    query,
                    "--data-dir",
                    self.engine.workspace,
                    "--top-k",
                    str(request.get("limit", 10)),
                    timeout=25,
                )
                mappings = {}
                for n in self.instances():
                    manifest = load(self.directory(n) / "manifest.json", {})
                    for item in manifest.get("files", {}).values():
                        mappings[(manifest["source_id"], filename(item))] = item
                for hit in result["evidence"]:
                    src = hit.get("source", {})
                    item = mappings.get(
                        (
                            src.get("source_id"),
                            str(src.get("path")).replace("\\", "/").split("/")[-1],
                        )
                    )
                    if item:
                        hit.update(
                            title=item["title"],
                            locator=item["locator"],
                            revision=item["revision"],
                        )
                return result

            return federation.search(
                sources,
                query,
                local=local if request.get("include_local", True) else None,
                limit=request.get("limit", 10),
            )
        if op == "read":
            citation = request["citation"]
            return federation.read(self.online([citation["source_id"]]), citation)
        raise ValueError("unknown connector command")
