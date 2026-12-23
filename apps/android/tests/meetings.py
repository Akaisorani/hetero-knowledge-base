"""Exercise file import on a disposable Android emulator.

The recording must be visible on the first page of the system picker.
Default offline. An explicit --operator-gpu uses a pre-enrolled test server.
"""

import argparse
from collections import Counter
import json
import re
import time
import xml.etree.ElementTree as ET

import emulator as ui


def select_file(name):
    for _ in range(5):
        time.sleep(1)
        ui.adb("shell", "uiautomator", "dump", "/sdcard/hkb-picker.xml")
        tree = ET.fromstring(ui.adb("exec-out", "cat", "/sdcard/hkb-picker.xml"))
        ui.adb("shell", "rm", "-f", "/sdcard/hkb-picker.xml")
        for node in tree.iter("node"):
            if name in (node.get("text"), node.get("content-desc")):
                x, y, right, bottom = map(int, re.findall(r"\d+", node.get("bounds")))
                ui.adb(
                    "shell",
                    "input",
                    "tap",
                    str((x + right) // 2),
                    str((y + bottom) // 2),
                )
                return
    raise AssertionError("Choose Downloads and ensure the test file is visible")


def sessions():
    return ui.evaluate("request('sessions')")


def run(args):
    if args.operator_gpu:
        if args.file not in ("mobile-en.wav", "mobile-zh.wav") or not ui.evaluate(
            "!!profile?.libraries?.length"
        ):
            raise ValueError(
                "Use the public benchmark audio and an isolated test login"
            )
    elif not ui.evaluate("!!$('#server') && !profile?.libraries"):
        raise ValueError("Use a logged-out test app")
    before = sessions()
    assert not before.get("current")
    old = {s["id"] for s in before["sessions"]}
    if ui.evaluate("!!$('#studio')"):
        ui.click("exitSpeech")
    if args.operator_gpu:
        ui.click("add")
        ui.click("import")
        ui.evaluate("$('#gpu').checked=true;$('#review').checked=true")
        ui.evaluate("$('#proofread').checked=" + json.dumps(args.deepseek))
        ui.evaluate("$('#far').checked=false")
    else:
        ui.click("offline")
        ui.click("importForm")
    ui.evaluate("$('#dialogue').checked=" + json.dumps(args.dialogue))
    ui.click("conference" if args.conference else "audioFile")
    select_file(args.file)
    deadline = time.monotonic() + args.timeout
    while time.monotonic() < deadline:
        time.sleep(1)
        result = sessions()
        assert not result["auto"]
        if not result["sessions"]:
            continue
        s = result["sessions"][0]
        if s["id"] not in old and s["status"] != "running":
            break
    else:
        raise TimeoutError("transcription")
    assert s["status"] == "complete" and not s["saved"] and not s["dropped"]
    assert s["elapsed"] >= 1000 * args.min_seconds
    assert not s["duration"] or abs(s["elapsed"] - s["duration"]) < 500
    rows = []
    while len(rows) < s["count"]:
        params = json.dumps({"session": s["id"], "after": len(rows)})
        batch = ui.evaluate("request('sessions'," + params + ").then(d=>d.rows)")
        assert batch
        rows.extend(batch)
    assert all(
        r["text"] and r["state"] == "local" and r["start"] < r["end"] for r in rows
    )
    assert all(a["end"] <= b["start"] for a, b in zip(rows, rows[1:]))
    languages = Counter(r["lang"] for r in rows)
    voices = Counter(r["voice"] for r in rows)
    print({key: s[key] for key in ("elapsed", "wall", "count", "checks", "dropped")})
    print("languages", languages, "voices", voices)
    if args.silence:
        assert not rows
    else:
        assert rows and rows[-1]["end"] >= args.last_after * 1000
        assert set(args.lang or []) <= languages.keys()
        if args.speakers:
            assert len(voices.keys() - {0}) == args.speakers
    if args.edit:
        time.sleep(3)
        ui.click("editLine:1")
        ui.fill("#lineVoice", "0")
        ui.fill("#transcript", "我们决定下周三发布新版本。")
        ui.click("revise:1")
        time.sleep(1)
        data = ui.evaluate(
            "request('sessions'," + json.dumps({"session": s["id"]}) + ")"
        )
        row = data["rows"][0]
        assert row["voice"] == 0 and row["kind"] == "知识" and "下周三" in row["text"]
    reference = getattr(args, "reference", None)
    if reference:
        from meeting_score import load, score

        print(score(load(reference), rows))
    if args.output:
        with open(args.output, "x", encoding="utf8") as f:
            json.dump({"rows": rows}, f, ensure_ascii=False)
    print("PASS meeting", sum(bool(r.get("gpu")) for r in rows), "GPU responses")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("file", help="basename in emulator Downloads")
    parser.add_argument("--min-seconds", type=float, default=0)
    parser.add_argument("--last-after", type=float, default=0)
    parser.add_argument(
        "--reference", help="local JSON reference, never sent to emulator"
    )
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument("--speakers", type=int)
    parser.add_argument("--lang", nargs="+")
    parser.add_argument(
        "--conference", action="store_true", help="test the optional English model"
    )
    parser.add_argument("--silence", action="store_true")
    parser.add_argument("--dialogue", action="store_true")
    parser.add_argument(
        "--output", help="write sensitive transcript to a new local file"
    )
    parser.add_argument(
        "--operator-gpu",
        action="store_true",
        help="allow benchmark audio and terms to server and operator PC",
    )
    parser.add_argument(
        "--deepseek",
        action="store_true",
        help="allow paid text proofing of the public benchmark",
    )
    parser.add_argument(
        "--edit", action="store_true", help="modify first line of a synthetic fixture"
    )
    args = parser.parse_args()
    if args.deepseek and not args.operator_gpu:
        parser.error("--deepseek requires --operator-gpu")
    if args.dialogue and not args.conference:
        parser.error("--dialogue requires --conference")
    ui.run(lambda: run(args))
