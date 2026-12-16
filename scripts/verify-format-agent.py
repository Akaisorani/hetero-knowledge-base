"""Compare native skip, metadata, deterministic selectors and generated programs.
All inputs are synthetic. --live requests a bounded set of masked layouts via kb.
"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from uuid import uuid4
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integrations" / "s3"))
from metadata_catalog import build  # noqa: E402
from format_agent import interpret, sketch  # noqa: E402


def fixtures(root, heldout):
    expected = {}
    for n, (a, b, c, d) in enumerate(
        [
            ("Amberstation", "Willowpark", "Azurebadge", "Seamist"),
            ("Ivybrook", "Dunecastle", "Birchpond", "Redfern"),
        ]
    ):
        cases = [
            (
                "rptx",
                a,
                "area|location|load|count\nEast|" + a + "|78|9\nWest|Bay|81|1\n",
            ),
            ("rptx", b, "branch=" + b + "\nowner=Taylor\nroute=South\n"),
            ("wirex", c, "booking:" + c + "\0building:Lobby\0region:North\0"),
            (
                "qgrid",
                d,
                "code;title;count;load;size;avg;sum;rate\n"
                + "\n".join(
                    f"K{i};{d if i == 40 else 'Normal'};101;202;303;404;505;606"
                    for i in range(1, 49)
                )
                + "\n",
            ),
        ]
        if heldout:
            x, y, z, w = (
                ("Cloudharbor", "Moorfield", "Alderstone", "Starmeadow"),
                ("Riversong", "Glassmount", "Westmill", "Larkspur"),
            )[n]
            cases = [
                (
                    "rlog",
                    x,
                    "# archived\nTask id\tcost\tstage\nAX\t42\t"
                    + x
                    + "\nBY\t38\tCold\n",
                ),
                ("rlog", y, "[notes]\narrival: " + y + "\nstatus: dispatched\n"),
                ("bundleq", z, "Record 1\0reference " + z + "\0closed"),
                (
                    "meterx",
                    w,
                    "name,load,rate,volume,depth,code,area\n"
                    + "\n".join(
                        f"T{i},50,34,0,0,125,{w if i == 37 else 'Standard'}"
                        for i in range(43)
                    ),
                ),
            ]
        for ext, target, text in cases:
            p = root / f"file{len(expected)}.{ext}"
            p.write_bytes(text.encode())
            expected[target] = p.name
    (root / "manual.md").write_text(
        "ControlNote untouched native document", encoding="utf8"
    )
    (root / "private.weird").write_bytes(b"password=HiddenValue")
    (root / "credentials.vaultx").write_bytes(b"ProtectedData")
    (root / "opaque.xyzq").write_bytes(b"\xff\xfd\x01binary RawData")
    (root / "skip.pem").write_bytes(b"ProtectedKey")
    return expected


def run_compare(tmp, kb, model, live, heldout):
    root = tmp / "input"
    root.mkdir()
    expected = fixtures(root, heldout)

    def cli(*args):
        p = subprocess.run([kb, *args], capture_output=True, timeout=120)
        if p.returncode:
            raise RuntimeError(p.stderr.decode("utf-8", "replace")[-320:])
        return json.loads(p.stdout)

    def ingest(ws, src):
        return cli(
            "ingest",
            "--data-dir",
            ws,
            "--root",
            src,
            *(["--model-dir", model] if model else ["--embedding", "test"]),
        )

    results = {}
    for mode in (
        ["native", "metadata", "local", "model"]
        if live
        else ["native", "metadata", "local"]
    ):
        ws = tmp / ("ws-" + mode)
        start = time.perf_counter()
        stats = {}
        ingest(ws, root)
        if mode != "native":
            opts = dict(discover=mode != "metadata", kb=kb, allow_model=mode == "model")
            out = tmp / mode
            t = time.perf_counter()
            info = build(root, out, **opts)
            stats = dict(
                extract_ms=round((time.perf_counter() - t) * 1000),
                agent=info["agent"],
                cards=info["cards"],
                card_bytes=info["card_bytes"],
            )
            src = Path(info["directory"])
            cards = list(src.glob("*.txt"))
            assert not any(
                word in p.read_text(encoding="utf8")
                for word in ("ProtectedKey", "HiddenValue", "ProtectedData", "RawData")
                for p in cards
            )
            assert mode != "model" or info["agent"].get("generated", 0) > 0, (
                "no valid live model program"
            )
            ingest(ws, src)
            again = build(root, out, **opts)
            assert again["reused"] == len(cards)
            assert not (again["agent"] or {}).get("calls")
            if mode == "model":
                stats["programs"] = sorted(
                    p.read_text(encoding="ascii") for p in src.parent.glob("*.plan")
                )
        stats["index_ms"] = round((time.perf_counter() - start) * 1000)
        stats["workspace_bytes"] = sum(
            p.stat().st_size for p in ws.rglob("*") if p.is_file()
        )
        hits = 0
        proofs = 0
        ranks = []
        for term, filename in expected.items():
            data = cli(
                "search",
                term,
                "--data-dir",
                ws,
                "--hops",
                "0",
                "--top-k",
                "3",
                "--limit",
                "3",
                "--retrieval-mode",
                "hybrid",
            )
            rank = 0
            for i, hit in enumerate(data["evidence"], 1):
                if term not in hit["excerpt"] or filename not in Path(
                    hit["source"]["path"]
                ).read_text(encoding="utf8"):
                    continue
                rank = i
                hits += 1
                read = cli(
                    "evidence",
                    "--data-dir",
                    ws,
                    "--object-id",
                    hit["object_id"],
                    "--file-version",
                    str(hit["source"]["version"]),
                )
                assert term.encode() in (root / filename).read_bytes()
                proofs += int(read["status"] == "current" and term in read["text"])
                break
            ranks.append(rank)
        stats.update(top1=ranks.count(1), top3=hits, verified=proofs, ranks=ranks)
        assert proofs == hits
        if mode in ("native", "metadata"):
            assert hits == 0
        results[mode] = stats
        print(mode, json.dumps(stats, ensure_ascii=False), flush=True)
    return results


def adversarial(tmp, kb):
    bad = [
        '__import__("os")',
        'open("file")',
        "lines().__class__",
        "lines()[0]",
        "(lambda:0)()",
        'fields(lines(),"|",[True])',
        "skip(lines(), -1)",
        'fields(lines(),"|",[20])',
        'where(lines(),"!")',
        "lines() or lines()",
        "skip(lines(),1);lines()",
    ]
    for code in bad:
        try:
            interpret(code, [(1, "entry|Test")])
        except (SyntaxError, ValueError):
            continue
        raise AssertionError("unexpected acceptance")
    assert sketch([(1, "PRIVATE|98765")]) == ["A|N"]
    # Values beyond the 12-record sketch must still be checked before projection.
    try:
        interpret(
            "fields(lines(), '|', [0])",
            [(i, "item|5") for i in range(13)] + [(14, "item|latefield")],
        )
    except ValueError:
        pass
    else:
        raise AssertionError("silent loss of a late text field")
    isolated = tmp / "bounded"
    isolated.mkdir()
    (isolated / "long.dat").write_bytes(b"record=One\n" * 8000 + b"end=OutsideScope")
    (isolated / "one.fastq.gz").write_bytes(b"GroupedHidden")
    (isolated / "two.fastq.gz").write_bytes(b"GroupedHidden")
    (isolated / "icon.png").write_bytes(b"ExcludedMedia")
    summary = build(isolated, tmp / "bounded-result", discover=True)
    assert summary["cards"] == 2 and summary["files"] == 3
    assert (
        summary["agent"]["sample_bytes"] == 65536 and summary["agent"]["partial"] == 1
    )
    body = "".join(
        p.read_text(encoding="utf8") for p in Path(summary["directory"]).glob("*.txt")
    )
    assert "One" in body and not any(
        w in body for w in ("OutsideScope", "GroupedHidden", "ExcludedMedia")
    )

    class Mock(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            profile = json.loads(body["messages"][-1]["content"])
            sent.append(profile)
            code = bad[1] if not profile["retry"] else "fields(lines(), '|', [0, 1])"
            raw = json.dumps(
                {
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": json.dumps(dict(code=code))},
                        }
                    ]
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    sent = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
    Thread(target=server.serve_forever, daemon=True).start()
    old = dict(os.environ)
    try:
        os.environ.pop("KB_ENTERPRISE_MODEL_CONFIG", None)
        os.environ.update(
            KB_LLM_API_URL=f"http://127.0.0.1:{server.server_port}/v1",
            KB_LLM_API_KEY="local-mock",
            KB_LLM_PROTOCOL="chat_completions",
            KB_LLM_MODEL="local",
            KB_LLM_PROFILE="fmt-" + uuid4().hex,
        )
        src = tmp / "unknown"
        src.mkdir()

        def generate():
            return build(src, tmp / "work", discover=True, kb=kb, allow_model=True)

        (src / "sample.logx").write_bytes(b"PRIVATE|NAME|001\nNEVER|UPLOAD|999\n")
        info = generate()
        assert (
            info["agent"]["rejected"] == 1
            and info["agent"]["generated"] == 1
            and len(sent) == 2
        )
        assert all(
            req["layout"] == ["A|A|N", "A|A|N"] and len(req) == 4 for req in sent
        )
        assert all(
            word not in json.dumps(sent)
            for word in ("PRIVATE", "NAME", "NEVER", "UPLOAD", "sample", "logx", "999")
        )
        card = next(Path(info["directory"]).glob("*.txt"))
        assert "UPLOAD" in card.read_text(
            encoding="utf8"
        ) and "列 3 · 999" not in card.read_text(encoding="utf8")
        (src / "sample.logx").write_bytes(b"PRIVATE|NAME|001\nNEVER|CHANGE|999\n")
        assert generate()["agent"]["cached"] == 1 and len(sent) == 2
        (src / "sample.logx").write_bytes(b"ALPHA:NEWSCHEMA\nBRAVO:EXAMPLE\n")
        assert generate()["agent"]["local"] == 1 and len(sent) == 4
        assert "NEWSCHEMA" in card.read_text(
            encoding="utf8"
        ) and "CHANGE" not in card.read_text(encoding="utf8")
        (src / "sample.logx").unlink()
        assert generate()["removed"] == 1 and not card.exists()
        # Same format, two independent examples. Replays alone must not promote.
        a = src / "one.rows"
        a.write_bytes(b"name|region|cnt\nalpha|green|2\nbeta|gold|3\n")
        assert generate()["agent"]["generated"] == 1
        b = src / "two.rows"
        b.write_bytes(a.read_bytes())
        assert not generate()["agent"].get("learned")
        b.write_bytes(b"name|region|cnt\ngamma|green|4\ndelta|gold|5\n")
        assert generate()["agent"]["learned"] == 1
        calls = len(sent)
        c = src / "three.rows"
        c.write_bytes(b"name|region|cnt\nnew|orange|999\nmore|blue|8\nnext|yellow|7\n")
        info = generate()
        assert info["agent"]["transferred"] == 1 and len(sent) == calls
        assert "列 2 · yellow" in "\n".join(
            x.read_text(encoding="utf8") for x in Path(info["directory"]).glob("*.txt")
        )
        c.write_bytes(
            b"name|region|cnt\nnew|orange|999\nmore|blue|8\nnext|yellow|protected_value\n"
        )
        drift = generate()
        assert not drift["agent"].get("transferred") and len(sent) > calls
        assert "protected_value" in "\n".join(
            x.read_text(encoding="utf8") for x in Path(info["directory"]).glob("*.txt")
        )
        assert (
            interpret(
                'quoted(lines(), ",", [0,1])',
                [(1, "key,title,count"), (2, 'test,"one, ""two""",9')],
            )[-1][1]
            == '"one, ""two"""'
        )
        assert sketch([(1, 'id,"one, two",98')]) == ["A,QA, AQ,N"]
        print(
            "PASS: verified parser promotion, replay rejection, transfer, drift, quoted spans"
        )
    finally:
        os.environ.clear()
        os.environ.update(old)
        server.shutdown()
        server.server_close()
    print(
        "PASS: unsafe syntax, redaction, invalid output recovery, cache, schema drift and deletion",
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--kb", type=Path, default=Path("target/release/kb.exe"))
    parser.add_argument("--model-dir", type=Path)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--heldout", action="store_true")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError("enable assertions")
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder)
        kb = args.kb.resolve(strict=True)
        adversarial(tmp, kb)
        results = run_compare(tmp, kb, args.model_dir, args.live, args.heldout)
        if args.report:
            args.report.write_text(json.dumps(results, indent=2), encoding="utf8")
