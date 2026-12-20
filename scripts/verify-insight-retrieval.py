"""Synthetic retrieval check. Run on a dedicated index of campaign region summaries."""
import argparse
import json
import os
from pathlib import Path
import subprocess

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "federation"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kb", required=True)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--llm-key-file", type=Path, help="Opt in to sending the synthetic question and catalog to DeepSeek")
    args = parser.parse_args()
    env = dict(os.environ, KB_ENGINE_MANIFEST=str(FIX / "campaign.json"))
    env.pop("KB_ENGINE_MANIFESTS", None)

    def kb(*cmd):
        result = subprocess.run([args.kb, *cmd, "--data-dir", str(args.data_dir)],
                                capture_output=True, env=env, timeout=120)
        if result.returncode:
            raise RuntimeError(result.stderr.decode("utf8", errors="replace")[:400])
        return json.loads(result.stdout)

    # Independent oracle using fixture generation, not the query under test.
    sums = [[0] * 31 for _ in range(13)]
    for i in range(1, 1_000_001):
        if i % 97:
            m, region = 1 + i % 12, i % 31
            sums[m][region] += 80000 if region == 7 and m == 12 else 1000 + i % 6000
    correct = dict(hybrid1=0, hybrid5=0, ranked=0, cited=0)
    months = [2, 4, 6, 8, 10, 12]
    for m in months:
        gold = max(range(31), key=sums[m].__getitem__)
        name = f"region_id-{gold}.md"
        hybrid = kb("search", f"第 {m} 期销售总额最高的是哪个地区？", "--retrieval-mode",
                    "hybrid", "--top-k", "5", "--limit", "5")
        hits = [Path(e["source"]["path"]).name for e in hybrid["evidence"]]
        correct["hybrid1"] += hits[:1] == [name]
        correct["hybrid5"] += name in hits[:5]
        report = kb("sql", "--file", str(FIX / "ranked-insight.sql"), "--params", json.dumps([m]))
        rows = report["rows"]
        ok = rows[0]["region_id"] == gold and rows[0]["revenue"] == sums[m][gold]
        correct["ranked"] += ok
        cited = False
        for row in rows:
            if row["path"] is None or Path(row["path"]).name != name:
                continue
            evidence = kb("evidence", "--object-id", row["object_id"],
                          "--file-version", str(row["file_version"]))
            if evidence["status"] == "current" and any(
                line.startswith(f"| {m} |") and f"| {sums[m][gold]} |" in line
                for line in evidence["text"].splitlines()
            ):
                cited = True
                break
        correct["cited"] += ok and cited
        print(m, gold, hits[:1], ok, cited, flush=True)
    print(json.dumps(correct))
    if correct["cited"] != len(months):
        raise RuntimeError("wrong or unsupported result")
    if args.llm_key_file:
        question = "仅在这次销售摘要知识库的向量检索候选中回答。先在 knowledge.chunks 用文本“哪个地区12月销售额异常上升？”检索最相近的5条片段，关联 knowledge.current_objects 验证引用。文件名按 region_id-地区编号.md 命名。将地区编号与 remote.sales 的 region_id 对应，按地区和 month_id 计算第11和12期的 amount 总额，用相邻两期总额差选出12期正增长金额最大的候选地区。并列取向量排名最靠前的片段。只输出1行，依次是地区编号、12期总额、增长金额、object_id、file_version。"
        gold = kb("sql", "--file", str(FIX / "verified-insight.sql"), "--params",
                  json.dumps(["哪个地区12月销售额异常上升？"], ensure_ascii=False))["rows"][0]
        wanted = [gold[k] for k in ("region_id", "revenue", "delta", "object_id", "file_version")]
        answer = kb("ask", "--question", question, "--api-url", "https://api.deepseek.com",
                    "--key-file", str(args.llm_key_file), "--model", "deepseek-flash",
                    "--protocol", "chat_completions", "--timeout-ms", "120000")
        result = answer.get("result", {})
        if [[r[k] for k in result["columns"]] for r in result.get("rows", [])] != [wanted]:
            raise RuntimeError("wrong NL2SQL answer or citation")
        print("Verified multimodal NL2SQL", answer["attempts"])


if __name__ == "__main__":
    main()
