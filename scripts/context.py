"""Preview one HKB handoff, section, source range or piped search result."""

import argparse
import re
import sys
from itertools import islice
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "docs/workstreams.md"
ROUTE = re.compile(r"^\| \[(\d+[A-Z]?)\]\((tasks/[\w-]+\.md)\)", re.M)
HEADING = re.compile(r"^## (.+)$", re.M)
MAX_LINES, MAX_WIDTH, MAX_CHARS = 40, 200, 4000
MAX_SECTION = 2000


def routes():
    return [
        (key, INDEX.parent / path)
        for key, path in ROUTE.findall(INDEX.read_text("utf-8"))
    ]


def sections(path):
    parts = HEADING.split(path.read_text("utf-8"))
    return parts[0].strip(), dict(zip(parts[1::2], parts[2::2]))


def summary(path):
    intro, body = sections(path)
    return f"{path.relative_to(ROOT).as_posix()}\n{intro}\n\n章节　{' · '.join(body)}"


def check():
    """Keep one route per card and catch growth before it becomes routine input."""
    pairs = routes()
    cards = dict(pairs)
    errors = []
    files = set((INDEX.parent / "tasks").glob("*.md"))
    if not cards or len(pairs) != len(cards) or len(set(cards.values())) != len(cards):
        errors.append("索引为空或有重复卡号、路径")
    for path in files.symmetric_difference(cards.values()):
        errors.append(f"索引与任务卡不一致 {path.name}")
    budgets = {ROOT / "AGENTS.md": 400, INDEX: 1800}
    budgets.update(dict.fromkeys(files, 4800))
    for path, limit in budgets.items():
        size = len(path.read_text("utf-8"))
        if size > limit:
            errors.append(f"{path.name} {size} > {limit} 字符")
    for key, path in cards.items():
        if path not in files:
            continue
        intro, body = sections(path)
        if not re.match(rf"^# {key}\s", intro) or not body or "下一步" not in intro:
            errors.append(f"{key} 检查卡号、卡首下一步与二级标题")
        if len(body) != len(HEADING.findall(path.read_text("utf-8"))):
            errors.append(f"{key} 二级标题重复")
        for title, text in body.items():
            if len(text.strip()) > MAX_SECTION:
                errors.append(f"{key} {title} 超过 {MAX_SECTION} 字符")
        if len(summary(path)) > 500:
            errors.append(f"{key} 摘要超过 500 字符")
    if errors:
        raise SystemExit("\n".join(errors))
    largest = max(len(summary(p)) for p in files)
    print(f"通过 {len(cards)} 张卡，最大摘要 {largest} 字符")


def preview(stream, start):
    used = 0
    for n, line in enumerate(islice(stream, start - 1, None), start):
        text = line.rstrip("\r\n")
        if len(text) > MAX_WIDTH:
            text = text[:MAX_WIDTH] + "…"
        row = f"{n}  {text}"
        if n - start >= MAX_LINES or used + len(row) + 1 > MAX_CHARS:
            print(f"… 续看用 --start {n}")
            break
        print(row)
        used += len(row) + 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", nargs="?", help="card ID, UTF-8 file or - for stdin")
    parser.add_argument("--section", help="unique substring of a card heading")
    parser.add_argument(
        "--start", type=int, default=1, help="first line, counted from 1"
    )
    parser.add_argument(
        "--check", action="store_true", help="validate routes and size budgets"
    )
    args = parser.parse_args()
    if args.check:
        return check()
    if not args.source or args.start < 1:
        parser.error("需要卡号、文件名或 -，起始行至少为 1")
    if re.fullmatch(r"\d+[A-Za-z]?", args.source):
        path = dict(routes()).get(args.source.upper())
        if not path:
            parser.error("未知卡号，见 docs/workstreams.md")
        if not args.section:
            print(summary(path))
            return
        _, body = sections(path)
        hits = [name for name in body if args.section in name]
        if len(hits) != 1:
            parser.error("请指定唯一章节，可选 " + " / ".join(body))
        print("## " + hits[0])
        text = body[hits[0]].strip()
        if len(text) <= MAX_SECTION and args.start == 1:
            print(text)
            return
        return preview(text.splitlines(), args.start)
    if args.section:
        parser.error("--section 仅用于任务卡")
    if args.source == "-":
        return preview(sys.stdin, args.start)
    with Path(args.source).open(encoding="utf-8-sig") as stream:
        preview(stream, args.start)


if __name__ == "__main__":
    # Windows Python can default to GBK even when the shell pipes UTF-8.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    try:
        main()
    except (OSError, UnicodeError) as exc:
        raise SystemExit(str(exc)) from exc
