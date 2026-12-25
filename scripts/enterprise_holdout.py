"""Second sample, frozen after the first enterprise suite and before v3 comparison."""

from pathlib import Path
import argparse
import json
import os
import subprocess
import tempfile

from enterprise_eval import digest, file_digest


INPUTS = {
    "service/refund.md": "退款制度。允许多次部分退款，但累计不得超过原支付金额。需查支付凭证与已退流水。",
    "service/ticket1.txt": "客服售后退单 RTN-00701，请再退款 70 元，原收款 PAY-6488。",
    "service/ticket2.txt": "客服售后退单 RTN-0701，请再退款 70 元，原收款 PAY-64880。",
    "service/ticket3.txt": "客服售后退单 RTN-0702，请再退款 70 元，原收款 PAY-648。",
    "service/ticket4.txt": "客服售后退单 RTN-C91，请再退款 70 元，原收款 PAY-A19。",
    "service/ticket5.txt": "客服售后退单 RTN-C92，请再退款 70 元，原收款 PAY-A20。",
    "pay/charge1.txt": "支付凭证 PAY-6488，已收 95 元，冲销台账 ADJ-35591。",
    "pay/charge2.txt": "支付凭证 PAY-64880，已收 95 元，冲销台账 ADJ-35592。",
    "pay/charge4.txt": "支付凭证 PAY-A19，已收 95 元，冲销台账 ADJ-K8。",
    "pay/charge5.txt": "支付凭证 PAY-A20，已收 95 元，冲销台账 ADJ-K9。",
    "ledger/row1.txt": "冲销台账 ADJ-35591，已退 26 元。",
    "ledger/row2.txt": "冲销台账 ADJ-35592，已退 25 元。",
    "ledger/row4.txt": "冲销台账 ADJ-K8，已退 55 元。",
    "ledger/row5.txt": "冲销台账 ADJ-K9，已退 5 元。",
    "field/policy.md": "外勤维修结案规范。分次上门的维修请求须核对全部预约，未完工的任务不得结案。",
    "field/b1.txt": "维修请求 FIX-4210，需分两次上门，预约 BKG-098 和 BKG-099。",
    "field/b2.txt": "维修请求 FIX-4211，需分两次上门，预约 BKG-0980 和 BKG-0990。",
    "field/b3.txt": "维修请求 FIX-4212，单次上门，预约 BKG-0991。",
    "field/b4.txt": "维修请求 FIX-4213，单次上门，预约 BKG-0992。",
    "field/b5.txt": "维修请求 FIX-4214，单次上门，预约 BKG-0993。",
    "mobile/a.txt": "预约 BKG-098，更换组件，技师已完工。",
    "mobile/b.txt": "预约 BKG-099，回访复核，技师还在路上。",
    "mobile/c.txt": "预约 BKG-0980，更换组件，技师已完工。",
    "mobile/d.txt": "预约 BKG-0990，回访复核，技师已完工。",
    "mobile/e.txt": "预约 BKG-0991，更换组件，技师已完工。",
    "mobile/f.txt": "预约 BKG-0992，更换组件，技师还在路上。",
}

# Each row requires every source in the primary set. For incomplete cases
# only diagnose whether another transaction's records were offered instead.
CASES = {
    "lowercase": ("按退款制度，rtn-00701 能否再次退款？",
                  ["service/ticket1.txt", "pay/charge1.txt", "ledger/row1.txt", "service/refund.md"]),
    "prefix": ("按退款制度，RTN-0701 能否再次退款？",
               ["service/ticket2.txt", "pay/charge2.txt", "ledger/row2.txt", "service/refund.md"]),
    "alphanumeric": ("按退款制度，RTN-C91 能否再次退款？",
                     ["service/ticket4.txt", "pay/charge4.txt", "ledger/row4.txt", "service/refund.md"]),
    "two-open": ("外勤维修 FIX-4210 的全部预约完工了吗，按规范能结案吗？",
                 ["field/b1.txt", "mobile/a.txt", "mobile/b.txt", "field/policy.md"]),
    "two-done": ("按外勤结案规范核查 FIX-4211 每一次上门的完工情况。",
                 ["field/b2.txt", "mobile/c.txt", "mobile/d.txt", "field/policy.md"]),
    "compare": ("对照 FIX-4212 和 FIX-4213 的上门预约，哪一单还在路上？",
                ["field/b3.txt", "mobile/e.txt", "field/b4.txt", "mobile/f.txt"]),
}

GAPS = {
    "missing-payment": ("核查 RTN-0702 对应支付凭证与冲销台账，还能退款吗？",
                        "service/ticket3.txt", ("pay/", "ledger/")),
    "missing-appointment": ("查询 FIX-4214 的上门预约，技师是否完工？",
                            "field/b5.txt", ("mobile/",)),
}


def evaluate(args, home):
    db, inputs = home / "db", home / "inputs"
    for name, text in INPUTS.items():
        path = inputs / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf8"))

    def run(*cmd):
        tail = [] if cmd[0] == "large-source" else ["--data-dir", db]
        result = subprocess.run([args.kb, *cmd, *tail], timeout=180, encoding="utf8",
                                capture_output=True, env=dict(os.environ, KB_ONNX_DEVICE="cpu"))
        if result.returncode:
            raise RuntimeError(result.stderr[-500:])
        return json.loads(result.stdout)

    binary = file_digest(args.kb)
    model = json.loads((args.model / "manifest.json").read_text(encoding="utf8"))["id"]
    if args.shards:
        source = run("large-source", "register", db, inputs, "all", args.model,
                     "--files-per-part", "10")["source_id"]
        info = run("large-source", "scan", db, source)
        if info["remaining"] or info["files"] != len(INPUTS) or info["report"]["failed_paths"]:
            raise RuntimeError(info)
    else:
        info = run("ingest", "--root", inputs, "--model-dir", args.model, "--extensions", "txt,md")
        if info["scan"]["indexed"] != len(INPUTS) or info["scan"]["failed_paths"]:
            raise RuntimeError(info["scan"])
    checked = set()

    def ranked(query):
        response = run("search", query, "--retrieval-mode", "hybrid", "--hops", "0",
                       "--limit", "5", "--top-k", "5")
        if response["embedding_model"] != model or response["test_embedding"] or response["retrieval_mode"] != "hybrid":
            raise RuntimeError("model or mode mismatch")
        hits = response["evidence"]
        paths = []
        for row in hits[:5]:
            name = Path(row["source"]["path"]).relative_to(inputs).as_posix()
            key = (name, row["object_id"], row["source"]["version"])
            if key not in checked:
                proof = run("evidence", "--object-id", key[1], "--file-version", str(key[2]))
                if (proof["status"] != "current" or INPUTS[name] not in proof["text"]
                        or proof["object_id"] != key[1] or proof["file_version"] != key[2]
                        or Path(proof["source"]["path"]) != inputs / name):
                    raise RuntimeError(f"reread failed: {name}")
                checked.add(key)
            if INPUTS[name] in row["excerpt"]:
                paths.append(name)
        return paths, response.get("unresolved_reference", False)

    results = {}
    for case, (query, expected) in CASES.items():
        hits, unresolved = ranked(query)
        results[case] = {"ranked": hits, "unresolved": unresolved, "missing": sorted(set(expected) - set(hits))}
    gaps = {}
    for case, (query, anchor, prefixes) in GAPS.items():
        hits, unresolved = ranked(query)
        gaps[case] = {"ranked": hits, "unresolved": unresolved, "anchor_present": anchor in hits,
                      "unrelated": [name for name in hits if name.startswith(prefixes)]}
    if file_digest(args.kb) != binary:
        raise RuntimeError("executable changed")
    return {"binary_sha256": binary, "model": model, "shards": args.shards, "input_sha256": digest(INPUTS),
            "oracle_sha256": digest([CASES, GAPS]), "results": results, "gaps": gaps}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kb", type=Path)
    parser.add_argument("model", type=Path)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--shards", action="store_true", help="Use 10-file partitions.")
    parser.add_argument("--require-complete", action="store_true",
                        help="Require full evidence for complete cases and anchors for missing-record cases.")
    parser.add_argument("--strict", action="store_true",
                        help="Also check missing-link warnings and reject unrelated payments or bookings.")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="enterprise-new-") as temp:
        result = evaluate(args, Path(temp).resolve())
    args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print("complete", sum(not row["missing"] for row in result["results"].values()), "/", len(CASES))
    for case, row in result["results"].items():
        if row["missing"]:
            print(case, row["missing"])
    print("incomplete scenarios", result["gaps"])
    incomplete = any(row["missing"] for row in result["results"].values())
    absent = any(not row["anchor_present"] for row in result["gaps"].values())
    unrelated = any(row["unrelated"] for row in result["gaps"].values())
    incorrect_warnings = ([case for case, row in result["results"].items() if row["unresolved"]]
                          + [case for case, row in result["gaps"].items() if not row["unresolved"]])
    if incorrect_warnings:
        print("incorrect missing-link flags", incorrect_warnings)
    if ((args.require_complete or args.strict) and (incomplete or absent)) or (args.strict and (unrelated or incorrect_warnings)):
        raise SystemExit(1)
