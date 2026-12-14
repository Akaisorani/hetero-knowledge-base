"""One pinned model per compute process. No persistent source views or result cache."""

import json
import os
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

from kb_s3 import require


class Resident:
    def __init__(self, kb):
        self.kb = kb
        self.temp = tempfile.TemporaryDirectory(prefix="kb-worker-")
        self.root = Path(self.temp.name).resolve()
        self.proc = None
        self.starts = 0
        self.identity = None

    def stop(self):
        proc, self.proc = self.proc, None
        if proc is not None:
            proc.kill()
            proc.wait()
            proc.stdout.close()
            try:
                proc.stdin.close()
            except BrokenPipeError:
                pass

    def close(self):
        self.stop()
        self.temp.cleanup()

    def call(self, request, store, originals):
        if self.proc is None or self.proc.poll() is not None:
            self.stop()
            env = {
                k: v
                for k, v in os.environ.items()
                if not k.startswith(("AWS_", "HETEROKB_"))
            }
            env.update(HETEROKB_ARCHIVE_VIEW=str(self.root), HETEROKB_ARCHIVE_BATCH="8")
            self.proc = subprocess.Popen(
                [self.kb, "__archive-worker"],
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
            )
            self.starts += 1
        try:
            data = json.dumps(request, ensure_ascii=False).encode("utf8")
            require(len(data) < 65536, "oversize worker request")
            self.proc.stdin.write(data + b"\n")
            self.proc.stdin.flush()
            return store.response(self.proc, originals, resident=True)
        except BaseException:
            self.stop()
            raise

    def encode(self, profile, question, store):
        if self.identity is not None and self.identity != profile:
            self.stop()
        self.identity = profile
        result, _ = self.call(
            dict(op="encode", question=question, **profile), store, {}
        )
        return result["vector"]

    @contextmanager
    def staging(self, count):
        # Only the worker's private, deterministic leaf paths are authorized in Rust.
        require(1 <= count <= 8, "unsupported batch width")
        try:
            yield self.root
        finally:
            for i in range(count):
                leaf = self.root / f"leaf-{i}"
                if leaf.exists():
                    require(
                        leaf.resolve().parent == self.root, "unexpected staging path"
                    )
                    shutil.rmtree(leaf)

    def search(self, store, question, mode, limit, originals, count):
        request = dict(
            op="search", question=question, mode=mode, count=count, limit=limit
        )
        result, n = self.call(request, store, originals)
        return dict(result=result, originals_read=n)
