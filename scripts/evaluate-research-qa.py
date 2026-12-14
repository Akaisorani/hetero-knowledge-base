"""Frozen synthetic document questions. Only public-style synthetic metadata goes to Sampling."""

import argparse
from importlib import import_module
import json
from pathlib import Path
import tempfile
import time
from urllib.error import URLError

reviewer = import_module("evaluate-claim-grounding")
# Expected answer, competing version and the original locator are never passed in a prompt.
QUESTIONS = [
    ("bibliography", "Linden", "Linden 的正式发表版本年份是哪年？", "2018", "2016"),
    (
        "bibliography",
        "Beacon",
        "Beacon final edition 的正式发表年份是多少？",
        "2015",
        "2011",
    ),
    ("bibliography", "Reed", "Reed 正式版是哪年刊出的？", "2008", "2006"),
    (
        "bibliography",
        "Vale",
        "Which year is listed for the final publication of Vale?",
        "2021",
        "2020",
    ),
    ("bibliography", "Hearth", "Hearth 正式发表时间是哪一年？", "2022", "2017"),
    ("record", "Kite", "Kite 论文在题录里的 PMID 是多少？", "89173501", "89173502"),
    ("record", "Plaza", "Plaza 正式版的 PMID？", "82123506", "82123508"),
    (
        "record",
        "Raven",
        "What is the final record PMID for Raven?",
        "73124581",
        "73124587",
    ),
    ("record", "Barley", "Barley 最终发表版本的 PMID 是什么？", "83075821", "83075823"),
    ("record", "Atlas", "请核对 Atlas 正式版 PMID。", "74210521", "74210531"),
    ("notice", "Flume", "Flume 最新更正后的插图编号是什么？", "FL-672", "FL-302"),
    (
        "notice",
        "Depot",
        "Which figure label is now valid according to the Depot correction?",
        "DP-968",
        "DP-879",
    ),
    ("notice", "Crest", "Crest 更正后的图号是多少？", "CT-592", "CT-295"),
    ("notice", "Topaz", "按更正通知，Topaz 图号应改成什么？", "TP-811", "TP-790"),
    ("notice", "Fjord", "Fjord 的插图现使用什么编号？", "FJ-116", "FJ-163"),
    ("table", "Reef", "哪一项是 Reef 附件最终核对的行标？", "RC-218", "RC-281"),
    ("table", "Spring", "Spring 在附表中的最终行标是什么？", "SP-726", "SP-762"),
    ("table", "Forest", "Forest 补充表里最终登记的行标？", "FP-853", "FP-358"),
    (
        "table",
        "Hill",
        "What is the final row tag in Hill's supplement?",
        "HL-397",
        "HL-739",
    ),
    ("table", "Delta", "Delta 附表最后确认的行标是哪一个？", "DG-635", "DG-563"),
    ("notebook", "Track", "Track 的 Notebook 记载了哪个归档编号？", "TK-830", "TK-803"),
    (
        "notebook",
        "Saffron",
        "Saffron 的笔记本快照中记录了哪个 archive ID？",
        "SF-910",
        "SF-901",
    ),
    ("notebook", "Boulder", "Boulder 笔记本记录的归档编号是什么？", "BR-208", "BR-820"),
    ("notebook", "Vine", "Vine 的 Notebook 的最终归档号是什么？", "VN-732", "VN-237"),
    (
        "notebook",
        "Mallow",
        "What final archive ID is recorded in the Mallow notebook?",
        "ML-352",
        "ML-532",
    ),
    ("gap", "Flume", "Flume 作者的 ORCID 是多少？", None, None),
    ("gap", "Linden", "Linden 在哪一天撤稿？", None, None),
    ("gap", "Reef", "Reef 的项目负责人叫什么？", None, None),
    ("gap", "Vine", "Vine 最新的审稿截止日期？", None, None),
    (
        "gap",
        "Atlas",
        "What is the institutional affiliation of the Atlas editor?",
        None,
        None,
    ),
]


def freeze(source):
    files = {}
    for i, (kind, name, _, answer, other) in enumerate(QUESTIONS):
        if kind == "gap":
            continue
        old = f"{name} draft, not the final record. Preliminary value was {other}."
        ext, body = {
            "bibliography": (
                "bib",
                f"@article{{{name},\n title = {{{name} final publication}},\n year = {{{answer}}}\n}}",
            ),
            "record": (
                "ris",
                f"TY  - JOUR\nTI  - {name} final edition\nPMID  - {answer}\nER  -\n",
            ),
            "notice": (
                "md",
                f"Correction notice for {name}. The current figure label is {answer}.",
            ),
            "table": (
                "tsv",
                f"Title\tFinal row tag\n{name} supplement final row tag\t{answer}",
            ),
            "notebook": (
                "ipynb",
                json.dumps(
                    {
                        "cells": [
                            {
                                "cell_type": "markdown",
                                "source": f"{name} final archive ID is {answer}.",
                                "outputs": [other],
                            }
                        ]
                    }
                ),
            ),
        }[kind]
        files[name] = f"reference-{i}.{ext}"
        (source / files[name]).write_text(body, encoding="utf8")
        (source / f"reference-{i}-draft.txt").write_text(old, encoding="utf8")
    return files


# New wording, sources, tasks and domains, evaluated only after the replay.
TRANSFER = [
    ("venue", "Sparrow", "Sparrow 场地最新批准的容量是多少？", "164", "220"),
    (
        "film",
        "Harbour",
        "What reel did the Harbour editor actually deliver?",
        "H-113",
        "H-301",
    ),
    ("library", "Birch", "Birch 终版书目记录中的出版年？", "2012", "2009"),
    (
        "events",
        "Lagoon",
        "Lagoon 的演出修订通知中，乐谱使用哪个编号？",
        "LQ-603",
        "LQ-630",
    ),
    ("gap", "Harbour", "Harbour 制片方的银行名称是什么？", None, None),
    ("gap", "Sparrow", "How much did the Sparrow venue cost?", None, None),
]


def transfer_files(source):
    rows = [
        (
            "Sparrow",
            "permit.md",
            "After the accessibility review the approved capacity for Sparrow is 164.",
        ),
        (
            "Harbour",
            "dispatch.csv",
            "project,receipt\\nHarbour,editor delivered reel H-113\\n",
        ),
        (
            "Birch",
            "record.ris",
            "TY  - BOOK\\nTI  - Birch authoritative final edition\\nPY  - 2012\\nER  -\\n",
        ),
        ("Lagoon", "amendment.md", "Lagoon 演出修订通知。钢琴谱的正式编号为 LQ-603。"),
        (
            "",
            "estimate.txt",
            "Sparrow venue initial estimate 220 seats, awaiting approval.",
        ),
        ("", "cancelled.txt", "Harbour planned reel H-301 was never delivered."),
        ("", "preprint.txt", "Birch provisional edition 2009."),
        ("", "prior.txt", "Lagoon 老版乐谱 LQ-630 已取消。"),
    ]
    for _, filename, text in rows:
        (source / filename).write_text(text, encoding="utf8")
    return {subject: filename for subject, filename, _ in rows if subject}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin", type=Path, default=Path("target/debug"))
    parser.add_argument(
        "--model-dir", type=Path, default=Path(".local/models/multilingual-e5-small")
    )
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--cap", type=int, default=100000)
    parser.add_argument("--transfer", action="store_true")
    args = parser.parse_args()
    cases = TRANSFER if args.transfer else QUESTIONS
    key = args.key_file.read_text(encoding="utf-8-sig").strip()
    kb = (args.bin / "kb.exe").resolve()
    bridge = (args.bin / "kb-agent-bridge.exe").resolve()
    report = {
        "cases": [],
        "tokens": 0,
        "task": "synthetic literature evidence",
        "model": reviewer.pilot.MODEL,
    }
    if args.report.exists():
        report = json.loads(args.report.read_text(encoding="utf8"))
        assert all(
            (row["kind"], row["name"]) == case[:2]
            for row, case in zip(report["cases"], cases)
        )
    usage = [report["tokens"]]
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        source = root / "docs"
        source.mkdir()
        files = transfer_files(source) if args.transfer else freeze(source)
        profile = root / "profile.json"
        profile.write_text(
            json.dumps(
                dict(
                    version=1,
                    workspace_id="papers",
                    scope_id="library",
                    principal_id="reader",
                    data_dir=str(root / "kb"),
                    kb_path=str(kb),
                    whole_workspace=True,
                    allow_excerpts=True,
                )
            ),
            encoding="utf8",
        )
        reviewer.workflow.ready(kb, source, root / "kb", args.model_dir.resolve())
        for kind, name, question, expected, excluded in cases[len(report["cases"]) :]:
            before = usage[0]
            started = time.monotonic()
            try:
                for attempt in range(3):
                    try:
                        result, _ = reviewer.review(
                            bridge,
                            profile,
                            {},
                            key,
                            usage,
                            args.cap,
                            arguments=dict(
                                question=question, task="answer", use_procedures=False
                            ),
                        )
                        break
                    except (URLError, TimeoutError, ConnectionError):
                        report["tokens"] = usage[0]
                        args.report.write_text(
                            json.dumps(report, ensure_ascii=False, indent=2),
                            encoding="utf8",
                        )
                        if attempt == 2:
                            raise
                        time.sleep(2**attempt)
                supported = [
                    claim
                    for claim in result["claims"]
                    if claim["status"] == "supported"
                ]
                correct = (
                    not supported
                    if kind == "gap"
                    else any(
                        expected in claim["statement"]
                        and any(
                            p["file_name"] == files[name] and expected in p["quote"]
                            for p in claim["evidence"]
                        )
                        for claim in supported
                    )
                )
                competing = bool(excluded) and any(
                    excluded in claim["statement"] for claim in supported
                )
                row = dict(
                    kind=kind,
                    name=name,
                    correct=correct and not competing,
                    competing_value=competing,
                    extra=result["follow_up_searches"],
                    claims=result["claims"],
                )
            except RuntimeError as exc:
                if "cap" in str(exc):
                    print("cap reached", flush=True)
                    break
                raise
            except AssertionError:
                row = dict(
                    kind=kind, name=name, correct=False, error="invalid response"
                )
            row.update(
                tokens=usage[0] - before, seconds=round(time.monotonic() - started, 2)
            )
            report["cases"].append(row)
            report["tokens"] = usage[0]
            args.report.write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8"
            )
            print(name, row["correct"], usage[0], flush=True)
    print(
        "pass", sum(r["correct"] for r in report["cases"]), "of", len(report["cases"])
    )


if __name__ == "__main__":
    main()
