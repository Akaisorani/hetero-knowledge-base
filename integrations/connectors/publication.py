"""Keep one registered root per instance. The engine commits the manifest digest."""

from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time


def encode(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()


def digest(data):
    return sha256(data).hexdigest()


def load(path, default=None):
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        return default


def write(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            os.replace(f.name, path)
        finally:
            f.close()
            Path(f.name).unlink(missing_ok=True)


def save(path, value):
    write(path, encode(value))


@contextmanager
def lease(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / "writer.lock").open("a+b") as f:
        try:
            if os.name == "nt":
                import msvcrt

                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError("connector is busy") from None
        yield


def path_key(path):
    return os.path.normcase(str(Path(str(path).removeprefix("\\\\?\\")).resolve()))


class Engine:
    def __init__(self, kb, workspace, home, model=None, test=False):
        self.kb = Path(kb).resolve(strict=True)
        self.workspace = Path(workspace).resolve()
        self.publisher = threading.Lock()
        self.plugins = Path(home).resolve() / "plugins"
        self.base = (
            Path(home).resolve() / "connectors" / digest(path_key(workspace).encode())
        )
        if self.base.is_relative_to(self.workspace) or self.workspace.is_relative_to(
            self.base
        ):
            raise ValueError("connector storage must be outside the workspace")
        self.model = (
            ["--embedding", "test"]
            if test
            else ["--model-dir", Path(model).resolve()]
            if model
            else []
        )

    def call(self, *args, payload=None, timeout=120):
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.upper().startswith(
                ("HKB_WIKI_", "HKB_IM_", "HETEROKB_IM_", "HKB_CONNECTOR_")
            )
        }
        result = subprocess.run(
            [self.kb, *args],
            input=encode(payload) if payload else b"",
            capture_output=True,
            timeout=timeout,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode:
            reason = result.stderr.decode("utf8", "replace").strip().splitlines()
            raise RuntimeError((reason or ["engine error"])[0][:300])
        return json.loads(result.stdout)

    def registration(self, root):
        if (self.workspace / ".knowledge-workspace").exists():
            for row in self.call("sources", "--data-dir", self.workspace)["sources"]:
                if path_key(row["root"]) == path_key(root):
                    return row
        return {}

    def plugin_pull(self, config, old, *, preview=False):
        name = config["plugin"]

        def active():
            plugin = self.call("plugin", "list", self.plugins).get(name)
            if not plugin or not plugin.get("active") or not plugin.get("enabled", True):
                raise ValueError("install and enable the source plugin first")
            return plugin["versions"][plugin["active"]]["source"]["sha256"]

        def request(op, *args):
            return self.call(
                "plugin",
                op,
                self.plugins,
                name,
                self.workspace,
                config["source"],
                *args,
            )

        package = active()
        previous = old.get("state", {})
        page = {}
        if previous.get("snapshot") and previous.get("package") == package:
            page = request("changes", previous["snapshot"])
        if page.get("status") == "ok":
            objects, removed = page["upserts"], page["removed"]
        else:
            page = request("enumerate")
            objects = page["objects"]
            removed = sorted(set(old.get("files", {})) - {o["id"] for o in objects})
        rows = []
        budget = 128 * 1024 * 1024
        for item in objects[:3] if preview else objects:
            prior = old.get("files", {}).get(item["id"], {})
            if prior.get("revision") == item["revision"] and package == previous.get(
                "package"
            ):
                if any(prior.get(k) != v for k, v in item.items()):
                    raise ValueError("metadata changed without a new revision")
                continue
            document = request("open", item["id"], item["revision"])
            if document["object"] != item:
                raise ValueError("plugin object changed during open")
            budget -= len(document["text"].encode())
            if budget < 0:
                raise ValueError("plugin text budget exceeded")
            rows.append(dict(item, text=document["text"]))
        if active() != package:
            raise ValueError("plugin changed while reading source")
        return dict(
            upserts=rows,
            removed=removed,
            state={"package": package, "snapshot": page["snapshot"]},
        )

    def pull(self, config, old, preview=False):
        if config["template"] == "plugin":
            return self.plugin_pull(config, old, preview=preview)
        from . import templates

        return templates.pull(config, old.get("state"))

    def recover(self, directory):
        """Reconcile a lost response without publishing a second generation."""
        pending = directory / "pending.json"
        root = directory / "input"
        prior = directory / "prior"
        staged = directory / "stage"
        manifest = directory / "manifest.json"
        if pending.exists():
            proposed = load(pending)
            registered = self.registration(root)
            if registered.get("connector_commit") == digest(encode(proposed)):
                self.finish(
                    directory,
                    proposed,
                    registered["source_id"],
                    registered["last_success_generation"],
                )
            else:
                if prior.exists():
                    if root.exists():
                        shutil.rmtree(root)
                    prior.rename(root)
                pending.unlink()
        for temporary in (prior, staged):
            if temporary.exists():
                shutil.rmtree(temporary)
        return load(manifest, {})

    def finish(self, directory, proposed, source, generation):
        if "watermark" in proposed:
            from . import stream

            stream.commit(directory, proposed["watermark"])
        save(
            directory / "manifest.json",
            dict(
                proposed,
                source_id=source,
                generation=generation,
                receipt=digest(encode(proposed)),
            ),
        )
        (directory / "pending.json").unlink()
        if (directory / "prior").exists():
            shutil.rmtree(directory / "prior")

    def sync(self, directory, config, rebuild=False):
        old = self.recover(directory)
        root, stage = directory / "input", directory / "stage"
        root.mkdir(exist_ok=True)
        if old:
            row = self.registration(root)
            if not row.get("enabled") or row.get("source_id") != old["source_id"]:
                raise ValueError("source removed or disabled; check registration")
            if not rebuild and row.get("connector_commit") != old["receipt"]:
                raise ValueError("connector checkpoint mismatch")
            if not rebuild and "files" in old:
                for item in old["files"].values():
                    source = root / filename(item)
                    if (
                        not source.is_file()
                        or source.is_symlink()
                        or digest(source.read_bytes()) != item["digest"]
                    ):
                        raise ValueError("managed input changed; rebuild required")
        stage.mkdir()
        if config["template"] == "im.push":
            from . import stream

            watermark = stream.prepare(
                directory, stage, config, previous=None if rebuild else root
            )
            if watermark is None:
                shutil.rmtree(stage)
                return {"changed": False, "generation": old.get("generation")}
            proposed = {"watermark": watermark}
        else:
            delta = self.pull(config, {} if rebuild else old)
            files = {} if rebuild else dict(old.get("files", {}))
            for key in delta["removed"]:
                files.pop(key, None)
            for row in delta["upserts"]:
                key = row["id"]
                content = row["text"].encode()
                item = {k: v for k, v in row.items() if k != "text"}
                item["digest"] = digest(content)
                if (
                    key in files
                    and files[key]["revision"] == row["revision"]
                    and files[key] != item
                ):
                    raise ValueError("different contents for an existing revision")
                files[key] = item
                write(stage / filename(item), content)
            proposed = {"state": delta["state"], "files": files}
            if (
                not rebuild
                and old
                and all(old.get(k) == v for k, v in proposed.items())
            ):
                shutil.rmtree(stage)
                return {"changed": False, "generation": old["generation"]}
            for item in files.values():
                path = stage / filename(item)
                if not path.exists():
                    source = root / path.name
                    try:
                        os.link(source, path)
                    except OSError:
                        shutil.copy2(source, path)
        # Network reads and IM batch preparation can overlap. Only swap roots
        # and advance the workspace's generation under the publication lock.
        with self.publisher:
            return self.publish(directory, proposed, old)

    def publish(self, directory, proposed, old):
        root, stage = directory / "input", directory / "stage"
        proposed["run_ns"] = time.time_ns()
        save(directory / "pending.json", proposed)
        args = [
            "ingest",
            "--root",
            root,
            "--data-dir",
            self.workspace,
            "--connector-commit",
            digest(encode(proposed)),
        ]
        if old:
            args.extend(["--expected-source-id", old["source_id"]])
        try:
            # Adding another instance must not switch the existing workspace model.
            if (
                self.model
                and not old
                and (
                    not (self.workspace / ".knowledge-workspace").exists()
                    or self.call("status", "--data-dir", self.workspace).get(
                        "active_generation"
                    )
                    is None
                )
            ):
                args.extend(self.model)
            root.rename(directory / "prior")
            stage.rename(root)
            report = self.call(*args, timeout=1800)
        except Exception:
            self.recover(directory)
            raise
        self.finish(directory, proposed, report["source_id"], report["generation"])
        return dict(
            changed=not report["reused_generation"],
            generation=report["generation"],
            source_id=report["source_id"],
            scan=report["scan"],
        )


def filename(item):
    return digest(item["id"].encode()) + (
        ".md" if item["media_type"] == "text/markdown" else ".txt"
    )
