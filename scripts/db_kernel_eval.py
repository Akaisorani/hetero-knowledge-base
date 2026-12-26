"""Score local CPU retrieval and evidence rereads on documented openGauss changes."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile


# Handwritten source notes and synthetic observations, without questions or scores.
# Upstream revisions and product boundaries are pinned in docs/db-kernel-eval.md.
INPUTS = {
    "alerts/storage.txt": "模拟现场。订单表删除两列后用 MERGE INTO 修改分区键，原表能看到记录，按新键查询却少一行。表上禁止跨分区移动。",
    "changes/merge.md": "openGauss !10430 a1ad1263。DROP COLUMN 后 MERGE INTO 可能绕过 DISABLE ROW MOVEMENT，把更新后的记录留在旧分区。定位到 planner.cpp 的 MergeUpdatesPartitionKey。",
    "review/planner.md": "planner.cpp 中 MergeUpdatesPartitionKey 检查 mergeActionList 中 UPDATE 动作的 targetList。连接输出序号不等于属性编号。必须在 preprocess_targetlist 补齐未改列之前调用 targetListHasPartitionKey。",
    "qa/partition.md": "a1ad1263 的 src/test/regress/sql/merge_into_partition_row_movement.sql 构造第四属性是分区键、连接仅三列的情形。禁迁时原分区仍为 10，允许后新分区及按键过滤均能读到 150。",
    "manual/row.md": "openGauss 6.0.0 CREATE TABLE PARTITION 语法含 ENABLE 和 DISABLE ROW MOVEMENT。现场应核实分区表实际建表定义、行迁移开关与各分区边界，勿先修改开关。",
    "manual/gaussdb.md": "华为云 GaussDB 分布式 V2.0-3.x 行迁移管理。开启时更新可以迁往新分区，关闭时跨区更新应报错。若业务明确不允许修改分区键，可关闭行迁移。",
    "alerts/triggers.txt": "模拟现场。两个事务同时操作同一订单，先提交的一方改变分区，另一方带 BEFORE UPDATE 触发器，等待后只看到 UPDATE 0。已允许行迁移。",
    "changes/trigger.md": "openGauss !10442 91e40237 修正跨分区并发更新带 BEFORE 触发器时无声跳过的问题。trigger.cpp 涉及 ExecBRUpdateTriggers 和 ExecBRDeleteTriggers，两个操作都需报告冲突。",
    "review/trigger.md": "trigger.cpp 中 GetTupleForTrigger 返回 TM_Deleted 时，行移动路径需报告 partition table update conflict 或删除冲突。MERGE 已由 ExecMergeMatched 处理，避免重复判断。退出前应释放相关资源。",
    "qa/isolation.md": "91e40237 在 src/test/isolation/specs/trigger-row-movement.spec 使用双会话。move1 提交后 update2、delete2 分别报冲突，行仍为 p=15、v=100。禁迁时普通删除后等待者可跳过。",
    "changes/epq.md": "openGauss !10487 cd4a865c。B 兼容库多表 UPDATE LEFT JOIN 分区表在并发重检阶段出现 partition 0 does not exist。代码入口为 nodeLockRows.cpp 和 ExecLockRows。",
    "review/epq.md": "nodeLockRows.cpp 进入 EvalPlanQualBegin 前后处理外连接未匹配目标。不应复用上一行锁定目标的元组，未匹配的空扩展目标也没有有效 curCtid。对应 multi_update.sql。",
    "alerts/backup.txt": "模拟现场。gs_probackup 跨主机备份，FULL 已成功，切到 PTRACK 增量后枚举目录失败。同机非远程模式正常。",
    "changes/agent.md": "openGauss !10462 11a30175，gs_probackup 的远程 PTRACK 曾失败。控制文件预检过早启动代理，连接数据库前拿不到节点名。补丁改动 backup.cpp、file.cpp。",
    "review/backup.md": "backup.cpp 的 PrecheckBackupChainEncryption 读完控制文件时间线后调用 fio_disconnect。后续连接建立、节点名已知，再启动携带该参数的代理。变更 !10462。",
    "review/files.md": "file.cpp 中 fio_list_dir_impl 要按表空间版本目录做排除检查。若 TABLESPACE_VERSION_DIRECTORY_REAL 尚未初始化，应明确报告启动代理时缺节点名。变更 !10462。",
    "qa/backup.md": "11a30175 增补 src/test/regress/gs_probackup_encrypt.sh，在本机用 ssh 替身执行代理，依次覆盖 FULL、PTRACK。不能据此断定跨机网络及恢复演练已通过。",
    "manual/backup.md": "openGauss 6.0.0 gs_probackup 远程备份使用 --remote-proto=ssh 时，-h 和 --remote-host 应指向同一主机。增量模式为 PTRACK，另有 validate 校验命令。",
    "changes/parent.md": "openGauss !10070 f0e7f24e 修改 gs_probackup 的 backup.cpp 和 help.cpp。显式 --parent-backup-id 要指定有效 FULL 基线，不能选其他类型的最近备份。",
    "notes/scope.md": "巡检约定。先记录服务端及工具的版本和分支，再核对上游变更是否被当前构建包含。openGauss 的补丁提交不能直接作为商业 GaussDB 已修复的证明。",
}

QUESTIONS = {
    "merge-triage": ("删除列后 MERGE INTO 更新分区键，为什么按新键查不到订单？找现场、历史修复、规划器原因和验证脚本。",
                     ["alerts/storage.txt", "changes/merge.md", "review/planner.md", "qa/partition.md"]),
    "merge-review": ("审查 !10430 涉及的规划阶段、属性编号陷阱和对应回归。",
                     ["changes/merge.md", "review/planner.md", "qa/partition.md"]),
    "trigger": ("分区表开启行迁移，BEFORE UPDATE 并发等待后 UPDATE 0，关联哪个修复？锁结果如何处理，双会话怎么复测？",
                ["changes/trigger.md", "review/trigger.md", "qa/isolation.md"]),
    "trigger-review": ("从 ExecBRUpdateTriggers 追查行迁移冲突，为什么 MERGE 要单独处理？对应隔离用例在哪里？",
                       ["changes/trigger.md", "review/trigger.md", "qa/isolation.md"]),
    "backup-triage": ("远程增量备份枚举目录失败，要核对什么主机配置？追查代理初始化、两个代码改动和回归脚本。",
                      ["manual/backup.md", "changes/agent.md", "review/backup.md", "review/files.md", "qa/backup.md"]),
    "backup-review": ("!10462 如何影响预检和遍历目录？找改动原因、两处实现及测试边界。",
                      ["changes/agent.md", "review/backup.md", "review/files.md", "qa/backup.md"]),
    "epq": ("B 兼容模式多表 UPDATE 报 partition 0 does not exist，如何追查 EPQ 路径和回归文件？",
            ["changes/epq.md", "review/epq.md"]),
    "product-boundary": ("GaussDB 分布式 V2.0-3.x 关闭行迁移后跨分区更新应如何表现？能否直接沿用 openGauss 的修复结论？",
                         ["manual/gaussdb.md", "notes/scope.md"]),
}


def digest(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def binary_digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def evaluate(args, home, records, questions):
    db, inputs = home / "db", home / "inputs"
    for name, body in records.items():
        path = inputs / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body.encode())
    binary = binary_digest(args.kb)
    model = json.loads((args.model / "manifest.json").read_text(encoding="utf8"))["id"]

    def run(*cmd):
        tail = [] if cmd[0] == "large-source" else ["--data-dir", db]
        p = subprocess.run([args.kb, *cmd, *tail], encoding="utf8", capture_output=True,
                           env=dict(os.environ, KB_ONNX_DEVICE="cpu"), timeout=180)
        if p.returncode:
            raise RuntimeError(f"{cmd[0]} failed ({p.returncode}): {p.stderr[-500:]}")
        return json.loads(p.stdout)

    if args.shards:
        info = run("large-source", "register", db, inputs, "all", args.model, "--files-per-part", "10")
        scan = run("large-source", "scan", db, info["source_id"])
        if (scan["remaining"] or scan["files"] != len(records) or scan["report"]["failed_paths"]
                or scan["published"] != (len(records) + 9) // 10):
            raise RuntimeError(f"sharded indexing failed: {scan}")
    else:
        info = run("ingest", "--root", inputs, "--extensions", "txt,md", "--model-dir", args.model)
        if info["scan"]["indexed"] != len(records) or info["scan"]["failed_paths"] or info["model"] != model:
            raise RuntimeError(f"indexing failed: {info['scan']}")
    rows, checked = {}, set()
    for case, (query, expected) in questions.items():
        response = run("search", query, "--retrieval-mode", "hybrid", "--hops", "0",
                       "--top-k", "5", "--limit", "5")
        if response["test_embedding"] or response["embedding_model"] != model or response["retrieval_mode"] != "hybrid":
            raise RuntimeError("unexpected retrieval model or mode")
        ranked, intact = [], set()
        for row in response["evidence"][:5]:
            name = Path(row["source"]["path"]).relative_to(inputs).as_posix()
            key = name, row["object_id"], row["source"]["version"]
            if key not in checked:
                proof = run("evidence", "--object-id", key[1], "--file-version", str(key[2]))
                if (proof["status"] != "current" or proof["object_id"] != key[1] or proof["file_version"] != key[2]
                        or Path(proof["source"]["path"]) != inputs / name
                        or proof["source"]["source_id"] != info["source_id"] or records[name] not in proof["text"]):
                    raise RuntimeError(f"reread failed: {name}")
                checked.add(key)
            ranked.append(name)
            if records[name] in row["excerpt"]:
                intact.add(name)
        missing = sorted(set(expected) - intact)
        stage = "retrieval" if set(missing) - set(ranked) else "excerpt" if missing else "pass"
        rows[case] = dict(stage=stage, ranked=ranked, missing=missing)
        print(case, stage, missing, flush=True)
    if binary_digest(args.kb) != binary:
        raise RuntimeError("tested binary changed")
    return dict(binary_sha256=binary, model=model, mode="hybrid", k=5, hops=0, shards=args.shards,
                holdout=args.holdout, input_sha256=digest(records),
                oracle_sha256=digest(questions), files=len(records), verified_objects=len(checked),
                complete=sum(row["stage"] == "pass" for row in rows.values()), total=len(rows),
                expected_documents=sum(len(q[1]) for q in questions.values()),
                missing_documents=sum(len(row["missing"]) for row in rows.values()), cases=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kb", type=Path)
    parser.add_argument("model", type=Path)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, help="Compare a matching baseline and fail on lost evidence.")
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--holdout", action="store_true")
    parser.add_argument("--shards", action="store_true", help="Build ten-file partitions instead of a plain index.")
    args = parser.parse_args()
    records, questions = INPUTS, QUESTIONS
    if args.holdout:
        from db_kernel_eval_holdout import INPUTS as records, QUESTIONS as questions
    previous = None
    if args.baseline:
        if args.baseline.resolve() == args.report.resolve():
            parser.error("baseline and report must be separate files")
        previous = json.loads(args.baseline.read_text(encoding="utf8"))
        if previous["input_sha256"] != digest(records) or previous["oracle_sha256"] != digest(questions):
            parser.error("baseline uses a different corpus or questions")
    with tempfile.TemporaryDirectory(prefix="db-kernel-") as tmp:
        report = evaluate(args, Path(tmp).resolve(), records, questions)
    print("complete", report["complete"], "/", report["total"])
    lost = {}
    if previous:
        for key in ("model", "mode", "k", "hops", "shards", "holdout"):
            if report[key] != previous[key]:
                parser.error(f"baseline mismatch: {key}")
        gained = {}
        for case, row in report["cases"].items():
            before = set(previous["cases"][case]["missing"])
            after = set(row["missing"])
            if after - before:
                lost[case] = sorted(after - before)
            if before - after:
                gained[case] = sorted(before - after)
        report["delta"] = dict(baseline_sha256=previous["binary_sha256"], lost=lost, gained=gained)
        print("lost", lost, "gained", gained)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    return int(bool(lost) or (args.strict and report["complete"] < report["total"]))


if __name__ == "__main__":
    raise SystemExit(main())
