"""Real hybrid A/B against a disposable loopback S3 service. No cloud options."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import gc
import json
import logging
import math
import os
from pathlib import Path
from statistics import median, mean
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

import psutil
from moto.server import ThreadedMotoServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integrations" / "s3"))
from kb_s3 import Bucket, require  # noqa: E402

# Each held-out question has one specific reference document. The near misses
# intentionally share the main topic. Never write the questions into the corpus.
CASES = [
    (
        "轮渡",
        "大雾时海峡轮渡暂停营业，退款原路退回银行卡。",
        "渡船因天气取消后钱退到哪里",
    ),
    (
        "数据库",
        "数据库从库在断网重连时先检查复制位点，再重放日志。",
        "只读副本掉线恢复时第一步要核对什么",
    ),
    ("展览", "博物馆展览周四为学生免费提供语音导览。", "学生哪天可以免费听讲解"),
    (
        "烘焙",
        "面包第二次发酵放入烤箱并放一碗热水保持湿度。",
        "二发怎么避免面团表皮干燥",
    ),
    ("天文", "天文台在流星雨高峰期仅接受线上实名预约。", "去观测流星雨要如何订票"),
    (
        "音乐",
        "交响乐团排练前，双簧管首先为全团提供标准音。",
        "管弦乐队合奏前用什么乐器定音",
    ),
    (
        "园艺",
        "盆栽兰花换盆后放在阴凉通风处，三天内避免暴晒。",
        "刚移植的兰花该摆在哪里",
    ),
    ("访客", "园区访客从北门进入，必须向前台出示预约二维码。", "来宾应走哪个入口报到"),
    (
        "支付",
        "支付回调重复投递时，按交易流水号去重并返回成功。",
        "怎样处理重复的付款通知",
    ),
    (
        "滑雪",
        "青少年滑雪训练队周六在东坡练习急停和转弯。",
        "孩子星期六去哪个雪坡学刹车",
    ),
    ("摄影", "夜景摄影使用三脚架和两秒延时快门减少抖动。", "夜晚拍照怎样消除手震"),
    (
        "构建",
        "提交合并请求后，构建服务器必须先跑接口兼容测试。",
        "代码合并前流水线必须通过哪种检查",
    ),
]
DISTRACTORS = [
    "内部周报下周发送给组长。",
    "采购预算已批准，设备月底交货。",
    "旧版说明书在资料室留档。",
    "新员工培训定在周五下午。",
    "团队临时会议推迟一小时。",
]


class Sample:
    def __init__(self):
        self.stop = threading.Event()
        self.proc = psutil.Process()
        self.peak = self.idle = 0
        self.thread = threading.Thread(target=self.monitor, daemon=True)

    def measure(self):
        rss = 0
        for child in self.proc.children(recursive=True):
            try:
                rss += child.memory_info().rss
            except psutil.Error:
                continue
        self.peak = max(self.peak, rss)
        return rss

    def monitor(self):
        while not self.stop.wait(0.02):
            self.measure()

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.thread.join()
        self.idle = self.measure()


def compare(kb, model, root, url):
    def run(*cmd):
        res = subprocess.run(
            [kb, *cmd], encoding="utf8", capture_output=True, timeout=480
        )
        require(res.returncode == 0, res.stderr[-500:])
        return json.loads(res.stdout)

    def bucket(layout, probes=0, cache=None, base=None):
        return Bucket(
            SimpleNamespace(
                bucket="test-resident",
                prefix=layout,
                oss_region=None,
                oss_internal=False,
                oss_windows_credential=False,
                endpoint=url,
                index_cache=cache,
                cache_mib=64,
                layout=layout,
                probes=probes,
                base=base,
                model_dir=model,
            )
        )

    bucket("compact").client.create_bucket(Bucket="test-resident")
    ws = root / "ws"
    src = root / "src"
    src.mkdir()
    for n, (subject, text, _) in enumerate(CASES):
        for j, body in enumerate([text] + DISTRACTORS):
            (src / f"topic-{n:02}-{j}.md").write_text(
                f"KBX_{n:02}_{j} {subject}记录。{body}", encoding="utf8"
            )
    sid = run(
        "large-source", "register", ws, src, "md", model, "--files-per-part", "6"
    )["source_id"]
    scanned = run("large-source", "scan", ws, sid)
    assert scanned["published"] == len(CASES)
    print("E5 scan ready", flush=True)
    snapshots = {}
    for layout in ("compact", "tiered"):
        snapshots[layout] = bucket(layout).publish(kb, ws, root / layout)["snapshot"]
    snap = snapshots["tiered"]
    same = bucket("tiered", base=snap).publish(kb, ws, root / "unchanged")
    assert same["snapshot"] == snap and same["uploaded"] == 0
    (src / "topic-03-1.md").write_text(
        "KBX_03_1 筹备烘焙课，采购烤盘。", encoding="utf8"
    )
    run("large-source", "scan", ws, sid, "--refresh")
    delta = bucket("tiered", base=snap).publish(kb, ws, root / "updated")
    assert delta["changed_shards"] == 1 and delta["unchanged_shards"] == len(CASES) - 1
    src.rename(root / "removed-src")
    ws.rename(root / "removed-ws")
    report = dict(
        files=len(CASES) * 6,
        shards=len(CASES),
        model="multilingual-e5-small",
        top_k=5,
        backend="Moto loopback",
        delta_reused=delta["unchanged_shards"],
        runs={},
    )
    if args.soak:
        return soak(
            kb, root, bucket("tiered", 0, root / "soak-cache"), snap, delta["snapshot"]
        )
    reference = []
    for name, layout, probes in (
        ("v2_full", "compact", 0),
        ("v3_full", "tiered", 0),
        ("v3_4", "tiered", 4),
        ("v3_2", "tiered", 2),
    ):
        cache = root / ("cache-" + name)
        store = bucket(layout, probes, cache)
        snap = snapshots[layout]
        transfer = []
        get = store.client.get_object

        def measured(**kw):
            response = get(**kw)
            transfer.append(response["ContentLength"])
            return response

        store.client.get_object = measured
        records = []

        def search(q):
            transfer.clear()
            start = time.perf_counter()
            reply = store.query(
                kb,
                snap,
                [
                    "search",
                    q,
                    "--top-k",
                    "5",
                    "--limit",
                    "5",
                    "--retrieval-mode",
                    "hybrid",
                    "--hops",
                    "0",
                ],
                root,
            )
            rows = reply["result"]["evidence"]
            assert rows and all(r["source"]["source_id"] == sid for r in rows)
            return dict(
                ms=round((time.perf_counter() - start) * 1000, 2),
                download=sum(transfer),
                gets=len(transfer),
                shards=reply["shards_read"],
            ), rows

        try:
            gc.collect()
            with Sample() as sample:
                cold, first = search("KBX_01_0 数据库的处理步骤")
                for n, (_, _, q) in enumerate(CASES):
                    item, rows = search(q)
                    ids = [r["object_id"] for r in rows]
                    if layout == "compact":
                        reference.append(ids)
                    elif probes == 0:
                        assert ids == reference[n], (n, ids, reference[n])
                    item["overlap"] = len(set(ids) & set(reference[n])) / 5
                    item["gold_rank"] = next(
                        (
                            i + 1
                            for i, r in enumerate(rows)
                            if f"KBX_{n:02}_0 " in r["excerpt"]
                        ),
                        None,
                    )
                    records.append(item)
            if layout == "tiered":
                assert store.worker.starts == 1
            row = first[0]
            proof = store.query(
                kb,
                snap,
                [
                    "evidence",
                    "--object-id",
                    row["object_id"],
                    "--file-version",
                    str(row["source"]["version"]),
                ],
                root,
            )["result"]
            assert (
                proof["status"] == "current"
                and proof["source"]["file_hash"] == row["source"]["file_hash"]
            )
            latency = sorted(r["ms"] for r in records)
            stats = dict(
                cold=cold,
                queries=len(records),
                p50=round(median(latency), 2),
                p95=latency[math.ceil(0.95 * len(records)) - 1],
                peak_engine_rss=sample.peak,
                idle_engine_rss=sample.idle,
                recall_at_1=sum(i["gold_rank"] == 1 for i in records) / len(records),
                recall_at_5=sum(i["gold_rank"] is not None for i in records)
                / len(records),
                overlap_at_5=mean(i["overlap"] for i in records),
                mean_download=round(mean(r["download"] for r in records)),
                cache_bytes=sum(f.stat().st_size for f in cache.glob("*.kb-block")),
            )
            print(name, stats, flush=True)
            report["runs"][name] = dict(**stats, records=records)
        finally:
            store.close()
    return report


def soak(kb, root, store, snap, new):
    from cloud_admin import activate, collect

    pointer = root / "pin"
    activate(store, snap, pointer)

    def search(q, full=False, limit=5):
        version = pointer.read_text("ascii")
        started = time.perf_counter()
        reply = store.query(
            kb,
            version,
            [
                "search",
                q,
                "--top-k",
                str(limit),
                "--limit",
                str(limit),
                "--retrieval-mode",
                "hybrid",
                "--hops",
                "0",
            ],
            root,
            exhaustive=full,
        )
        assert reply["snapshot"] == version and reply["result"]["evidence"]
        return dict(
            ms=round((time.perf_counter() - started) * 1e3, 1),
            shards=reply["shards_read"],
            ids=[r["object_id"] for r in reply["result"]["evidence"]],
            text=" ".join(r["excerpt"] for r in reply["result"]["evidence"]),
        )

    try:
        store.adaptive = True
        pairs = []
        baseline = []
        for i in range(6):
            terms = [f"KBX_{n:02}_0" for n in (i, i + 6)]
            q = " 和 ".join(terms) + " 分别有什么规定"
            store.adaptive = False
            before = search(q, full=True, limit=10)["text"]
            baseline.append(sum(t in before for t in terms))
            store.adaptive = True
            result = search(q, limit=10)
            assert (
                result["shards"] == 12
                and result["ids"] == search(q, full=True, limit=10)["ids"]
            )
            pairs.append(sum(t in result["text"] for t in terms))
        print("multi", baseline, pairs, flush=True)
        assert min(pairs) == 2
        single = [search(q) for _, _, q in CASES]
        gold = sum(f"KBX_{n:02}_0" in r["text"] for n, r in enumerate(single))
        timings = []
        memory = []
        with Sample() as sample, ThreadPoolExecutor(max_workers=3) as pool:
            for step in range(8):
                jobs = [pool.submit(search, q) for _, _, q in CASES]
                if step in (2, 5):
                    activate(store, new if step == 2 else snap, pointer)
                rows = [j.result(timeout=90) for j in jobs]
                timings.extend(r["ms"] for r in rows)
                memory.append(sample.measure())
                print("round", step + 1, memory[-1], flush=True)
        assert store.worker.starts == 1
        store.close()
        preview = collect(store, [new], snap)
        assert preview["objects"] == 1 and preview["deleted"] == 0
        try:
            collect(store, [snap], snap)
        except ValueError:
            pass
        else:
            raise AssertionError("could retire active version")
        assert collect(store, [new], snap, preview["plan"])["deleted"] == 1
        assert search("KBX_01_0")["text"]
        return dict(
            requests=len(timings),
            parallel_callers=3,
            p50_ms=median(timings),
            p95_ms=sorted(timings)[math.ceil(0.95 * len(timings)) - 1],
            worker_peak=sample.peak,
            worker_rss=memory,
            switches=2,
            adaptive_recall5=gold / len(CASES),
            adaptive_shards=[r["shards"] for r in single],
            baseline_at10=baseline,
            multi_at10=pairs,
            retirement_verified=True,
        )
    finally:
        store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--kb", type=Path, default=Path("target/release/kb.exe"))
    parser.add_argument(
        "--model", type=Path, default=Path(".local/models/multilingual-e5-small")
    )
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--soak", action="store_true")
    args = parser.parse_args()
    require(__debug__ and not args.report.exists(), "use assertions and a new report")
    os.environ.update(
        AWS_DEFAULT_REGION="us-east-1",
        AWS_EC2_METADATA_DISABLED="true",
        AWS_ACCESS_KEY_ID="test",
        AWS_SECRET_ACCESS_KEY="test",
        NO_PROXY="127.0.0.1",
    )
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    server = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    server.start()
    try:
        with tempfile.TemporaryDirectory(dir=".local") as tmp:
            report = compare(
                args.kb.resolve(),
                args.model.resolve(),
                Path(tmp).resolve(),
                "http://127.0.0.1:" + str(server.get_host_and_port()[1]),
            )
            report["status"] = "PASS"
            args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    finally:
        server.stop()
