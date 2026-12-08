"""Verify the Codex and DSH adapters with synthetic inputs and a real local workspace."""
import argparse
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

from memory_scenario import mcp

REPO = Path(__file__).resolve().parents[3]


@contextmanager
def locked(path):
    with path.open("a+b") as file:
        file.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            # Rust uses flock for these workspace locks on Unix.
            import fcntl
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def verify(bridge, root):
    project = root / "synthetic source"
    project.mkdir()
    other = root / "other"
    other.mkdir()
    data = root / "test workspace"
    data.mkdir()
    (data / ".knowledge-workspace").write_bytes(b"hetero-knowledge-base/workspace-v1\n")
    profile = root / "capture profile.json"
    config = dict(version=1, workspace_id="test", scope_id="alpha", principal_id="alice",
                  data_dir=str(data), allow_write=True, allow_excerpts=True, allow_memory=True)

    def set_profile(**changes):
        profile.write_text(json.dumps(config | changes), encoding="utf-8")

    def send(mode, event=None):
        subprocess.run([str(bridge), "--agent-capture", mode, str(profile)], check=True,
                       input=json.dumps(event).encode(), capture_output=True, timeout=20)

    def hook(event, **fields):
        return dict(hook_event_name=event, cwd=str(project), session_id="codex-session",
                    turn_id="the-turn", **fields)

    def rows():
        with closing(sqlite3.connect(data / "agent-records.sqlite3")) as db:
            return db.execute("""SELECT kind,id,body FROM memory_revisions JOIN memory_heads
                USING(workspace,project,id,revision) WHERE state='active' ORDER BY kind,id""").fetchall()

    first = hook("UserPromptSubmit", prompt="今天完成了复盘。\n我更喜欢历史播客。\nI prefer descriptive test names.")
    set_profile()
    send("codex", first)
    assert not (data / "agent-records.sqlite3").exists()
    set_profile(auto_capture_root=str(project), allow_write=False)
    send("codex", first)
    assert not (data / "agent-records.sqlite3").exists()
    set_profile(auto_capture_root=str(project))
    send("codex", first | {"cwd": str(other)})
    assert not (data / "agent-records.sqlite3").exists()

    generator = REPO / "integrations/codex/configure_capture.py"
    hooks = json.loads(subprocess.check_output(
        [sys.executable, "-B", str(generator), "--bridge", str(bridge), "--profile", str(profile)], timeout=10))
    command = hooks["hooks"]["UserPromptSubmit"][0]["hooks"][0]
    if os.name == "nt":
        command = [os.environ["COMSPEC"], "/D", "/S", "/C", '"' + command["commandWindows"] + '"']
        command = " ".join(command[:4]) + " " + command[4]
    else:
        command = ["/bin/sh", "-c", command["command"]]
    subprocess.run(command, input=json.dumps(first).encode(), check=True, cwd=project, timeout=15)
    send("codex", first)
    assert len(rows()) == 2
    assert all("codex 会话 codex-session，事件 the-turn" in row[2] for row in rows())
    for prompt in ("我希望以后记住密码 abc", "我喜欢粉底，但这次先用低亮度",
                   "I prefer light backgrounds. Do not save this.", "有人说：“我喜欢红色。”"):
        send("codex", hook("UserPromptSubmit", prompt=prompt) | {"turn_id": "discard"})
    assert len(rows()) == 2

    evidence = hook("PostToolUse", tool_use_id="verified", tool_name="Bash", tool_input={"command": "cargo test"},
                    tool_response="Process exited with code 0\nOutput:\ntest result: ok. 8 passed; 0 failed")
    send("codex", evidence | {"tool_use_id": "failed", "tool_response": {"exit_code": 1, "output": "8 passed"}})
    with locked(data / "writer.lock"):
        send("codex", evidence)
        assert len(rows()) == 2
        with closing(sqlite3.connect(data / "agent-capture.sqlite3")) as db:
            assert db.execute("SELECT COUNT(*) FROM agent_capture_pending").fetchone() == (1,)
    # A new process drains the queue, without a Stop event or an active model request.
    send("drain")
    assert [row[0] for row in rows()] == ["preference", "preference", "verification"]

    dsh = (REPO / "integrations/dsh/index.js").as_uri()
    driver = """
const { apply } = await import(process.env.HETEROKB_TEST_PLUGIN);
const events = new Map();
apply({on:(name, fn)=>events.set(name,fn), effect:()=>{}});
const feed = events.get("session/event");
const session = {id:"dsh-session", header:{cwd:process.cwd()}};
const prompt = (seq, kind, text) => feed(session, {
  type:"user/message", seq, surfaceOp:"append", data:{source:{kind}, content:[{type:"text",text}]},
});
prompt(1, "injected", "我偏好外部注入内容");
prompt(2, "user", "我倾向于用本地模型做摘要。");
feed(session, {type:"tool/call",seq:3,data:{name:"bash",callId:"bash-run",arguments:JSON.stringify({command:"pytest"})}});
feed(session, {type:"tool/result",seq:4,data:{message:{toolCallId:"bash-run",isError:false,content:[{type:"text",text:"=== 2 passed in 0.4s ==="}]}}});
"""
    subprocess.run(["node", "--input-type=module", "-e", driver], cwd=project,
                   env=dict(os.environ, HETEROKB_BRIDGE=str(bridge), HETEROKB_PROFILE=str(profile),
                            HETEROKB_CREDENTIAL="", HETEROKB_DSH_MEMORY_MAP="", HETEROKB_TEST_PLUGIN=dsh),
                   capture_output=True, check=True, timeout=25)
    send("drain")
    captured = rows()
    assert [kind for kind, _, _ in captured] == ["preference"] * 3 + ["verification"] * 2, captured
    assert not any("外部注入内容" in row[2] for row in captured)
    dsh_note = next(row for row in captured if "本地模型" in row[2])
    hits = mcp(bridge, profile, "recall_memories", {"project_id": "alpha", "query": "本地模型"})
    assert hits["citations"][0]["object_id"] == "memory:" + dsh_note[1]
    quote = mcp(bridge, profile, "get_evidence", {"object_id": "memory:" + dsh_note[1], "file_version": 1})
    assert "用户原话" in quote["text"] and "dsh-session" in quote["text"]
    previous = next(row for row in captured if "历史播客" in row[2])
    correction = hook("UserPromptSubmit", prompt="我以前喜欢历史播客，但现在我更喜欢科技播客。") | {"turn_id": "change"}
    send("dsh", correction)
    replacement = next(row for row in rows() if row[1] == previous[1])
    assert replacement[2].startswith("当前偏好：科技播客\n")
    status = mcp(bridge, profile, "memory_history", {"record_id": previous[1]})
    assert [revision["revision"] for revision in status["revisions"]] == [2, 1]
    assert "我更喜欢历史播客" in status["revisions"][1]["excerpt"]
    mcp(bridge, profile, "get_evidence", {"object_id": "memory:" + previous[1], "file_version": 1}, "stale_evidence")
    send("codex", hook("UserPromptSubmit", prompt="我喜欢历史播客。") | {"turn_id": "old-replay"})
    send("codex", hook("UserPromptSubmit", prompt="我更喜欢科技播客。") | {"turn_id": "new-repeat"})
    send("dsh", correction)
    assert len(rows()) == len(captured)
    # A delayed first observation of a retired preference must not revive it.
    send("codex", hook("UserPromptSubmit", prompt="I used to prefer xml output, but now I prefer json output.") | {"turn_id": "english-change"})
    send("dsh", hook("UserPromptSubmit", prompt="I like xml output.") | {"turn_id": "english-late"})
    assert len(rows()) == len(captured) + 1
    # A previous-version memory has provenance but no alias metadata.
    mcp(bridge, profile, "apply_knowledge_change", {
        "kind": "memory.put", "record_id": "capture-legacy", "idempotency_key": "capture-legacy-key",
        "memory_kind": "preference", "expected_revision": 0, "title": "用户陈述的偏好",
        "text": "用户原话：我偏好蓝色文档主题。\n来源：codex 会话 old，事件 old",
    })
    send("codex", hook("UserPromptSubmit", prompt="我以前喜欢蓝色文档主题，现在更喜欢灰色文档主题。") | {"turn_id": "legacy-update"})
    assert next(row for row in rows() if row[1] == "capture-legacy")[2].startswith("当前偏好：灰色文档主题")
    hit = mcp(bridge, profile, "recall_memories", {"query": "灰色文档主题"})["citations"][0]
    assert hit["object_id"] == "memory:capture-legacy" and hit["file_version"] == 2
    send("codex", hook("UserPromptSubmit", prompt="我喜欢墨绿色的封面。") | {"turn_id": "cover-old"})
    send("dsh", hook("UserPromptSubmit", prompt="我喜欢湖蓝色的封面。") | {"turn_id": "cover-new"})
    old_cover = next(row for row in rows() if "墨绿色的封面" in row[2])
    new_cover = next(row for row in rows() if "湖蓝色的封面" in row[2])
    send("codex", hook("UserPromptSubmit", prompt="我以前喜欢墨绿色的封面，现在更喜欢湖蓝色的封面。")
         | {"turn_id": "cover-update"})
    assert not any(row[1] == old_cover[1] for row in rows())
    assert next(row for row in rows() if row[1] == new_cover[1])[2].startswith("当前偏好：湖蓝色的封面")
    retired = mcp(bridge, profile, "memory_history", {"record_id": old_cover[1]})
    assert retired["revisions"][0]["state"] == "superseded"
    mcp(bridge, profile, "apply_knowledge_change", {"kind": "memory.retract",
        "record_id": new_cover[1], "expected_revision": 2, "idempotency_key": "withdraw-cover"})
    withdrawn = mcp(bridge, profile, "memory_history", {"record_id": new_cover[1]})
    assert withdrawn["revisions"][0]["state"] == "withdrawn"
    assert not any("excerpt" in revision for revision in withdrawn["revisions"])
    send("codex", hook("UserPromptSubmit", prompt="我喜欢湖蓝色的封面。") | {"turn_id": "withdrawn-replay"})
    assert not any(row[1] == new_cover[1] for row in rows())
    set_profile(auto_capture_root=str(project), principal_id="bob")
    send("codex", correction)
    assert not any(row["object_id"] == "memory:" + previous[1]
        for row in mcp(bridge, profile, "recall_memories", {"project_id": "alpha"})["citations"])
    set_profile(auto_capture_root=str(project), principal_id="reader")
    assert not mcp(bridge, profile, "recall_memories", {"project_id": "alpha"})["citations"]
    print("PASS host capture, preference updates, stale replay, original quotes and private visibility")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--bridge", required=True, type=lambda path: Path(path).resolve())
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="heterokb-agent-capture-") as temp:
        verify(args.bridge, Path(temp).resolve())
