import os
import json
import subprocess
import tempfile
from pathlib import Path
from uuid import uuid4
import argparse

parser = argparse.ArgumentParser(
    description="Opt-in live heading synthesis with synthetic data"
)
parser.add_argument("--kb", type=Path, required=True)
parser.add_argument("--key-file", type=Path, required=True)
args = parser.parse_args()
kb = args.kb.resolve()
with tempfile.TemporaryDirectory() as tmp:
    d = Path(tmp)
    db = d / "db"
    src = d / "src"
    src.mkdir()

    def run(*a):
        env = dict(os.environ, KB_LLM_PROFILE=profile, LOCALAPPDATA=str(d / "home"))
        if a[0] == "__maintain-facts":
            env.update(
                KB_LLM_API_KEY=args.key_file.read_text(encoding="utf8").strip(),
                KB_LLM_MODEL="deepseek-flash",
                KB_LLM_PROTOCOL="chat_completions",
                KB_LLM_API_URL="https://api.deepseek.com/v1",
            )
        p = subprocess.run(
            [kb, *a], env=env, capture_output=True, encoding="utf8", timeout=90
        )
        if p.returncode:
            raise RuntimeError(p.stderr[-340:])
        return json.loads(p.stdout)

    profile = uuid4().hex
    for i, t in enumerate(
        [
            "昨天下午大家又聚到一起讨论了很久，最后决定把蓝桉物流的夜间发货截止时间从九点改成晚上十点。",
            "新版本发布后，蓝桉物流的订单同步接口每隔五分钟超时，需要在节前扩容，负责人小李。",
        ]
    ):
        (src / f"{i}.md").write_text(t, encoding="utf8")
    sid = run(
        "large-source", "register", db, src, "md", "test", "--files-per-part", "1"
    )["source_id"]
    run("large-source", "scan", db, sid)

    def query():
        return [
            (h["object_id"], h["summary_title"], h["excerpt"])
            for h in run(
                "search",
                "蓝桉物流",
                "--data-dir",
                db,
                "--retrieval-mode",
                "lexical",
                "--hops",
                "0",
            )["evidence"]
        ]

    before = query()
    print(before, flush=True)
    for _ in range(4):
        r = run("__maintain-facts", db, src)
        print(r, flush=True)
        if not r.get("remaining"):
            break
    after = query()
    print(after, flush=True)
    assert len(after) == 2 and all(
        a[0] == b[0] and a[1] != b[1] and a[2] == b[2] for a, b in zip(before, after)
    )
    assert not run("__maintain-facts", db, src)["remaining"]
    print("PASS persistent titles and no repetition")
