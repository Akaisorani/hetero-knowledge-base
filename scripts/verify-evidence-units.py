"""Compare identical questions at fixed five citations * 480 characters.
Run following bench-modal-public.py hybrid. pages-linked is a fresh index of the same pages.
"""

import json
import os
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

kb = Path(sys.argv[1]).resolve()
lab = Path(sys.argv[2]).resolve()
questions = json.loads((lab / "hybrid.json").read_text(encoding="utf8"))[:32]


def norm(s):
    return " " + " ".join(re.findall(r"\w+", s.lower())) + " "


def evaluate(index, links):
    env = dict(
        os.environ, KB_ENGINE_MANIFESTS="[]", KB_EVIDENCE_LINKS="on" if links else "off"
    )
    ms = []
    compiled = set()
    direct = set()
    enriched = set()
    coverage = set()
    top3 = set()
    full = {}
    with subprocess.Popen([kb, "__desktop-read"], env=env, stdin=-1, stdout=-1) as proc:

        def request(cmd):
            proc.stdin.write((json.dumps(cmd) + "\n").encode())
            proc.stdin.flush()
            result = json.loads(proc.stdout.readline())
            if "error" in result:
                raise RuntimeError(result["error"])
            return result["ok"]

        directory = str(lab / index)
        docs = request(
            [
                "sql",
                "--query",
                "SELECT object_id,file_version,filename,excerpt FROM knowledge.current_objects",
                "--data-dir",
                directory,
                "--mode",
                "analyzed",
                "--timeout-ms",
                "90000",
            ]
        )["rows"]
        labels = {d["object_id"]: d for d in docs}
        for i, q in enumerate(questions):
            prefix = f"t{i:02d}-"
            target = norm(q["answer-text"])
            if any(
                d["filename"].startswith(prefix) and target in norm(d["excerpt"])
                for d in docs
            ):
                coverage.add(i)
            start = time.perf_counter()
            reply = request(
                [
                    "search",
                    q["question"],
                    "--data-dir",
                    directory,
                    "--retrieval-mode",
                    "prepared",
                    "--top-k",
                    "5",
                    "--hops",
                    "0",
                ]
            )
            rows = reply["evidence"][:5]
            ms.append(1000 * (time.perf_counter() - start))

            def hit(items):
                return any(
                    labels[k]["filename"].startswith(prefix) and target in norm(t[:480])
                    for k, t in items[:5]
                )

            ctx = reply["context"]
            assert ctx["bytes"] <= 4800
            if hit([(c["object_id"], c["excerpt"]) for c in ctx["citations"]]):
                compiled.add(i)
            hits = [(r["object_id"], r["excerpt"]) for r in rows]
            if hit(hits):
                direct.add(i)
            if hit(hits[:3]):
                top3.add(i)
            proposals = []
            for row in rows[:2]:
                prep = row.get("preparation") or {}
                if prep.get("kind") != "linked_row":
                    continue
                for peer in prep.get("summary_quotes", [])[1:]:
                    d = labels[peer["object_id"]]
                    assert d["filename"] == labels[row["object_id"]]["filename"]
                    assert d["file_version"] == peer["file_version"]
                    oid = peer["object_id"]
                    if oid not in full:
                        full[oid] = json.loads(
                            subprocess.check_output(
                                [
                                    kb,
                                    "evidence",
                                    "--data-dir",
                                    directory,
                                    "--object-id",
                                    oid,
                                    "--file-version",
                                    str(peer["file_version"]),
                                ],
                                env=env,
                            )
                        )
                    record = full[oid]
                    assert record["status"] == "current"
                    assert (
                        peer["excerpt"]
                        == record["text"]
                        .encode()[peer["start_byte"] : peer["end_byte"]]
                        .decode()
                    )
                    if not any(
                        k == oid and norm(peer["excerpt"]) in norm(t)
                        for k, t in hits[:3] + proposals
                    ):
                        proposals.append((oid, peer["excerpt"]))
            if hit(hits[:3] + proposals + hits[3:]):
                enriched.add(i)
        proc.stdin.close()
    print(
        index,
        links,
        len(docs),
        len(coverage),
        "top3",
        len(top3),
        "direct",
        len(direct),
        "with linked slots",
        len(enriched),
        "ms",
        round(statistics.median(ms), 2),
        "gained",
        sorted(enriched - direct),
        "lost",
        sorted(direct - enriched),
        flush=True,
    )
    print(
        "compiled",
        len(compiled),
        "lost",
        sorted(direct - compiled),
        "gained",
        sorted(compiled - direct),
    )
    return direct, enriched


base, _ = evaluate("pages-index", False)
direct, extra = evaluate("pages-units", True)
print(
    "direct changes vs previous chunking", sorted(direct - base), sorted(base - direct)
)
