"""Opt-in, real E5 + LLM. Use a new, synthetic-only directory. Never load arbitrary user hits."""

import json
import subprocess
import sys
import runpy
import argparse
from time import monotonic
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("mode", choices=["build", "evaluate", "holdout", "extra"])
parser.add_argument("--kb", type=Path, required=True)
parser.add_argument("--base", type=Path, required=True)
parser.add_argument("--model", type=Path)
parser.add_argument("--key-file", type=Path)
parser.add_argument("--label", default="run")
args = parser.parse_args()
base = args.base.resolve()
if args.mode == "build":
    if base.exists() or args.model is None:
        parser.error("Use a fresh test directory and supply --model")
    base.mkdir(parents=True)
elif not (base / "sid").is_file() or not args.key_file or not args.label.isalnum():
    parser.error(
        "Use a test directory from build, --key-file and an alphanumeric run label"
    )
root = base / "src"
db = base / "db"
kb = args.kb.resolve()


def run(*a):
    p = subprocess.run([kb, *a], capture_output=True, encoding="utf8", timeout=1800)
    if p.returncode:
        raise ValueError(p.stderr[-500:])
    return json.loads(p.stdout)


suite = runpy.run_path("apps/desktop/tests/live_partition_answer.py")
docs = {**suite["DOCS"], **{"new_" + k: v for k, v in suite["FRESH_DOCS"].items()}}
cases = suite["CASES"] + [
    (q, ["new_" + k for k in ks]) for q, ks in suite["FRESH_CASES"]
]
docs.update(
    s1="Support vector machines (SVM) choose a separating hyperplane with the largest margin. The closest training points, called support vectors, determine this boundary.",
    s2="For nonlinear classification, the SVM kernel trick evaluates inner products in an implicit feature space without building the feature vectors.",
    s3="Soft-margin SVM uses slack variables to allow violations. The penalty C trades a wide margin against the cost of violations.",
)
cases += [
    ("SVM的原理是什么，支持向量如何决定分类边界，非线性分类怎么处理？", ["s1", "s2"]),
    (
        "What does C control in soft-margin SVM and how do kernels help nonlinear classification?",
        ["s2", "s3"],
    ),
]
if args.mode == "build":
    root.mkdir(exist_ok=True)
    for i in range(10000):
        a = [
            "星港网关",
            "青蓝车间",
            "Amber migration",
            "SVM",
            "ORCHID",
            "青岚车间",
            "星港网关演练",
            "星港网关培训",
            "北区服务",
            "网络系统",
        ][i % 10]
        b = [
            "质量检查",
            "负责人登记",
            "分类与测试",
            "采购计划",
            "重试上限",
            "回退审批",
            "temperature",
            "预算与运行时间",
            "报警阈值",
            "support vector machines",
            "分类模型",
        ][i % 11]
        text = f"{a} 培训材料 {i} 号。附录 {b}。本例用于演示归档流程，不给出实际生产参数。第 {i // 100} 组准备培训签到。"
        (root / f"{i:05}.md").write_text(text, encoding="utf8")
    for i, (name, text) in enumerate(docs.items()):
        (root / f"{i * 501:05}_{name}.md").write_text(text, encoding="utf8")
    for i in range(45):
        (root / f"{i * 193:05}_duplicate.md").write_text(
            [
                "SVM classification models. Two key concepts of SVM: Maximal margin and Kernel trick.",
                "星港网关生产重试上限和测试环境负责人见正式规格。",
                "青岚车间冷却阈值及备用泵编号见记录。",
            ][i % 3],
            encoding="utf8",
        )
    sid = run(
        "large-source",
        "register",
        db,
        root,
        "md",
        args.model.resolve(),
        "--files-per-part",
        "512",
    )["source_id"]
    (base / "sid").write_text(sid)
    print(run("large-source", "scan", db, sid)["files"], flush=True)
    sys.exit(0)
else:
    sid = (base / "sid").read_text()
if args.mode == "holdout":
    cases = [
        ("SVM的原理", ["s1", "s2"]),
        (
            "为什么运维人员不能将青蓝车间的 C9 直接说成青岚车间的备用泵？两边的编号各是多少？",
            ["new_manual", "new_nearby"],
        ),
        (
            "Who owns rollback for the Amber migration? Give the UTC window too. Is a budget stated?",
            ["new_one", "new_two"],
        ),
        ("星港网关生产上限与测试上限差几次，哪个环境允许更多重试？", ["stage", "spec"]),
        (
            "What are the ORCHID West current active and pending counts, and how many active gateways does East have?",
            ["west", "east"],
        ),
    ]
if args.mode == "extra":
    # New combinations reserved for a final same-budget comparison.
    cases = [
        (
            "星港网关验收失败的原因是什么，生产环境由谁负责，回退触发阈值呢？",
            ["qa", "spec", "release"],
        ),
        (
            "青岚车间周三峰值超出现行阈值多少摄氏度，发生冷却报警时联系谁？",
            ["new_record", "new_spec", "new_manual"],
        ),
        ("支持向量机的分类边界由哪些样本决定？惩罚参数 C 衡量什么取舍？", ["s1", "s3"]),
        (
            "How many active ORCHID gateways are there in total? Do we know the East budget?",
            ["west", "east"],
        ),
    ]
if (base / (args.label + ".jsonl")).exists():
    parser.error("choose an unused --label")
for n, (q, expect) in enumerate(cases, 1):
    t = monotonic()
    h = run(
        "search",
        q,
        "--data-dir",
        db,
        "--retrieval-mode",
        "hybrid",
        "--top-k",
        "16",
        "--limit",
        "24",
        "--hops",
        "1",
    )["evidence"]
    ids = {
        (r["object_id"], r["source"]["version"]): Path(r["source"]["path"]).stem
        for r in h
        if r.get("excerpt")
    }
    names = [s.split("_", 1)[-1] for s in ids.values()]
    print(
        n,
        len(h),
        set(expect) - set(names),
        names[:6],
        round(monotonic() - t, 2),
        flush=True,
    )
    (base / f"{args.label}{n}.json").write_text(json.dumps(h))

    reply = run(
        "answer",
        "--question",
        q,
        "--data-dir",
        db,
        "--source",
        sid,
        "--key-file",
        args.key_file,
        "--llm-model",
        "deepseek-flash",
        "--protocol",
        "chat_completions",
        "--hits",
        json.dumps(list(ids)),
    )
    for c in reply["claims"]:
        for r in c.get("evidence", []):
            key = (r["object_id"], r["file_version"])
            proof = run(
                "evidence",
                "--data-dir",
                db,
                "--object-id",
                key[0],
                "--file-version",
                str(key[1]),
            )
            assert proof["status"] == "current" and r["quote"] in proof["text"]
            path = Path(proof["source"]["path"]).resolve()
            assert path.parent == root.resolve()
            r["doc"] = path.stem.split("_", 1)[-1]
            r["additional"] = key not in ids
    with (base / (args.label + ".jsonl")).open("a", encoding="utf8") as out:
        print(
            json.dumps(
                dict(
                    n=n,
                    expected=expect,
                    q=q,
                    hits=names,
                    claims=reply["claims"],
                    duplicates=reply.get("duplicate_passages"),
                    followup=reply.get("follow_up_searches", 0),
                    elapsed=monotonic() - t,
                ),
                ensure_ascii=False,
            ),
            file=out,
        )
