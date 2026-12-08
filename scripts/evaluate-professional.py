"""Replay the versioned synthetic page/code/IM evidence benchmark on the installed E5.

python scripts/evaluate-professional.py --report .local/reports/professional-v07.json
"""
import argparse
import ctypes
import hashlib
import json
import math
import os
import platform
import statistics
import subprocess
import tempfile
import time
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "fixtures/retrieval-v07"
IM = ROOT / "fixtures/work-im"
MODES = ["vector", "lexical", "hybrid"]


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def peak_mib(process):
    if os.name != "nt":
        return None
    class Counters(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("faults", ctypes.c_uint32)] + [
            (f"field{i}", ctypes.c_size_t) for i in range(8)]
    counters = Counters()
    counters.size = ctypes.sizeof(counters)
    ok = ctypes.windll.psapi.GetProcessMemoryInfo(
        ctypes.c_void_p(int(process._handle)), ctypes.byref(counters), counters.size)
    return counters.field0 / 2**20 if ok else None


def run(exe, *args, lines=False, timeout=300):
    start = time.perf_counter()
    with subprocess.Popen([str(exe), *map(str, args)], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, cwd=ROOT) as proc:
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
        if proc.returncode:
            raise RuntimeError(err.decode("utf-8", "replace"))
        cost = {"ms": (time.perf_counter() - start) * 1000, "peak_mib": peak_mib(proc)}
        return ([json.loads(line) for line in out.splitlines()] if lines else json.loads(out)), cost


def pdf(path, pages):
    """Write tiny reproducible, uncompressed text PDFs with actual physical pages."""
    objects = []
    def add(obj):
        objects.append(obj.encode("ascii"))
        return len(objects)
    add("<< /Type /Catalog /Pages 2 0 R >>")
    kids = " ".join(f"{4 + 2*i} 0 R" for i in range(len(pages)))
    add(f"<< /Type /Pages /Count {len(pages)} /Kids [{kids}] >>")
    add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for i, (title, paragraph) in enumerate(pages):
        add(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F 3 0 R >> >> /Contents {5+2*i} 0 R >>")
        content = ["BT /F 12 Tf 50 740 Td 17 TL"]
        for line in [title, *textwrap.wrap(paragraph, width=74)]:
            line = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            content.append(f"({line}) Tj T*")
        stream = "\n".join(content + ["ET\n"])
        add(f"<< /Length {len(stream)} >>\nstream\n{stream}endstream")
    data = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for i, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{i} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(data)
    data.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for off in offsets[1:]:
        data.extend(f"{off:010} 00000 n \n".encode())
    data.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    path.write_bytes(data)


def normalize(text):
    return " ".join(text.split())


def corpus(root):
    questions = []
    labels = {}
    def label(path, locator, quote, line=None):
        key = path.relative_to(root).as_posix() + locator
        labels[key] = {"sha256": sha(path), "quote": quote, "line": line}
        return key
    for f in read(FIX / "families.json"):
        folder = root / f["family"]
        folder.mkdir(parents=True)
        paper, code = folder / "paper.pdf", folder / "core.py"
        pdf(paper, [(f["title"] + " / Context", f["background"]),
                    (f["title"] + " / Rule", f["rule"])])
        code.write_text(f"def {f['symbol']}({f['args']}):\n    return {f['code']}\n", encoding="utf-8", newline="\n")
        direct = label(paper, "#p2", f["rule"])
        background = label(paper, "#p1", f["background"])
        impl = label(code, "", f"return {f['code']}", line=2)
        def case(task, lang, query, sets, context):
            questions.append(dict(id=f["family"] + "-" + task, family=f["family"],
                                  split=f["split"], task=task, language=lang, query=query,
                                  scope="technical", sufficient=sets, background=context))
        case("paper", "zh-en", f["zh"], [[direct]], [background])
        case("english", "en", f["en"], [[direct]], [background])
        case("identifier", "mixed", f"哪里定义了 {f['symbol']}？请给出返回表达式。", [[impl]], [])
        if "insufficient" in f:
            case("no-answer", "zh", f["insufficient"], [], [background, direct])
        else:
            case("joint", "mixed", f"{f['term']}对应的 {f['symbol']} 如何落实论文规则？请同时列出实现和规则原文。", [[impl, direct]], [background])
    return questions, labels


def add_im(questions, labels, roots):
    q = read(IM / "cases/qrels.json")
    mapping = {}
    for name, e in q["evidence"].items():
        src = e["source"]
        key = src + "/" + e["relative_path"] + ("#m"+e["message_id"] if "message_id" in e else "")
        mapping[name] = key
        labels[key] = {"sha256": sha(roots[src] / e["relative_path"]), "quote": e["quote"], "line": e.get("line")}
    for c in q["questions"]:
        if c["milestone"] == "V0.7":
            questions.append(dict(id=c["id"], family="work-im", split="scenario", task="im",
                language="zh", query=c["query"], scope=c["scope"][0], background=[],
                sufficient=[[mapping[name] for name in group] for group in c["sufficient_sets"]]))


def percentile(values, q):
    return sorted(values)[math.ceil(len(values)*q)-1]


def judge(bundle, case, labels, roots):
    seen, ranked, quotes, scope_errors, replay_failures = set(), [], {}, 0, 0
    for hit in bundle["evidence"]:
        ref = hit["source"]
        path = Path(ref["path"])
        scope = next((s for s, r in roots.items() if path.is_relative_to(r)), None)
        if scope != case["scope"]:
            scope_errors += 1
            continue
        key = ("" if scope == "technical" else scope + "/") + path.relative_to(roots[scope]).as_posix()
        if ref["page"] is not None:
            key += "#p" + str(ref["page"])
        if ref["message_id"] is not None:
            key += "#m" + ref["message_id"]
        if key in seen:
            continue
        seen.add(key)
        ranked.append(key)
        if ref["file_hash"] != sha(path) or ref["version"] != 1:
            replay_failures += 1
        if key in labels:
            l = labels[key]
            quotes[key] = (normalize(l["quote"]) in normalize(hit["excerpt"]) and
                ref["file_hash"] == l["sha256"] and (l["line"] is None or ref["start_line"] <= l["line"] <= ref["end_line"]))
    sets = case["sufficient"]
    direct = {x for group in sets for x in group}
    grades = {key: 1 for key in case["background"]}
    grades.update({key: 2 for key in direct})
    dcg = sum((2**grades.get(key, 0)-1)/math.log2(i+2) for i, key in enumerate(ranked[:5]))
    ideal = sum((2**g-1)/math.log2(i+2) for i, g in enumerate(sorted(grades.values(), reverse=True)[:5]))
    found = set(ranked[:5]) & direct
    return dict(top5=ranked[:5], top20=ranked, answerable=bool(sets), relevant=len(direct),
        hit5=bool(found), recall5=len(found)/len(direct) if direct else None,
        ndcg5=dcg/ideal if direct else None, hit20=bool(set(ranked[:20]) & direct),
        complete5=any(set(group) <= set(ranked[:5]) for group in sets),
        direct_quotes=len(found), replayed_quotes=sum(quotes[key] for key in found),
        unjudged5=sum(k not in grades for k in ranked[:5]), scope_errors=scope_errors,
        stale=len(bundle["stale_sources"])+len(bundle["missing_objects"])+replay_failures)


def stats(rows):
    ans = [r for r in rows if r["answerable"]]
    return dict(queries=len(rows), answerable=len(ans), hit5=sum(r["hit5"] for r in ans),
        recall5=statistics.mean(r["recall5"] for r in ans) if ans else None,
        ndcg5=statistics.mean(r["ndcg5"] for r in ans) if ans else None,
        hit20=sum(r["hit20"] for r in ans), complete5=sum(r["complete5"] for r in ans),
        direct_quotes=sum(r["direct_quotes"] for r in rows), replayed_quotes=sum(r["replayed_quotes"] for r in rows),
        unjudged5=sum(r["unjudged5"] for r in rows), p50_ms=statistics.median(r["ms"] for r in rows),
        p95_ms=percentile([r["ms"] for r in rows], .95))


def evaluate(args, temp):
    model = args.model.resolve()
    roots = dict(technical=temp/"technical", team=(IM/"sources/team").resolve(), direct=(IM/"sources/direct").resolve())
    questions, labels = corpus(roots["technical"])
    add_im(questions, labels, roots)
    assert questions and len({c["id"] for c in questions}) == len(questions)
    for c in questions:
        assert c["background"] or c["sufficient"] or c["id"] == "im-03"
        assert all(k in labels and labels[k]["quote"] for g in c["sufficient"] for k in g)
    data = temp / "workspace"
    generation, ids, ingestion = None, {}, {}
    for name, root in roots.items():
        res, cost = run(args.exe, "ingest", "--root", root, "--data-dir", data,
                        *(["--model-dir", model] if name == "technical" else []))
        generation, ids[name], ingestion[name] = res["generation"], res["source_id"], dict(scan=res["scan"], **cost)
        assert not res["scan"]["invalid_text"] and not res["scan"]["pdf_failed"]
    assert ingestion["technical"]["scan"]["pdf_pages"] == 24
    frozen = read(FIX / "gate.json")
    assert frozen["required_modes"] == MODES
    modes = MODES + (["guided"] if args.guided else [])
    results, summaries, runs, cold = [], {}, {}, {}
    warm = questions[0]
    for split in ["dev", "holdout", "scenario"]:
        subset = [q for q in questions if q["split"] == split]
        assert subset
        suite = [dict(id="warmup", mode="vector", query=warm["query"], source_id=ids[warm["scope"]])]
        for i, q in enumerate(subset):
            offset = i % len(modes)
            for mode in modes[offset:] + modes[:offset]:
                suite.append(dict(id=q["id"], query=q["query"], source_id=ids[q["scope"]], mode=mode))
        suite_path = temp / (split + ".json")
        suite_path.write_text(json.dumps(suite, ensure_ascii=False), encoding="utf-8")
        stream, runs[split] = run(args.exe, "search-suite", suite_path, "--data-dir", data, lines=True)
        assert len(stream) == len(suite) and stream[0]["id"] == "warmup"
        lookup = {q["id"]:q for q in subset}
        split_rows = []
        for req, observed in zip(suite[1:], stream[1:], strict=True):
            b = observed["bundle"]
            assert b["generation"] == generation and b["source_id"] == req["source_id"]
            assert b["retrieval_mode"] == req["mode"] and b["graph_batches"] == 0
            assert b["embedding_dimensions"] == 384 and not b["test_embedding"]
            assert observed["id"] == req["id"]
            q = lookup[req["id"]]
            split_rows.append(dict(id=q["id"], task=q["task"], language=q["language"], split=split,
                mode=req["mode"], ms=observed["ms"], stages=b["timings"], **judge(b,q,labels,roots)))
        assert len({(r["id"],r["mode"]) for r in split_rows}) == len(lookup)*len(modes)
        results.extend(split_rows)
        for mode in modes:
            group = [r for r in split_rows if r["mode"]==mode]
            summaries[f"{split}/{mode}"] = stats(group)
            for axis in ["language","task"]:
                for k in sorted({r[axis] for r in group}):
                    summaries[f"{split}/{mode}/{axis}/{k}"] = stats([r for r in group if r[axis]==k])
        print(f"{split}: {len(subset)} queries x {len(modes)} modes", flush=True)
    for mode in modes:
        costs = [run(args.exe, "search", warm["query"], "--baseline", "--top-k", 20, "--source-id", ids["technical"],
                     "--retrieval-mode", mode, "--data-dir", data)[1] for _ in range(args.cold_repeats)]
        cold[mode] = dict(samples=costs, p50_ms=statistics.median(c["ms"] for c in costs), p95_ms=percentile([c["ms"] for c in costs], .95))
    def delta(axis, k):
        key = "holdout/{}/" + axis + "/" + k
        return summaries[key.format("hybrid")]["ndcg5"] - summaries[key.format("vector")]["ndcg5"]
    hg = summaries["holdout/hybrid"]
    peaks = [c["peak_mib"] for c in runs.values()] + [c["peak_mib"] for s in cold.values() for c in s["samples"]]
    gates = dict(chinese=delta("language","zh-en") >= frozen["min_holdout_chinese_ndcg5_gain"],
        english=delta("language","en") >= -frozen["max_holdout_english_ndcg5_loss"],
        identifier=delta("task","identifier") >= -frozen["max_holdout_identifier_ndcg5_loss"],
        quote_replay=hg["direct_quotes"]>0 and hg["replayed_quotes"]/hg["direct_quotes"]>=frozen["min_holdout_replay_of_returned_direct_quotes"],
        scope_and_versions=sum(r["scope_errors"]+r["stale"] for r in results if r["mode"] in MODES)<=frozen["max_wrong_scope_or_stale"],
        warm_latency=hg["p95_ms"] <= frozen["max_warm_p95_ms"],
        cold_latency=cold["hybrid"]["p95_ms"]<=frozen["max_cold_p95_ms"],
        working_set=all(p is not None and p<=frozen["max_peak_working_set_mib"] for p in peaks),
        family_count=len({c["family"] for c in questions if c["split"]=="holdout"}) >= frozen["min_independent_families_for_default"],
        human_review=False)
    disk = {p.name:p.stat().st_size for p in (data/"generations"/f"g{generation}").glob("*") if p.is_file()}
    diff = {}
    for c in questions:
        m = {r["mode"]:r for r in results if r["id"]==c["id"]}
        if m["hybrid"]["hit5"] != m["vector"]["hit5"]:
            diff[c["id"]] = "gained" if m["hybrid"]["hit5"] else "lost"
    return dict(version=frozen["version"], config_sha256=sha(FIX/"gate.json"), families_sha256=sha(FIX/"families.json"),
        os=platform.platform(), processor=platform.processor(), logical_cpus=os.cpu_count(),
        generation=generation, model_sha256=sha(model/"model.onnx"), tokenizer_sha256=sha(model/"tokenizer.json"),
        corpus_bytes=sum(p.stat().st_size for root in roots.values() for p in root.rglob("*") if p.is_file()),
        workspace_bytes=sum(p.stat().st_size for p in data.rglob("*") if p.is_file()), disk=disk, ingestion=ingestion,
        warm_runs=runs, cold=cold, default_gate=gates, promote_default=all(gates.values()), diff_hit5=diff,
        questions=questions, labels=labels, summaries=summaries, results=results)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", type=Path, default=ROOT/"target/debug/kb.exe")
    ap.add_argument("--model", type=Path, default=ROOT/".local/models/multilingual-e5-small")
    ap.add_argument("--report", type=Path, required=True)
    ap.add_argument("--cold-repeats", type=int, default=3)
    ap.add_argument("--guided", action="store_true", help="add guided reranking to the frozen control modes")
    args = ap.parse_args()
    if not 1 <= args.cold_repeats <= 10:
        ap.error("--cold-repeats must be 1..10")
    with tempfile.TemporaryDirectory(prefix="kb-professional-") as tmp:
        report = evaluate(args, Path(tmp).resolve())
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False,indent=2)+"\n", encoding="utf-8")
    print(json.dumps(report["default_gate"],indent=2))
