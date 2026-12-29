"""Local-only stdio transport to the bundled Rust engine. No network listener."""

import atexit
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

_runtime = None


def configure(runtime):
    global _runtime
    with replica.lock, control.lock, storage.lock, sync.lock:
        for worker in (replica, control, storage, sync):
            worker.close()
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
    def __init__(self, command, seconds):
        self.lock = threading.RLock()
        self.child = None
        self.command = command
        self.seconds = seconds
        atexit.register(self.close)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        atexit.unregister(self.close)
        self.close()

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
                self.child = subprocess.Popen(
                    command_line(self.command),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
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
call = replica.call
