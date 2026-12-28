"""CAC hook receipts. Never persist raw events or accept a destination from a hook."""
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time

from hub import Hub, encode, invoke, protect

MAX_INPUT = 512 * 1024
MAX_FILES = 8
SCHEMA = """
CREATE TABLE IF NOT EXISTS turns(session TEXT PRIMARY KEY, touched INTEGER, state BLOB);
CREATE TABLE IF NOT EXISTS pending(id TEXT PRIMARY KEY, created INTEGER, body BLOB);
CREATE TABLE IF NOT EXISTS saved(id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS status(key TEXT PRIMARY KEY, value INTEGER);
"""
OPT_OUT = re.compile(r"不要(?:保存|记录|记住|入库|沉淀)|不入库|别(?:记|存|保存)|不(?:要)?留痕|"
                     r"(?:do not|don't|never) (?:save|store|remember|record|log)", re.I)
SENSITIVE = re.compile(r"[\x00-\x1f\x60<>]|(?:api|access|private)[ _-]?key|password|secret|token|"
                       r"bearer |sk-|ghp_|github_pat_|密码|密钥|令牌|口令|加入码|验证码|"
                       r"https?://|[a-z0-9._%+-]+@|[a-z0-9]{24,}|\d{10,}", re.I)
PREFERENCE = re.compile(r"^(我(?:(?:更|平时|一直)?喜欢|偏好|习惯|通常|希望以后|更?倾向于|更愿意)|"
                        r"我的偏好是|i (?:generally prefer|prefer|usually|like) |my preference is )", re.I)
TRANSIENT = re.compile(r"这一次|这次|仅本次|暂时|临时|假装|例如|举例|just this time|for this task|"
                       r"only this time|for now|pretend|for example", re.I)
RUNNER = re.compile(r"^(cargo test|(?:python3? -m )?pytest|go test|npm test|node --test|dotnet test)(?: |$)")
FAILED = re.compile(r"\b(?:failed|fail|errors?|panic)\b|timed out|cancelled|interrupted", re.I)


def digest(*parts):
    return hashlib.sha256(encode(parts)).hexdigest()


def authorized(hub):
    grant = hub.grants.get("capture")
    if (hub.agent != "codeagent" or not grant or not hub.allow_notes
            or not hub.filters.get("capture_enabled", True)):
        return None
    key = grant["target"]
    if key == "local":
        source = hub.local_list().get(key)
        if not source or hub.scope_key(source) != grant["scope"]:
            return None
        profile = json.loads(hub.local.read_bytes())
        if not (profile.get("allow_write") is True and profile.get("allow_memory") is True):
            return None
        binary = "kb-agent-bridge.exe" if os.name == "nt" else "kb-agent-bridge"
        engine = Path(profile["kb_path"]).with_name(binary)
        if not engine.is_absolute() or not engine.is_file():
            return None
        source = dict(source, bridge=str(engine))
    else:
        source = hub.sources.get(key)
        if not source or source.get("personal") is not True or source.get("write") is not True:
            return None
    if hub.selected(source) and hub.scope_key(source) == grant["scope"]:
        return source


def project_file(root, cwd, name):
    if not isinstance(name, str) or not name:
        return None
    try:
        path = (cwd / name).resolve(strict=True)
        rel = path.relative_to(root)
        if (not path.is_file() or path.stat().st_size > 2**21 or len(str(rel).encode()) > 180
                or any(x.startswith(".") for x in rel.parts) or SENSITIVE.search(str(rel))
                or path.suffix.lower() in (".pem", ".key", ".p12", ".env", ".pfx")):
            return None
        with path.open("rb") as stream:
            raw = stream.read(2**21 + 1)
        if len(raw) <= 2**21 and b"\0" not in raw:
            return rel.as_posix(), hashlib.sha256(raw).hexdigest()
    except (ValueError, OSError, RuntimeError):
        pass
    return None


def unchanged(root, files):
    return bool(files) and all(project_file(root, root, name) == (name, sha) for name, sha in files.items())


def runner(command):
    if not isinstance(command, str) or re.search(r"[|&;\n\r\x60$><]", command):
        return None
    match = RUNNER.match(command.strip())
    return match[1] if match else None


def failed(response):
    return (any(response.get(k) for k in ("isError", "is_error", "error", "interrupted",
                                          "timed_out", "timedOut", "backgroundTaskId", "signal"))
            or any(response.get(k) not in (None, 0, "0") for k in ("exit_code", "exitCode", "returncode")))


def summary(response):
    if not isinstance(response, dict) or failed(response):
        return None
    if not (any(response.get(k) in (0, "0") for k in ("exit_code", "exitCode", "returncode"))
            or response.get("interrupted") is False or response.get("isError") is False):
        return None
    output = "\n".join(s for k in ("stdout", "output", "stderr")
                       if isinstance((s := response.get(k)), str))
    if FAILED.search(re.sub(r"\b0 (?:failed|errors?)\b", "", output, flags=re.I)):
        return None
    for line in reversed(output.splitlines()):
        line = line.strip("= \t")
        # Reconstruct a count, never copy the tool's arbitrary output.
        match = re.fullmatch(r"(?:test result: ok\. |Tests:\s*)?([1-9]\d{0,8}) passed"
                             r"(?:[;,] \d+ (?:failed|ignored|skipped|filtered out|measured|deselected|warnings?|total))*"
                             r"(?:; finished)?(?: in [\d.:]+s?)?\.?", line)
        if match:
            return match[1] + " passed"
    return None


def preference(prompt):
    text = prompt.strip()
    if (not 4 <= len(text) <= 220 or SENSITIVE.search(text) or TRANSIENT.search(text)
            or re.search(r'["“”‘’？?]|[。！!;；].+|\.\s+\S|[，,]\s*(?:请|帮|执行|然后)', text)):
        return None
    if PREFERENCE.match(text):
        return text
    return None


def observe(db, grant, event):
    root = Path(grant["root"])
    cwd = Path(event.get("cwd", ""))
    session = event.get("session_id")
    if (not isinstance(session, str) or not session or event.get("agent_id") or event.get("subagent_id")
            or not cwd.is_absolute() or not cwd.is_dir() or root.resolve() != root):
        return
    cwd = cwd.resolve()
    if cwd != root and root not in cwd.parents:
        return
    sid = digest(session)
    kind = event.get("hook_event_name")
    now = int(time.time())
    db.execute("DELETE FROM turns WHERE touched < ?", (now - 86400,))
    db.execute("INSERT OR REPLACE INTO status VALUES('seen',?)", (now,))
    row = db.execute("SELECT state FROM turns WHERE session=?", (sid,)).fetchone()
    state = json.loads(protect(row[0], True)) if row else {}
    turn = event.get("turn_id")

    def queue(category, title, text, identity):
        key = digest(grant["scope"], grant["root"], category, identity)
        if db.execute("SELECT 1 FROM saved WHERE id=?", (key,)).fetchone():
            return
        origin = f"CodeAgent · 项目 {digest(grant['root'])[:12]}"
        if category != "preference":
            origin += f" · 会话 {sid[:12]}"
        record = dict(kind="memory.put", memory_kind=category, visibility="private",
                      title=title, text=f"{text}\n来源：{origin}", expected_revision=0,
                      idempotency_key="cac-" + key, record_id="cac-" + key, evidence=[])
        db.execute("INSERT OR IGNORE INTO pending VALUES(?,?,?)", (key, now, protect(encode(record))))

    if kind == "UserPromptSubmit":
        prompt = event.get("prompt")
        db.execute("DELETE FROM turns WHERE session=?", (sid,))
        if not isinstance(prompt, str) or not prompt.strip() or OPT_OUT.search(prompt):
            return
        state = dict(turn=digest(turn) if turn else None, files={}, starts={})
        quote = preference(prompt)
        if quote:
            queue("preference", "CodeAgent · 用户偏好", quote, quote)
    elif not state or (turn and state["turn"] and digest(turn) != state["turn"]):
        return
    elif kind == "Stop":
        db.execute("DELETE FROM turns WHERE session=?", (sid,))
        if (not state.get("passed") or state.get("invalid") or state["starts"]
                or event.get("stop_hook_active") or event.get("error") or event.get("cancelled")
                or event.get("completed") is False or not unchanged(root, state["files"])):
            return
        files = "\n".join(f"{name} SHA-256 {sha}" for name, sha in sorted(state["files"].items()))
        queue("summary", "CodeAgent · 已验证的文件变更", files + "\n" + state["passed"], [sid, state["call"]])
        return
    elif kind in ("PreToolUse", "PostToolUse", "PostToolUseFailure"):
        name = event.get("tool_name")
        args = event.get("tool_input") or {}
        response = event.get("tool_response")
        if kind == "PostToolUseFailure":
            state["invalid"] = True
        elif name in ("Edit", "Write", "MultiEdit") and kind == "PostToolUse":
            receipt = project_file(root, cwd, args.get("file_path"))
            if (not receipt or not response or not isinstance(response, dict) or failed(response)
                    or len(state["files"]) >= MAX_FILES):
                state["invalid"] = True
            else:
                state["files"][receipt[0]] = receipt[1]
            state["starts"].clear()
            state.pop("passed", None)
        elif name in ("Bash", "PowerShell", "Shell", "exec_command"):
            command = args.get("command")
            label = runner(command)
            use = event.get("tool_use_id")
            if not label or not use:
                return
            work = Path(args.get("cwd") or args.get("workdir") or cwd)
            if not work.is_absolute() or not work.is_dir() or work.resolve() not in (cwd, root):
                return
            call = digest(use)
            stamp = digest(command, str(work.resolve()), state["files"])
            if kind == "PreToolUse":
                if len(state["starts"]) < 16 and unchanged(root, state["files"]):
                    state["starts"][call] = stamp
            else:
                started = state["starts"].pop(call, None)
                result = summary(response)
                if not result:
                    state["invalid"] = True
                else:
                    text = label + " · " + result
                    queue("verification", "CodeAgent · 测试通过", text, [sid, call])
                    if started == stamp and unchanged(root, state["files"]):
                        state.update(passed=text, call=call)
        else:
            return
    else:
        return
    db.execute("INSERT OR REPLACE INTO turns VALUES(?,?,?)", (sid, now, protect(encode(state))))


def store_path(root, grant):
    if not re.fullmatch("[0-9a-f]{32}", grant["id"]):
        raise ValueError("Invalid capture grant")
    return root / "codeagent-capture" / (grant["id"] + ".sqlite3")


def discard(root, grant):
    path = store_path(root, grant)
    if path.is_file():
        db = sqlite3.connect(path, timeout=1)
        try:
            # A retired grant is never selected for a later flush.
            with db:
                db.execute("DELETE FROM pending")
                db.execute("DELETE FROM turns")
        except sqlite3.Error:
            pass
        finally:
            db.close()


def database(hub):
    path = store_path(hub.root, hub.grants["capture"])
    path.parent.mkdir(mode=0o700, exist_ok=True)
    db = sqlite3.connect(path, timeout=1)
    db.executescript(SCHEMA)
    return db


def status(hub):
    if not hub.grants.get("capture"):
        return ""
    if not hub.filters.get("capture_enabled", True):
        return "已在 CodeAgent 对话中暂停自动沉淀。"
    if not authorized(hub):
        return "自动沉淀已暂停，请核对个人库和写入权限。"
    db = database(hub)
    try:
        stats = dict(db.execute("SELECT key,value FROM status"))
        count = db.execute("SELECT count(*) FROM pending").fetchone()[0]
        if "seen" not in stats:
            return "等待项目内的 Hook 事件"
        stamp = time.strftime("%m-%d %H:%M", time.localtime(stats["seen"]))
        return f"最近事件 {stamp} · 已保存 {stats.get('saved',0)} 条 · 待写入 {count} 条"
    finally:
        db.close()


def flush(db, args, grant):
    # Hold no database locks during a remote write. Recheck the grant on every retry.
    for _ in range(32):
        with db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT id,body FROM pending ORDER BY rowid LIMIT 1").fetchone()
            if not row:
                db.execute("DELETE FROM status WHERE key='worker'")
                return
            key, body = row
        hub = Hub(args.home, args.runtime, "codeagent")
        if hub.grants.get("capture") != grant:
            break
        target = authorized(hub)
        if not target:
            break
        try:
            result = invoke(target, "apply_knowledge_change", json.loads(protect(body, True)))
            if not result.get("revision"):
                break
        except Exception:
            break
        with db:
            if db.execute("DELETE FROM pending WHERE id=?", (key,)).rowcount:
                db.execute("INSERT OR IGNORE INTO saved VALUES(?)", (key,))
                db.execute("INSERT INTO status VALUES('saved',1) ON CONFLICT(key) DO UPDATE SET value=value+1")
    with db:
        db.execute("DELETE FROM status WHERE key='worker'")


def run(args):
    # Raw stdin is consumed locally only. No hook response or error is sent to the model.
    event = None
    if args.command == "capture":
        raw = sys.stdin.buffer.read(MAX_INPUT + 1)
        if len(raw) > MAX_INPUT:
            return
        event = json.loads(raw)
        if not isinstance(event, dict):
            return
    hub = Hub(args.home, args.runtime, "codeagent")
    grant = hub.grants.get("capture")
    if not grant or not authorized(hub):
        return
    db = database(hub)
    try:
        if event is None:
            flush(db, args, grant)
            return
        now = int(time.time())
        with db:
            db.execute("BEGIN IMMEDIATE")
            observe(db, grant, event)
            db.execute("DELETE FROM pending WHERE created < ?", (now - 604800,))
            if not db.execute("SELECT 1 FROM pending LIMIT 1").fetchone():
                return
            db.execute("DELETE FROM status WHERE key='worker' AND value < ?", (now-120,))
            if not db.execute("INSERT OR IGNORE INTO status VALUES('worker',?)", (now,)).rowcount:
                return
        cmd = [sys.executable]
        if not getattr(sys, "frozen", False):
            if sys.flags.isolated:
                cmd.append("-I")
            cmd.append(str(Path(sys.argv[0]).resolve()))
        subprocess.Popen([*cmd, "capture-flush", "--agent", "codeagent",
                          "--home", str(hub.root), "--runtime", str(hub.runtime)],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), start_new_session=os.name != "nt")
    finally:
        db.close()
