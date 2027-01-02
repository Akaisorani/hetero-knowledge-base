"""Build published replica caches off the request path, one library at a time."""
from collections import OrderedDict
from contextlib import contextmanager
import json
import logging
import os
from pathlib import Path
import shutil
import tempfile
import threading

from federated_index import BLOCK, SYNC_RESERVE, db
import native
import replica_engines
import replica_graph
from replica_locks import locked


def generation(c):
    row = c.execute("SELECT stamp FROM state").fetchone()
    return row[0] if row else ""


class _Job:
    def __init__(self, path, stamp):
        self.path = path
        self.stamp = stamp
        self.root = path.with_suffix(".engines")
        self.stop = threading.Event()
        self.handoff = threading.Lock()
        self.worker = native.Worker("__replica", 300, background=True)

    def cancel(self):
        with self.handoff:
            self.stop.set()
            self.worker.interrupt()

    def check(self):
        if self.stop.is_set():
            raise InterruptedError
        if shutil.disk_usage(self.root).free < SYNC_RESERVE + 2 * BLOCK:
            raise OSError("insufficient space")

    def call(self, op, *, frames, **kwargs):
        # The SQLite progress handler also covers long scans that yield no rows.
        def checked():
            for i, frame in enumerate(frames):
                if i % 32 == 0:
                    self.check()
                if self.stop.is_set():
                    raise InterruptedError
                yield frame

        self.check()
        return self.worker.call(op, frames=checked(), **kwargs)

    @contextmanager
    def publish(self):
        # Never run a model, stream rows or recursively delete files under this
        # lock. A foreground query may have built the same cache in parallel.
        with locked(self.path, cancel=self.stop), db(self.path, True) as latest:
            if self.stop.is_set() or generation(latest) != self.stamp:
                raise InterruptedError
            yield

    def vectors(self, sql, stage):
        manifest = self.root / "shards.json"
        cached = json.loads(manifest.read_bytes()) if manifest.exists() else {}
        if cached.get("stamp") == self.stamp:
            parts = cached["parts"]
        else:
            parts = replica_engines.shards(sql, stage, self.stamp)
            with self.publish():
                (stage / manifest.name).replace(manifest)
        directory = self.root / "e5"
        directory.mkdir(exist_ok=True, mode=0o700)
        for prefix, part in parts.items():
            dest = directory / (part + ".lance")
            if dest.exists():
                continue
            temp = stage / dest.name
            replica_engines.build(sql, "e5", prefix, temp, call=self.call)
            with self.publish():
                if not dest.exists():
                    temp.rename(dest)
        valid = set(parts.values())
        with self.publish():
            for old in directory.glob("*.lance"):
                if old.stem not in valid:
                    old.rename(stage / old.name)

    def graph(self, sql, stage):
        dest = self.root / replica_graph.graph_name(self.stamp)
        if dest.exists():
            return
        temp = stage / dest.name
        self.call("build_graph", path=str(temp.resolve()), frames=replica_graph.build(sql))
        with self.publish():
            if not dest.exists():
                temp.rename(dest)
            for old in self.root.glob("*.lbug"):
                if old != dest:
                    old.rename(stage / old.name)

    def run(self):
        with self.worker, db(self.path, True) as sql:
            sql.set_progress_handler(self.stop.is_set, 4096)
            stamp = generation(sql)
            if not stamp or stamp.startswith("partial-") or (self.stamp and stamp != self.stamp):
                return
            self.stamp = stamp
            self.root.mkdir(exist_ok=True, mode=0o700)
            with tempfile.TemporaryDirectory(dir=self.root, prefix=".warm-") as tmp:
                self.check()
                if os.environ.get("HKB_E5_MODEL"):
                    try:
                        self.vectors(sql, Path(tmp))
                    except InterruptedError:
                        raise
                    except Exception as exc:
                        # A missing/incompatible E5 model must not put the
                        # graph build back on the critical path of a query.
                        self.check()
                        logging.warning("联邦向量预构建失败 ID=%s (%s)", self.path.stem, type(exc).__name__)
                        self.worker.interrupt()
                        self.worker.close()
                self.graph(sql, Path(tmp))
        return True

    def prime(self, model):
        # Warm a private process outside all SQLite snapshots and publication
        # locks. A concurrent foreground request can start immediately.
        self.worker = native.Worker("__replica", 60)
        with self.worker:
            if self.stop.is_set() or native.replica.child is not None:
                return
            self.worker.call("embed", profile="e5", text="HKB", model=model)
            with self.handoff:
                if not self.stop.is_set():
                    native.adopt_warm_encoder(self.worker)


class Prebuilder:
    """One low-priority native process, bounded to one queued request per replica."""
    def __init__(self):
        self.pending = OrderedDict()
        self.active = None
        self.closed = False
        self.changed = threading.Condition()
        self.thread = threading.Thread(target=self._run, daemon=True, name="replica-prebuild")
        self.thread.start()

    def schedule(self, path, stamp=None):
        with self.changed:
            if self.closed:
                return
            if self.active and self.active.path == path and not self.active.stop.is_set():
                if not stamp or self.active.stamp == stamp:
                    return
                self.active.cancel()
            self.pending[path] = stamp
            self.changed.notify_all()

    def cancel(self, path):
        with self.changed:
            self.pending.pop(path, None)
            if self.active and self.active.path == path:
                self.active.cancel()
                self.changed.wait_for(lambda: not self.active or self.active.path != path)

    def close(self):
        with self.changed:
            self.closed = True
            self.pending.clear()
            if self.active:
                self.active.cancel()
            self.changed.notify_all()
        self.thread.join()

    def _run(self):
        primed = False
        while True:
            with self.changed:
                self.changed.wait_for(lambda: self.closed or self.pending)
                if self.closed:
                    return
                self.active = job = _Job(*self.pending.popitem(last=False))
            try:
                ready = job.run()
                model = os.environ.get("HKB_E5_MODEL")
                if ready and not primed and model and (Path(model) / "model.onnx").is_file():
                    job.prime(model)
                    primed = not job.stop.is_set()
            except InterruptedError:
                pass
            except Exception as exc:
                if not job.stop.is_set():
                    logging.warning("联邦索引预构建失败 ID=%s (%s)", job.path.stem, type(exc).__name__)
            finally:
                with self.changed:
                    self.active = None
                    self.changed.notify_all()
