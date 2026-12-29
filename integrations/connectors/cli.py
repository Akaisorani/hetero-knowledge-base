"""Local connector service. The private desktop pipe accepts one JSON request per line."""

import argparse
import json
import os
from pathlib import Path
import sys
import threading

from .host import Host, error_message
from .publication import Engine, encode


def cli():
    p = argparse.ArgumentParser(prog="kb-link connector")
    p.add_argument(
        "--home",
        type=Path,
        default=Path(os.getenv("LOCALAPPDATA", str(Path.home() / ".local/share")))
        / "com.heterokb.desktop",
    )
    p.add_argument("--workspace", required=True, type=Path)
    p.add_argument("--kb", required=True, type=Path)
    models = p.add_mutually_exclusive_group()
    models.add_argument("--model-dir")
    models.add_argument("--test-embedding", action="store_true")
    subs = p.add_subparsers(dest="op", required=True)
    for cmd in ("serve", "stdio", "list"):
        subs.add_parser(cmd)
    for cmd in ("add", "pause", "resume", "remove", "run", "rebuild", "preview"):
        sub = subs.add_parser(cmd)
        if cmd != "preview":
            sub.add_argument("name")
        if cmd in ("preview", "add"):
            sub.add_argument("config", type=Path)
    plan = subs.add_parser("plan")
    plan.add_argument("description")
    plan.add_argument("--local", action="store_true")
    export = subs.add_parser("export")
    export.add_argument("description")
    export.add_argument("destination")
    export.add_argument(
        "--capability", choices=["pull", "push", "search"], default="pull"
    )
    develop = subs.add_parser("develop")
    develop.add_argument("destination")
    develop.add_argument("--agent", choices=["codex", "dsh"], required=True)
    install = subs.add_parser("install-im")
    install.add_argument("package",type=Path)
    install.add_argument("--sha256")
    query = subs.add_parser("search")
    query.add_argument("query")
    query.add_argument("--source", dest="sources", action="append", required=True)
    query.add_argument("--limit", type=int, default=10)
    query.add_argument("--online-only", action="store_false", dest="include_local")
    subs.add_parser("read").add_argument("citation", type=json.loads)
    args = p.parse_args()
    host = Host(
        Engine(args.kb, args.workspace, args.home, args.model_dir, args.test_embedding)
    )
    if args.op == "serve":
        host.serve()
    elif args.op == "stdio":
        stdio(host)
    else:
        request = vars(args)
        if "config" in request:
            request["config"] = json.loads(args.config.read_text(encoding="utf-8-sig"))
        result = host.dispatch(request)
        sys.stdout.buffer.write(encode(result) + b"\n")
        if result.get("exit_code"):
            return 1
    return 0


def stdio(host):
    worker = threading.Thread(target=host.serve, daemon=True)
    worker.start()
    try:
        while line := sys.stdin.buffer.readline(1024 * 1024 + 1):
            if not line.endswith(b"\n"):
                break
            try:
                if not worker.is_alive():
                    raise RuntimeError(
                        "connector scheduler stopped; check for an existing service"
                    )
                request = json.loads(line)
                if request["op"] == "export":
                    request.pop("destination", None)
                if request["op"] == "develop":
                    destination = Path(request["destination"]).resolve()
                    if (
                        destination.parent
                        != host.base.parent.parent / "connector-tasks"
                    ):
                        raise ValueError("select a task exported by this workspace")
                reply = {"result": host.dispatch(request)}
            except Exception as exc:
                reply = {"error": error_message(exc)}
            sys.stdout.buffer.write(encode(reply) + b"\n")
            sys.stdout.buffer.flush()
    finally:
        host.stopping = True
        host.wake.set()
        worker.join(5)


def main():
    try:
        return cli()
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(error_message(exc), file=sys.stderr)
        return 1
