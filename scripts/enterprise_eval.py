"""Run the frozen cross-system evidence and settlement checks on a fresh library."""

import argparse
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

from enterprise_cases import OTHER_TENANT, RECORDS, write_corpus


# Only the questions go to search. An expected path requires its complete short
# business record to be present in an excerpt and to match a current reread.
QUESTIONS = {
    "github": ("GitHub 2018 年十月维护中断多久，为什么数据库切回后仍未恢复绿色？",
               ["postmortems/gh-timeline.md", "postmortems/gh-queue.md"]),
    "gitlab": ("GitLab 2017 年数据库事故为何没有近期备份，代码仓库是否丢了数据？",
               ["postmortems/gl-backup.md", "postmortems/gl-impact.md"]),
    "payment-hold": ("发票 INV-3721 符合精密件采购三单匹配规则吗，能否付款？",
                     ["finance/inv-3721.txt", "erp/po-6741.txt", "warehouse/gr-8893.txt", "wiki/settlement.md"]),
    "payment-clear": ("请按采购审核制度核对 INV-3722 的净单价与到货数量。",
                      ["finance/inv-3722.txt", "erp/po-6742.txt", "warehouse/gr-8894.txt", "wiki/settlement.md"]),
    "warehouse-hold": ("北厂工单 WO-332 目前能否出库，需要哪些质检手续？",
                       ["mes/work-332.txt", "qms/q-12.txt", "wiki/inspection.md"]),
    "warehouse-clear": ("北厂工单 WO-333 的质检结果满足出库规程吗？",
                        ["mes/work-333.txt", "qms/q-13.txt", "wiki/inspection.md"]),
    "deploy-hold": ("订单系统 RUN-704 是否满足生产环境发布审批要求？",
                    ["github/run-704.txt", "itsm/change-108.txt", "policy/deploy-v2.md"]),
    "deploy-clear": ("按生效的发布规则判断 RUN-705 的变更单是否已有合格的审阅者批准。",
                     ["github/run-705.txt", "itsm/change-109.txt", "policy/deploy-v2.md"]),
    "history": ("比较订单系统生产发布 v1 和 v2 对自审的态度及切换日期。",
                ["policy/deploy-v1.md", "policy/deploy-v2.md"]),
    "explicit-batch": ("LOT-0186 的复检状态是什么？", ["qms/q-12.txt"]),
    "support-leading-zero": ("售后邮件 MAIL-0064 对应哪种扣减方式，服务权益还剩几次？",
                             ["support/mail-0064.txt", "crm/contract-159.txt", "billing/ledger-512.txt"]),
    "support-prefix": ("追踪 MAIL-064 的支持合同和权益台账，是否已经用完次数？",
                       ["support/mail-064.txt", "crm/contract-1590.txt", "billing/ledger-5120.txt"]),
}

# Expected counts and amounts frozen independently before scoring. Deliberately
# preserve two distinct same-amount transactions and a negative adjustment.
SETTLEMENT = {
    "posted": ("结算流水状态为入账的金额合计是多少？", 4, "200.00", ["入账"]),
    "except-void": ("结算流水排除撤销，金额合计是多少？", 4, "200.00", ["撤销"]),
    "posted-day": ("结算流水2026-04-30入账的金额合计是多少？", 2, "240.50", ["2026-04-30", "入账"]),
    "except-void-day": ("结算流水2026-05-01排除撤销，金额合计是多少？", 1, "-40.50", ["2026-05-01", "撤销"]),
}

# Secondary diagnostic only. A correct receipt and an unrelated one can both
# appear in the same packet even when every required document was retrieved.
TWINS = [
    ("payment-hold", "payment-clear"),
    ("warehouse-hold", "warehouse-clear"),
    ("deploy-hold", "deploy-clear"),
    ("support-leading-zero", "support-prefix"),
]


def counterpart_records(retrieval):
    conflicts = {}
    for left, right in TWINS:
        for case, other in [(left, right), (right, left)]:
            unrelated = set(QUESTIONS[other][1]) - set(QUESTIONS[case][1])
            conflicts[case] = [name for name in retrieval[case]["ranked"] if name in unrelated]
    return conflicts


def conflicts_before_complete(retrieval, conflicts):
    count = 0
    for case, related in conflicts.items():
        paths = retrieval[case]["ranked"]
        if related and (not retrieval[case]["ok"]
                        or paths.index(related[0]) < max(paths.index(name) for name in QUESTIONS[case][1])):
            count += 1
    return count


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def file_digest(file):
    h = hashlib.sha256()
    with file.open("rb") as stream:
        for part in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(part)
    return h.hexdigest()


def check_amount(result, count, total, filters):
    # Require an applied subset. A number in the unfiltered group breakdown
    # cannot make an incorrectly applied or skipped predicate pass.
    views = (result or {}).get("views", [])
    if len(views) != 1 or result.get("file") != "结算流水.csv":
        return {"ok": False, "stage": "route", "result": result}
    view = views[0]
    lines = view["lines"]
    labels = [i for i, line in enumerate(lines) if re.search(r" · \d+ 行$", line) and not line.startswith("全表")]
    if len(labels) != 1 or labels[0] + 1 >= len(lines):
        return {"ok": False, "stage": "scope", "lines": lines}
    subset, metric = lines[labels[0]:labels[0] + 2]
    amount = re.match(r"金额 · 合计 (-?\d+(?:\.\d+)?)\b", metric)
    scope = (sorted(view.get("params", [])) == sorted(filters)
             and subset.endswith(f" · {count} 行")
             and ("撤销" not in filters or "≠撤销" in subset)
             and all(f in subset for f in filters))
    ok = bool(scope and amount and Decimal(amount[1]) == Decimal(total))
    return {"ok": ok, "stage": "pass" if ok else ("scope" if not scope else "aggregate"),
            "subset": subset, "metric": metric, "params": view.get("params")}


def evaluate(args, home):
    inputs, db = home / "inputs", home / "db"
    write_corpus(inputs)
    binary_sha = file_digest(args.kb)
    model_id = json.loads((args.model / "manifest.json").read_text(encoding="utf8"))["id"]

    def run(*cmd):
        tail = [] if cmd[0] in {"table", "large-source"} else ["--data-dir", db]
        p = subprocess.run([args.kb, *cmd, *tail], capture_output=True, encoding="utf8",
                           env=dict(os.environ, KB_ONNX_DEVICE="cpu"), timeout=180)
        if p.returncode:
            raise RuntimeError(f"{cmd[0]} failed ({p.returncode}): {p.stderr[-500:]}")
        return json.loads(p.stdout)

    def index(root, size):
        if args.shards:
            source = run("large-source", "register", db, root, "all", args.model, "--files-per-part", "10")["source_id"]
            result = run("large-source", "scan", db, source)
            if result["remaining"] or result["files"] != size or result["report"]["failed_paths"]:
                raise RuntimeError(f"sharded ingest failed: {result}")
        else:
            result = run("ingest", "--root", root, "--model-dir", args.model, "--extensions", "md,txt,csv")
            source = result["source_id"]
            if result["scan"]["indexed"] != size or result["scan"]["failed_paths"]:
                raise RuntimeError(f"ingest failed: {result}")
        return source

    def search(query, *scope):
        response = run("search", query, "--retrieval-mode", args.mode,
                       "--top-k", "5", "--limit", "5", "--hops", "0", *scope)
        if (response["embedding_model"] != model_id or response["test_embedding"]
                or response["retrieval_mode"] != args.mode):
            raise RuntimeError("model or mode mismatch")
        return response

    start = time.monotonic()
    primary = index(inputs, len(RECORDS))
    elapsed = round(time.monotonic() - start, 3)

    verified = {}

    def verify(hit):
        source = hit["source"]
        name = Path(source["path"]).relative_to(inputs).as_posix()
        key = hit["object_id"], source["version"]
        if key not in verified:
            obj = run("evidence", "--object-id", key[0], "--file-version", str(key[1]))
            if (obj["status"] != "current" or obj["object_id"] != key[0]
                    or obj["file_version"] != key[1] or obj["source"]["source_id"] != primary
                    or Path(obj["source"]["path"]) != inputs / name):
                raise RuntimeError(f"incorrect reread: {name}")
            verified[key] = obj
        obj = verified[key]
        return (name, Path(obj["source"]["path"]) == inputs / name
                and RECORDS[name] in obj["text"] and RECORDS[name] in hit["excerpt"])

    retrieval = {}
    for case, (query, expected) in QUESTIONS.items():
        response = search(query)
        hits = [verify(hit) for hit in response["evidence"][:5]]
        paths = [name for name, _ in hits]
        missing = sorted(set(expected) - {name for name, intact in hits if intact})
        stage = "retrieval" if set(missing) - set(paths) else "content" if missing else "pass"
        retrieval[case] = {"ok": not missing, "stage": stage, "ranked": paths, "missing": missing}

    settlement = {}
    for case, (question, count, amount, filters) in SETTLEMENT.items():
        settlement[case] = check_amount(run("table", db, question), count, amount, filters)

    # A second source contains exactly the same identifiers. Check it is
    # independently searchable before testing source-restricted expansion.
    other = home / "second"
    other.mkdir()
    (other / "other.txt").write_bytes(OTHER_TENANT.encode("utf8"))
    second = index(other, 1)
    probe = QUESTIONS["support-leading-zero"][0]
    control = search(probe, "--source-id", second)["evidence"]
    scoped = search(probe, "--source-id", primary)["evidence"]
    if not any(OTHER_TENANT in row["excerpt"] for row in control):
        raise RuntimeError("second source was not searchable")
    if not scoped or any(row["source"]["source_id"] != primary or "黄枝" in row["excerpt"] for row in scoped):
        raise RuntimeError("source restriction failed")
    original = next(row for row in scoped if row["source"]["path"].endswith("mail-0064.txt"))
    (inputs / "support/mail-0064.txt").write_text("邮件已撤回", encoding="utf8")
    stale = run("evidence", "--object-id", original["object_id"], "--file-version", str(original["source"]["version"]))
    if stale["status"] != "stale" or stale.get("text"):
        raise RuntimeError("changed source returned a usable old citation")

    if file_digest(args.kb) != binary_sha:
        raise RuntimeError("tested binary changed during evaluation")
    return {"binary_sha256": binary_sha, "model": model_id, "mode": args.mode,
            "input_sha256": digest([RECORDS, OTHER_TENANT]), "oracle_sha256": digest([QUESTIONS, SETTLEMENT]),
            "files": len(RECORDS), "shards": args.shards, "ingest_sec": elapsed,
            "reread_objects": len(verified), "restricted_source": True, "stale_rejected": True,
            "retrieval": retrieval, "settlement": settlement,
            "counterpart_records": counterpart_records(retrieval)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kb", type=Path)
    parser.add_argument("model", type=Path)
    parser.add_argument("--mode", choices=["lexical", "hybrid"], default="hybrid")
    parser.add_argument("--shards", action="store_true", help="Use 10-file partitions.")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--baseline", type=Path, help="Require the same corpus, questions and mode, fail on regressions.")
    parser.add_argument("--strict", action="store_true", help="Exit 1 if any quality check fails.")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="hkb-enterprise-") as tmp:
        result = evaluate(args, Path(tmp).resolve())
    previous = {}
    if args.baseline:
        previous = json.loads(args.baseline.read_text(encoding="utf8"))
        for key in ("model", "mode", "input_sha256", "oracle_sha256", "shards"):
            if previous[key] != result[key]:
                parser.error(f"baseline mismatch: {key}")
    for label, data in (("baseline", previous), ("current", result)):
        if data:
            rows = counterpart_records(data["retrieval"])
            print(f"{label} packets with unrelated counterpart records: {sum(map(bool, rows.values()))}/{len(rows)}")
            early = conflicts_before_complete(data["retrieval"], rows)
            print(f"{label} counterpart before full evidence: {early}/{len(rows)}")
    # A complete packet with the neighbouring transaction alongside it can
    # still reverse an approval decision. Track regressions per question.
    conflicts = counterpart_records(result["retrieval"])
    failed = sum(bool(v) for v in conflicts.values())
    regressions = []
    if previous:
        original = counterpart_records(previous["retrieval"])
        regressions.extend(case + "/counterpart" for case, files in conflicts.items()
                           if files and not original[case])
    for group in ("retrieval", "settlement"):
        tests = result[group]
        passed = sum(v["ok"] for v in tests.values())
        print(f"{group} {passed}/{len(tests)}")
        failed += len(tests) - passed
        for case, row in tests.items():
            if previous and previous[group][case]["ok"] and not row["ok"]:
                regressions.append(case)
            if not row["ok"]:
                print(case, row)
    if args.report:
        args.report.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    if regressions:
        print("Regressions:", ", ".join(regressions))
    return int(bool(regressions) or (args.strict and failed > 0))


if __name__ == "__main__":
    raise SystemExit(main())
