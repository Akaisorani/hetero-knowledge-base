"""Compare rule-only and optional LLM curation on fixed, authored project fragments."""

import argparse
import json
import runpy
import subprocess
import tempfile
import time
from pathlib import Path
import random

suite = runpy.run_path(str(Path(__file__).with_name("evaluate-memory-topics.py")))
BIN, Session = suite["BIN"], suite["Session"]
# The code-review examples describe checks on public fixtures. Never send files or user data.
ROWS = [
    ("a", "登机牌", "机场自助打印的乘机凭证必须隐藏身份证中间八位。", "decision"),
    (
        "b",
        "旅客资料",
        "At the airport kiosk the boarding pass now masks the middle eight digits of the national ID.",
        "handoff",
    ),
    ("c", "航站楼验收", "重打乘机凭证后，证件号中央仍是八颗星。", "verification"),
    ("d", "复核结论", "货运面单打印一律不显示客户手机号码。", "decision"),
    (
        "e",
        "quiet hours",
        "For the Moonlake pager, silence all noncritical alerts from midnight until six.",
        "preference",
    ),
    ("f", "值班交接", "月湖夜间呼叫器零点至清晨六点只放行紧急告警。", "handoff"),
    ("g", "夜间值班", "星河呼叫器周末也要发送低优先级通知。", "preference"),
    (
        "h",
        "断点恢复",
        "青松上传服务中断重连，客户端从已确认的最后一个分块继续。",
        "decision",
    ),
    (
        "i",
        "Network drill",
        "Pine file transfer resumes at the most recently acknowledged chunk after a disconnect.",
        "verification",
    ),
    ("j", "检查点", "日志系统的数据库检查点每十分钟写盘。", "decision"),
    (
        "k",
        "vector entry",
        "openGauss dispatches vector MERGE batches to ExecVecMerge in vecmergeinto.cpp.",
        "handoff",
    ),
    (
        "l",
        "执行器分支",
        "在 openGauss 列存 MERGE 的未匹配分支，调用 ExecVecInsert 追加记录。",
        "decision",
    ),
    (
        "m",
        "回归脚本",
        "openGauss 的 single_node_mergeinto.sql 包含未匹配时插入的回归用例。",
        "verification",
    ),
    ("n", "时间预算", "数据看板刷新请求最多等待三秒。", "decision"),
    (
        "o",
        "slow response",
        "The dashboard refresh timed out at 3000 ms in the acceptance check.",
        "verification",
    ),
    ("p", "默认超时", "身份服务签发临时令牌的超时是三秒。", "decision"),
    ("q", "主题色", "编译器项目的日志查看器要用浅色界面。", "preference"),
    (
        "r",
        "layout review",
        "The compiler log viewer starts with a light background by default.",
        "verification",
    ),
]
CASES = [
    ("登机牌", "abc"),
    ("boarding pass", "abc"),
    ("quiet hours", "ef"),
    ("断点恢复", "hi"),
    ("ExecVecMerge", "klm"),
    ("single_node_mergeinto", "klm"),
    ("时间预算", "no"),
    ("layout review", "qr"),
    ("货运面单", "d"),
    ("星河", "g"),
    ("临时令牌", "p"),
    ("库存预测", ""),
]


HOLDOUT_ROWS = [
    ("a", "限流窗口", "珊瑚商户导出接口每分钟最多允许五次请求。", "decision"),
    (
        "b",
        "API test",
        "The Coral merchant export endpoint rejected call six in one minute.",
        "verification",
    ),
    ("c", "访客登录", "访客每分钟输错五次密码后暂停登录。", "decision"),
    ("d", "无纸化", "财务要求国内差旅报销改用电子票据，不再收纸质发票。", "decision"),
    (
        "e",
        "UAT",
        "Domestic travel reimbursements now accept digital receipts only. The paper invoice submission was refused.",
        "verification",
    ),
    ("f", "去重键", "回音队列重复投递时，使用消息编号去重。", "decision"),
    (
        "g",
        "Reliability lab",
        "The Echo queue delivered the same message twice. Its ID prevented double processing.",
        "verification",
    ),
    ("h", "重复购买", "商店允许同一个用户重复购买相同商品。", "preference"),
    ("i", "阅读习惯", "周末我只想听不超过半小时的历史播客。", "preference"),
    (
        "j",
        "playlist",
        "For weekend listening keep history podcasts at thirty minutes or less.",
        "handoff",
    ),
    ("k", "课表", "历史课周末每节课三十分钟。", "decision"),
    ("l", "回读路径", "HeteroKB 的项目手册会核对记忆的版本，再打开全文。", "handoff"),
    (
        "m",
        "UI smoke",
        "The HeteroKB memory handbook test opens a reading group and verifies the original revision.",
        "verification",
    ),
    ("n", "项目评审", "为电商系统新增用户手册，运营负责复核版本。", "handoff"),
]
HOLDOUT_QUERIES = [
    ("限流窗口", "ab"),
    ("访客登录", "c"),
    ("无纸化", "de"),
    ("去重键", "fg"),
    ("重复购买", "h"),
    ("阅读习惯", "ij"),
    ("课表", "k"),
    ("回读路径", "lm"),
    ("项目评审", "n"),
    ("水库调度", ""),
]


def fixture(base, rows):
    ws = base / "workspace"
    src = base / "src"
    src.mkdir()
    (src / "note.md").write_text("Unrelated notes.", encoding="utf8")
    subprocess.run(
        [
            BIN / "kb.exe",
            "ingest",
            "--root",
            src,
            "--data-dir",
            ws,
            "--embedding",
            "test",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        timeout=60,
    )
    profile = base / "profile.json"
    profile.write_text(
        json.dumps(
            dict(
                version=1,
                workspace_id="lab",
                scope_id="work",
                principal_id="author",
                whole_workspace=True,
                allow_memory=True,
                allow_excerpts=True,
                allow_model=True,
                allow_write=True,
                data_dir=str(ws),
                kb_path=str(BIN / "kb.exe"),
            )
        )
    )
    author = Session(profile)
    try:
        for row in rows:
            author.put(*row)
    finally:
        author.close()
    return profile


def command(profile):
    return [
        BIN / "kb.exe",
        "memory-curate",
        "--profile",
        profile,
        "--data-dir",
        profile.parent / "workspace",
        "--share-memory",
        "yes",
    ]


def score(profile):
    client = Session(profile)
    cases = []
    try:
        for query, expected in CASES:
            reply = client.call("recall_memories", query=query, limit=3)
            ids = []
            for hit in reply["citations"]:
                ref = client.call(
                    "get_evidence",
                    object_id=hit["object_id"],
                    file_version=hit["file_version"],
                )
                key = hit["object_id"].split(":")[1]
                assert ref["text"] == next(r[2] for r in ROWS if r[0] == key)
                assert hit.get("highlight", "") in ref["text"]
                ids.append(key)
            cases.append(
                dict(
                    query=query,
                    target=expected,
                    returned=ids,
                    matched=len(set(expected) & set(ids)),
                    extra=sorted(set(ids) - set(expected)),
                    missed=sorted(set(expected) - set(ids)),
                )
            )
    finally:
        client.close()
    return dict(
        found=sum(q["matched"] for q in cases),
        expected=sum(len(q["target"]) for q in cases),
        wrong=sum(len(q["extra"]) for q in cases),
        complete=sum(not q["missed"] and not q["extra"] for q in cases),
        cases=cases,
    )


def test_live(base, key):
    rows = ROWS.copy()
    random.Random(164).shuffle(rows)
    profile = fixture(base, rows)
    results = {"rules": score(profile)}
    cmd = command(profile) + [
        "--key-file",
        key,
        "--api-url",
        "https://api.deepseek.com",
        "--llm-model",
        "deepseek-flash",
        "--protocol",
        "chat_completions",
    ]
    start = time.monotonic()
    proc = subprocess.run(cmd, capture_output=True, encoding="utf8", timeout=125)
    if proc.returncode:
        raise RuntimeError(proc.stderr[:270])
    results["curation"] = json.loads(proc.stdout)
    results["curation"]["seconds"] = round(time.monotonic() - start, 2)
    results["llm"] = score(profile)
    client = Session(profile)
    try:
        book = client.call("recall_memories", mode="handbook", limit=30)
        assert all(
            h["excerpt"] in next(r[2] for r in ROWS if r[0] == h["object_id"][7:])
            for h in book["citations"]
        )
        results["handbook"] = dict(
            groups=len(book["topics"]),
            notes=len(book["citations"]),
            excerpt_chars=sum(len(h["excerpt"]) for h in book["citations"]),
        )
    finally:
        client.close()
    for name, entry in results.items():
        print(name, {k: v for k, v in entry.items() if k != "cases"})
    return results


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--key-file", required=True, type=Path)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--holdout", action="store_true")
    args = ap.parse_args()
    if args.holdout:
        ROWS, CASES = HOLDOUT_ROWS, HOLDOUT_QUERIES
    with tempfile.TemporaryDirectory(prefix="hkb-curation-") as d:
        report = test_live(Path(d), args.key_file.resolve())
    args.output.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf8"
    )
