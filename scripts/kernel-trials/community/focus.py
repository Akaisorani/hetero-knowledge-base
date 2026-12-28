"""Second-pass PG evidence adapter. Use the same release HKB reader across questions."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import lru_cache
import json
from pathlib import Path
import re
import subprocess
import sys
from threading import local, Timer
import time

from prepare import ARCHIVE, save
from retrieve import Lookup, functions, owner


def builtins(question, catalog):
    """Use SQL type hints before limiting overloads; aggregates have placeholder prosrc."""
    calls = set(re.findall(r"([a-z_][a-z_0-9]*)\s*\(", question.lower(), re.ASCII))
    types = set(re.findall(r"[a-z][a-z_0-9]*", question.lower()))
    aliases = []
    for row in re.findall(r"\{([^{}]*)\}", catalog):
        attrs = dict(re.findall(r"(\w+) => '([^']*)'", row))
        name = attrs.get("proname")
        if name not in calls:
            continue
        symbol = attrs.get("prosrc", "")
        if symbol == "aggregate_dummy":
            symbol = name + "_transfn"
        if not re.fullmatch("[a-zA-Z_][a-zA-Z_0-9]+", symbol):
            continue
        params = attrs.get("proargtypes", "").split()
        score = len(types.intersection(params))
        aliases.append((score, symbol))
    return list(dict.fromkeys(s for _, s in sorted(aliases, key=lambda item: -item[0])))[:3]


class WorkerLookup(Lookup):
    def __init__(self, kb, root):
        super().__init__(kb, root)
        self.local = local()
        self.workers = []

    @contextmanager
    def pool(self):
        try:
            with ThreadPoolExecutor(max_workers=3) as pool:
                yield pool
        finally:
            for process in self.workers:
                process.stdin.close()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                process.stdout.close()

    @lru_cache(maxsize=128)
    def search(self, part, term):
        if not hasattr(self.local, "process"):
            process = subprocess.Popen([self.kb, "__desktop-read"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            self.workers.append(process)
            self.local.process = process
        process = self.local.process
        base = self.root / str(part)
        args = ["search", term, "--data-dir", str(base / "db"), "--retrieval-mode",
                "lexical", "--hops", "0", "--top-k", "12"]
        timeout = Timer(60, process.kill)
        timeout.start()
        try:
            process.stdin.write(json.dumps(args).encode() + b"\n")
            process.stdin.flush()
            reply = json.loads(process.stdout.readline())
        finally:
            timeout.cancel()
        data = reply["ok"]
        if data["missing_objects"] or data["stale_sources"] or data["retrieval_mode"] != "lexical":
            raise ValueError("unverified lookup")
        for hit in data["evidence"]:
            src = hit["source"]
            name = Path(src["path"]).relative_to(base / "src").as_posix()
            if self.index["files"][name] != [part, src["file_hash"]]:
                raise ValueError("file mismatch")
            hit["relative"] = name
        return data["evidence"]

    def focused(self, text, source, pool):
        raw = self.packet(text, source, pool)
        names = builtins(text, (source / "src/include/catalog/pg_proc.dat").read_text("utf8"))
        parts = sorted({p for k, (p, _) in self.index["files"].items() if k.startswith("src/backend/")})
        jobs = [(part, name) for name in names for part in parts]
        entries = {}
        for (part, symbol), hits in zip(jobs, pool.map(lambda pair: self.search(*pair), jobs)):
            for hit in hits:
                path = hit["relative"]
                if not path.startswith("src/backend/") or not path.endswith(".c"):
                    continue
                lines = self.original(part, path)
                defs = functions("\n".join(lines))
                src = hit["source"]
                for i in range(src["start_line"]-1, min(src["end_line"], len(lines))):
                    if symbol not in lines[i]:
                        continue
                    # Follow a thin SQL wrapper into its same-file worker.
                    fn = owner(defs, i)
                    if not (fn == symbol or fn.startswith(symbol + "_")):
                        continue
                    for j in range(i, min(i+12, len(lines))):
                        if lines[j].startswith("}"):
                            break
                        call = re.search(r"\b(" + re.escape(symbol) + r"_(?:internal|worker))\s*\(", lines[j])
                        if call and call[1] != fn:
                            target = next((n for n, s in defs if s == call[1]), None)
                            if target is not None:
                                fn, i = call[1], target
                                break
                    entries.setdefault((path, fn), dict(site=f"{path}:{fn}:{i+1}",
                        excerpt=" ".join(s.strip() for s in lines[i:i+4])[:220],
                        object_id=hit["object_id"], version=src["version"],
                        anchor=[src["start_line"], src["end_line"]]))
        chosen = list(entries.values())[:2]
        seen = {row["site"].rsplit(":", 1)[0] for row in chosen}
        chosen.extend(row for row in raw["rows"] if row["site"].rsplit(":", 1)[0] not in seen)
        return dict(queries=list(dict.fromkeys(raw["queries"] + names)), rows=chosen[:5])


def prepare(kb, index, batch):
    root = (batch.parent / "source").resolve()
    questions = json.loads((batch / "questions.json").read_bytes())
    started = time.monotonic()
    lookup = WorkerLookup(kb.resolve(), index)
    if lookup.index["archive"] != ARCHIVE:
        raise ValueError("wrong archive")
    with lookup.pool() as pool:
        results = {k: lookup.focused(v, root, pool) for k, v in questions.items()}
    seconds = round(time.monotonic()-started, 3)
    save(batch / "retrieved.json", dict(seconds=seconds, results=results))
    for arm in ("kb", "direct"):
        folder = batch / arm
        folder.mkdir()
        hints = {k: "\n".join(f"{r['site']} | {r['excerpt']}" for r in v["rows"]) for k, v in results.items()}
        save(folder / "session.json", dict(questions=questions, root=str(root), hints=hints if arm == "kb" else {}))
    print(batch.name, seconds, flush=True)


if __name__ == "__main__":
    prepare(*map(Path, sys.argv[1:]))
