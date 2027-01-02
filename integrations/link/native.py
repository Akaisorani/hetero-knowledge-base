"""Local-only stdio transport to the bundled Rust engine. No network listener."""

import atexit
from collections import OrderedDict
from concurrent.futures import Future
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

_runtime = None


def configure(runtime):
    global _runtime
    close_workers()
    _runtime = Path(runtime).resolve()


def command_line(command):
    root = _runtime
    if root is None:
        if os.environ.get("HKB_RUNTIME"):
            root = Path(os.environ["HKB_RUNTIME"])
        elif getattr(sys, "frozen", False):
            root = Path(sys.executable).parent.parent
        elif Path(sys.argv[0]).name == "kb-link":
            root = Path(sys.argv[0]).resolve().parent
        else:
            root = Path(__file__).resolve().parents[2] / "target/release"
    root = root.resolve()
    if command == "__center":
        if os.name != "nt" and (root / "bin/kb").is_file():
            root = root / "bin"
        return [str(root / ("kb-center.exe" if os.name == "nt" else "kb-center"))]
    return [str(root / ("kb.exe" if os.name == "nt" else "kb")), command]


class Rejected(RuntimeError):
    def __init__(self, reason=None):
        super().__init__("Local request rejected")
        self.reason = reason


class Worker:
    def __init__(self, command, seconds, *, background=False):
        self.lock = threading.RLock()
        self.child = None
        self.command = command
        self.seconds = seconds
        self.background = background
        atexit.register(self.close)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        atexit.unregister(self.close)
        self.close()

    def interrupt(self):
        # Do not wait on self.lock: the owner may be blocked on a pipe read.
        proc = self.child
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass

    def close(self):
        with self.lock:
            p, self.child = self.child, None
            if p is not None:
                try:
                    p.stdin.close()
                    p.wait(timeout=3)
                except (OSError, subprocess.TimeoutExpired):
                    p.kill()
                    p.wait()
                finally:
                    p.stdout.close()

    def call(self, op, *, frames=(), receive=None, **args):
        """Only called with locally constructed actions. Failed requests never replay."""
        with self.lock:
            if self.child is None or self.child.poll() is not None:
                self.close()
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                env = None
                if self.background:
                    env = dict(os.environ, KB_DESKTOP_WORK="eco", KB_SCAN_THREADS="1",
                               RAYON_NUM_THREADS="1", OMP_NUM_THREADS="1", TOKIO_WORKER_THREADS="1")
                    flags |= getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
                self.child = subprocess.Popen(
                    command_line(self.command),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    creationflags=flags, env=env,
                )
                if self.background and hasattr(os, "setpriority"):
                    try:
                        os.setpriority(os.PRIO_PROCESS, self.child.pid, 10)
                    except OSError:
                        pass
            proc = self.child

            def send(data):
                proc.stdin.write(
                    json.dumps(
                        data, ensure_ascii=False, allow_nan=False, separators=(",", ":")
                    ).encode("utf8")
                    + b"\n"
                )

            timeout = threading.Timer(self.seconds, proc.kill)
            timeout.daemon = True
            timeout.start()
            try:
                send(dict(op=op, **args))
                for frame in frames:
                    send(frame)
                proc.stdin.flush()
                while True:
                    line = proc.stdout.readline()
                    if not line:
                        raise RuntimeError("Local replica worker stopped during " + op)
                    message = json.loads(line)
                    if "error" in message:
                        raise Rejected(message.get("reason"))
                    if "result" in message:
                        return message["result"]
                    if receive is None:
                        raise RuntimeError("Unexpected replica frame")
                    receive(*message["row"])
            except Rejected:
                raise
            except BaseException:
                proc.kill()
                self.close()
                raise
            finally:
                timeout.cancel()


# A cold archive request must never hold up authorization or local retrieval.
replica = Worker("__replica", 300)
control = Worker("__center", 15)
storage = Worker("__center", 75)
sync = Worker("__center", 300)
_export = Worker("__replica", 300, background=True)
# At most two model-bearing foreground processes. Workers start on first
# native operation, so sequential searches keep reusing the same E5 model.
_readers = (replica, Worker("__replica", 300))
_available = threading.Condition()
_busy = set()
_current = threading.local()


def close_workers():
    for worker in (*_readers, _export, control, storage, sync):
        worker.close()
    with _vector_lock:
        _vectors.clear()


@contextmanager
def foreground():
    """Pin open_graphs/adjacent/close_graphs to the same process."""
    if hasattr(_current, "worker"):
        yield
        return
    with _available:
        _available.wait_for(lambda: len(_busy) < len(_readers))
        worker = next(w for w in _readers if w not in _busy)
        _busy.add(worker)
    try:
        _current.worker = worker
        with worker.lock:
            yield
    finally:
        del _current.worker
        with _available:
            _busy.remove(worker)
            _available.notify()


def call(op, **kwargs):
    if op == "export":
        return _export.call(op, **kwargs)
    with foreground():
        return _current.worker.call(op, **kwargs)


_vector_lock = threading.Lock()
_vectors = OrderedDict()
_inflight = {}


def query_vector(profile, text, model):
    """Share only the query encoding, never library hits or authorization."""
    key = (profile, model, hashlib.sha256(text.encode()).digest())
    with _vector_lock:
        now = time.monotonic()
        while _vectors and next(iter(_vectors.values()))[0] <= now:
            _vectors.popitem(last=False)
        if key in _vectors:
            return _vectors[key][1]
        future = _inflight.get(key)
        if future is None:
            future = _inflight[key] = Future()
            owner = True
        else:
            owner = False
    if not owner:
        return future.result()
    try:
        result = call("embed", profile=profile, text=text, model=model)
        with _vector_lock:
            _vectors[key] = (time.monotonic() + 10, result)
            if len(_vectors) > 32:
                _vectors.popitem(last=False)
        future.set_result(result)
        return result
    except BaseException as exc:
        future.set_exception(exc)
        raise
    finally:
        with _vector_lock:
            del _inflight[key]


def adopt_warm_encoder(worker):
    # A query may already have started the primary. Never make it wait for
    # speculative model loading or replace an existing process.
    if replica.lock.acquire(blocking=False):
        try:
            if replica.child is None and worker.child is not None:
                replica.child, worker.child = worker.child, None
        finally:
            replica.lock.release()
