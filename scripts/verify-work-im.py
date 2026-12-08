"""Exercise room-scoped IM, revision replay, source policy and graph provenance.
All input mutations are confined to synthetic exports in a new temp directory.
"""
import argparse
from contextlib import closing, contextmanager
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT/"fixtures/work-im"


def run(exe, *args, fail=None):
    p = subprocess.run([str(exe), *map(str,args)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)
    if fail is not None:
        assert p.returncode and fail in p.stderr.decode("utf-8", "replace"), (p.returncode,p.stderr)
        return
    if p.returncode:
        raise ValueError(p.stderr.decode("utf-8","replace"))
    return json.loads(p.stdout)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def verify_connectors(exe, temp):
    root = temp / "exports"
    root.mkdir()
    qq = root / "qq.json"
    wechat = root / "wechat.jsonl"
    welink = root / "welink.json"
    qq.write_text(json.dumps({
        "chatInfo": {"name": "发布群", "type": "group", "selfUin": "1901", "peerUin": "2901"},
        "messages": [{
            "id": key, "sender": {"uin": "3901", "name": "阿华"}, "timestamp": 1795900000123,
            "content": {"text": content, "html": "must-not-index-qq-html"}, **flags,
        } for key, content, flags in [
            ("101", "QQ 合成证据，发布前检查蓝色回执。", {}),
            ("102", "must-not-index-qq-recalled", {"recalled": True}),
            ("103", "must-not-index-qq-system", {"system": True}),
        ]],
    }), encoding="utf-8")
    header = {
        "_type": "header", "chatlab": {"version": "0.0.2"},
        "meta": {"name": "试验私聊", "platform": "wechat", "type": "private", "ownerId": "wx-self"},
    }
    parent = {
        "_type": "message", "platformMessageId": "201", "sender": "wx-friend", "type": 0,
        "accountName": "小程", "content": "微信合成证据，演练代号是银鸥。", "timestamp": 1795900001,
    }
    reply = dict(parent, platformMessageId="202", replyToMessageId="201", type=25,
                 content="回复确认，演练通过。", timestamp=1795900002)
    media = dict(parent, platformMessageId="203", type=1, content="must-not-index-wx-media")
    def store_wechat(*messages):
        wechat.write_text("\n".join(json.dumps(row, ensure_ascii=False)
                                    for row in [header, {"_type": "member", "platformId": "wx-friend"}, *messages]),
                          encoding="utf-8")
    store_wechat(parent, reply, media)
    welink.write_text(json.dumps({
        "chatlab": {"version": "0.0.1"},
        "meta": {"name": "联调群", "platform": "welink", "type": "group", "groupId": "lab"},
        "messages": [dict(parent, content="WeLink 合成证据，联调窗口在周四。")],
    }), encoding="utf-8")
    previews = [run(exe, "im-preview", "--file", file)["conversations"][0] for file in (qq, wechat, welink)]
    assert [(p["provider"], p["kind"], p["base_messages"]) for p in previews] == [
        ("qq", "group", 1), ("wechat", "direct", 2), ("welink", "group", 1)]
    assert all("content" not in p for p in previews)
    workspace = temp / "exports-workspace"
    def cli(*args, fail=None):
        return run(exe, *args, "--data-dir", workspace, fail=fail)
    def ingest(*scopes, fail=None):
        options = ["--im-conversations", ",".join(scopes)] if scopes else []
        return cli("ingest", "--root", root, "--embedding", "test", *options, fail=fail)
    def messages():
        return cli("sql", "--query", "SELECT * FROM knowledge.messages ORDER BY provider, message_id")["rows"]
    scope_ids = [p["selection_id"] for p in previews]
    ingest(scope_ids[0])
    assert [(r["provider"], r["message_id"]) for r in messages()] == [("qq", "101")]
    ingest(*scope_ids)
    by_key = {(r["provider"], r["message_id"]): r for r in messages()}
    assert len(by_key) == 4
    assert by_key["qq", "101"]["author_id"] == "3901" and ".123" in by_key["qq", "101"]["created_at_utc"]
    assert by_key["wechat", "202"]["reply_to_id"] == "201"
    quote = cli("evidence", "--object-id", by_key["wechat", "201"]["object_id"], "--file-version", "1")
    assert quote["status"] == "current" and quote["text"] == parent["content"]
    assert Path(quote["source"]["path"]).name == wechat.name
    hits = cli("search", "must-not-index", "--retrieval-mode", "lexical", "--top-k", "20", "--baseline")
    assert not hits["evidence"]
    third = dict(parent, platformMessageId="204", content="补充证据，演练需要记录验收时间。")
    store_wechat(parent, reply, media, third)
    ingest()
    updated = {(r["provider"], r["message_id"]): r for r in messages()}
    old_id = by_key["wechat", "201"]["object_id"]
    assert updated["wechat", "201"]["object_id"] == old_id and ("wechat", "204") in updated
    assert cli("evidence", "--object-id", old_id, "--file-version", "1")["status"] == "version_mismatch"
    valid = wechat.read_text(encoding="utf-8")
    wechat.write_text(valid + "\n{\"_type\":", encoding="utf-8")
    ingest(fail="invalid JSONL record")
    wechat.write_text("{}", encoding="utf-8")
    ingest(fail="lost its ChatLab header")
    wechat.write_text(valid, encoding="utf-8")
    ingest()
    assert [(r["provider"], r["message_id"], r["object_id"]) for r in messages()] == [
        (r["provider"], r["message_id"], r["object_id"]) for r in updated.values()
    ]
    assert ingest()["reused_generation"]
    print("PASS QQ and ChatLab preview, scope filtering, UTC, reply, evidence, and update recovery")


def verify_im_inbox(exe, temp):
    root = temp / "im-inbox"
    workspace = temp / "im-inbox-workspace"
    integration = ROOT / "integrations/im"
    examples = integration / "examples"
    qq_token, wx_token = (os.urandom(24).hex() for _ in range(2))
    cmd = [sys.executable, "-B", str(integration / "inbox.py"), "--directory", str(root),
           "--config", str(examples / "senders.json"), "--port", "0"]
    env = dict(os.environ, HETEROKB_IM_QQ_TOKEN=qq_token, HETEROKB_IM_WECHAT_TOKEN=wx_token)

    @contextmanager
    def server():
        with subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, text=True) as proc:
            try:
                url = proc.stdout.readline().strip()
                assert url.startswith("http://127.0.0.1:") and url.endswith("/v1/im/events")
                yield url
            finally:
                proc.terminate()
                proc.wait(timeout=10)

    def send(url, event, result, status=200, token=qq_token):
        req = Request(url, data=json.dumps(event).encode(),
                      headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
        try:
            with urlopen(req, timeout=10) as response:
                assert (response.status, json.load(response)) == (status, {"status": result})
        except HTTPError as error:
            with error:
                assert (error.code, json.load(error)) == (status, {"error": result})

    def cli(*args):
        return run(exe, *args, "--data-dir", workspace)
    def ingest(*options):
        return cli("ingest", "--root", root, "--embedding", "test", *options)
    def messages():
        return cli("sql", "--query", "SELECT * FROM knowledge.messages ORDER BY provider")["rows"]

    qq = read(examples / "qq-message.json")
    wx = read(examples / "wechat-message.json")
    withdrawal = read(examples / "qq-withdrawal.json")
    edit = dict(qq, event=dict(qq["event"], revision=2, occurred_at="2026-12-09T02:05:00.123456789Z",
                              message=dict(qq["event"]["message"], text="发布演练改到周四上午。")))
    withdrawal["event"]["revision"] = 3
    with server() as url:
        send(url, qq, "unauthorized", 401, token="wrong")
        send(url, wx, "conversation_not_allowed", 403)
        send(url, dict(qq, conversation={"kind": "direct", "id": "release-room"}),
             "conversation_not_allowed", 403)
        send(url, dict(qq, version=2), "unsupported_version", 400)
        malformed_time = dict(qq, event=dict(qq["event"], occurred_at="2026-12-09T10:00:00+08:70"))
        send(url, malformed_time, "invalid_event", 400)
        send(url.removesuffix("/v1/im/events") + "/onebot", qq, "unknown_endpoint", 404)
        assert not list(root.glob("*.json"))
        send(url, qq, "stored")
        send(url, qq, "duplicate")
        qq_file, = root.glob("*.json")
        preview, = run(exe, "im-preview", "--file", qq_file)["conversations"]
        assert preview["provider"] == "qq" and preview["base_messages"] == 0 and preview["event_count"] == 1
        sender_result = subprocess.check_output(
            ["node", str(integration / "send-event.mjs"), str(examples / "wechat-message.json")],
            env=dict(os.environ, HETEROKB_IM_TOKEN=wx_token, HETEROKB_IM_ENDPOINT=url), timeout=15)
        assert json.loads(sender_result) == {"status": "stored"}
        wx_file, = set(root.glob("*.json")) - {qq_file}
        wx_preview, = run(exe, "im-preview", "--file", wx_file)["conversations"]
        ingest("--im-conversations", preview["selection_id"])
        original, = messages()
        assert original["message_id"] == "msg-101" and original["display_name"] == "小林"
        assert original["created_at_utc"].startswith("2026-12-09T02:00:00")
        quote = cli("evidence", "--object-id", original["object_id"])
        assert quote["status"] == "current" and quote["text"] == qq["event"]["message"]["text"]
        ingest("--im-conversations", f"{preview['selection_id']},{wx_preview['selection_id']}")
        assert [row["provider"] for row in messages()] == ["qq", "wechat"]
        send(url, edit, "stored")
        send(url, qq, "stale")
        conflict = dict(edit, event=dict(edit["event"], occurred_at="2026-12-09T02:07:00Z"))
        send(url, conflict, "revision_conflict", 409)
        ingest()
        updated, direct = messages()
        assert updated["object_id"] == original["object_id"] and updated["revision"] == 2
        assert updated["edited_at_utc"].startswith("2026-12-09T02:05:00.123456789")
        assert direct["reply_to_id"] == "wx-203" and direct["conversation_kind"] == "direct"
        assert cli("evidence", "--object-id", original["object_id"],
                   "--file-version", str(quote["source"]["version"]))["status"] == "version_mismatch"
        assert edit["event"]["message"]["text"] in qq_file.read_text(encoding="utf-8")
        send(url, withdrawal, "stored")

    # The revision head is the published file itself and survives a receiver restart.
    with server() as url:
        send(url, withdrawal, "duplicate")
        send(url, edit, "stale")
        send(url, dict(edit, event=dict(edit["event"], revision=4)), "message_withdrawn", 409)
        send(url, dict(withdrawal, event=dict(withdrawal["event"], message_id="early")), "stored")
        send(url, dict(qq, event=dict(qq["event"], message_id="early")), "stale")
        ingest()
        direct, = messages()
        assert direct["message_id"] == "wx-204"
        assert cli("evidence", "--object-id", original["object_id"])["status"] == "missing"
        assert edit["event"]["message"]["text"] not in qq_file.read_text(encoding="utf-8")
        assert ingest()["reused_generation"]
    print("PASS unified QQ/WeChat HTTP, sender boundaries, edit, citation invalidation and restart replay")


def verify(exe, legacy, temp):
    root = temp/"mixed"
    root.mkdir()
    team = read(FIX/"sources/team/room.json")
    dm = read(FIX/"sources/direct/room.json")
    team["conversations"].extend(dm["conversations"])
    export = root/"room.json"
    def save():
        export.write_text(json.dumps(team,ensure_ascii=False),encoding="utf-8")
    save()
    shutil.copy(FIX/"sources/team/decision.md",root/"decision.md")
    shutil.copy(FIX/"sources/team/test_retry_policy.py",root/"test_retry_policy.py")
    scopes = run(exe,"im-preview","--file",export)["conversations"]
    group, direct = [s["selection_id"] for s in scopes]
    assert [(s["kind"],s["base_messages"]) for s in scopes]==[("group",6),("direct",2)]
    workspace=temp/"work"
    def cli(*args,fail=None):
        return run(exe,*args,"--data-dir",workspace,fail=fail)
    def ingest(*args):
        return cli("ingest","--root",root,"--embedding","test",*args)
    def sql(q):
        return cli("sql","--query",q)["rows"]
    def messages():
        return sql("SELECT * FROM knowledge.messages ORDER BY message_id")
    def edges(obj, reverse=False):
        pattern = "(a:Object)<-[e:Link]-(b:Object)" if reverse else "(a:Object)-[e:Link]->(b:Object)"
        return sql(f"SELECT * FROM GRAPH_TABLE (knowledge.graph MATCH {pattern} WHERE a.id='{obj}' COLUMNS (b.id AS target,e.relation AS rel,e.evidence AS proof,e.method AS method)) AS g")
    def search(q,mode,scope=None):
        return cli("search",q,"--baseline","--retrieval-mode",mode,"--top-k","20",*(["--source-id",scope] if scope else []))
    src = ingest("--im-conversations",group)["source_id"]
    first = messages()
    by_key = {m["message_id"]:m for m in first}
    assert len(first)==6 and all(m["raw_conversation_id"]=="group-17" for m in first)
    assert not sql("SELECT path FROM knowledge.objects WHERE path LIKE '%test_retry_policy.py'")
    assert ingest()["reused_generation"]
    duplicate = root/"copy-room.json"
    shutil.copyfile(export,duplicate)
    assert ingest()["reused_generation"] and len(messages())==6
    duplicate.unlink()
    for mode in ["vector","lexical","hybrid"]:
        bundle=search("离线演练的代号是青麦",mode,src)
        assert all("青麦" not in e["excerpt"] and e["source"]["source_id"]==src for e in bundle["evidence"])
    group101 = by_key["101"]
    assert group101["author_id"]=="u-yan" and group101["created_at_utc"].startswith("2026-09-01T00:05:00.")
    assert by_key["102"]["reply_to_id"]=="101" and json.loads(by_key["102"]["attachments_json"])[0]["attachment_id"]=="att-8"
    four=sql("SELECT message_id FROM knowledge.messages WHERE CAST(created_at_utc AS TIMESTAMP) >= TIMESTAMP '2026-09-01 00:00:00' AND CAST(created_at_utc AS TIMESTAMP) < TIMESTAMP '2026-12-01 00:00:00' ORDER BY message_id")
    assert [m["message_id"] for m in four]==["100","101","102","103"]
    links = edges(by_key["102"]["object_id"])
    im_edges={e["rel"]:e for e in links if e["method"]=="im-export-reference-v1"}
    assert set(im_edges)=={"REPLIES_TO","IN_THREAD","HAS_ATTACHMENT"}
    assert im_edges["REPLIES_TO"]["target"]==group101["object_id"] and im_edges["IN_THREAD"]["target"]==by_key["100"]["object_id"]
    assert all(e["proof"]==by_key["102"]["object_id"] for e in im_edges.values())
    chain=cli("sql","--file",FIX/"decision-evidence.sql")["rows"]
    assert {e["relation"] for e in chain}==set(im_edges) and all(e["author_id"]=="u-shen" for e in chain)
    attachment = cli("evidence","--object-id",im_edges["HAS_ATTACHMENT"]["target"],"--file-version","1")
    assert Path(attachment["source"]["path"]).name=="decision.md"
    # Widen explicitly for this source, then narrow it. Omitted flags preserve selection.
    ingest("--im-conversations",group+","+direct)
    both=messages()
    twin=[m for m in both if m["message_id"]=="101"]
    assert len(both)==8 and len({m["logical_message_id"] for m in twin})==2 and len({m["author_id"] for m in twin})==2
    private=next(m for m in twin if m["conversation_kind"]=="direct")
    ingest("--im-conversations",group)
    assert cli("evidence","--object-id",private["object_id"])["status"]=="missing"
    assert not edges(private["object_id"]) and ingest()["reused_generation"]
    # Supplied export is the base plus its complete event list. No original is changed.
    events=read(FIX/"cases/events.json")["events"]
    team["conversations"][0]["events"]=events
    save()
    assert not messages() # stale container before ingest
    ingest()
    updated={m["message_id"]:m for m in messages()}
    assert len(updated)==5 and "103" not in updated
    assert updated["101"]["object_id"]==group101["object_id"] and updated["101"]["revision"]==2 and "立即停止" in updated["101"]["content"]
    assert cli("evidence","--object-id",group101["object_id"],"--file-version","1")["status"]=="version_mismatch"
    assert cli("evidence","--object-id",by_key["103"]["object_id"])["status"]=="missing"
    assert not edges(by_key["103"]["object_id"]) and ingest()["reused_generation"]
    # An interrupted publisher can replay the feed. A truncated history cannot roll back a tombstone.
    team["conversations"][0]["events"]=events[:1]
    save()
    cli("ingest","--root",root,"--embedding","test",fail="history regressed")
    team["conversations"][0]["events"]=list(reversed(events))
    save()
    ingest()
    assert {m["message_id"] for m in messages()}==set(updated)

    code=temp/"code"
    code.mkdir()
    for filename in ["retry_policy.py","test_retry_policy.py"]:
        shutil.copy(FIX/"sources/team"/filename, code/filename)
    # A different source contains a symbol with the same name. Static imports must resolve in source.
    decoy=temp/"private"
    decoy.mkdir()
    (decoy/"retry_policy.py").write_text("def should_retry(x):\n    return 'secretmustnotleak'  # 索引连接\n",encoding="utf-8")
    code_src=cli("ingest","--root",code,"--embedding","test")["source_id"]
    other=cli("ingest","--root",decoy,"--embedding","test")["source_id"]
    ids=sql(f"SELECT object_id,kind,path FROM knowledge.current_objects WHERE source_id='{code_src}'")
    test_file=next(o["object_id"] for o in ids if o["kind"]=="file" and Path(o["path"]).name=="test_retry_policy.py")
    deps=[e for e in edges(test_file) if e["rel"].startswith("IMPORTS")]
    assert {e["rel"] for e in deps}=={"IMPORTS","IMPORTS_SYMBOL"}
    for e in deps:
        proof=cli("evidence","--object-id",e["proof"])
        assert proof["text"]=="from retry_policy import should_retry" and proof["source"]["start_line"]==1
        target=cli("evidence","--object-id",e["target"])
        assert target["source"]["source_id"]==code_src
        assert any(edge["target"]==test_file and edge["proof"]==e["proof"] for edge in edges(e["target"],True))
    assert len(search("secretmustnotleak","lexical",other)["evidence"])>0
    assert all(search(term,"lexical",other)["evidence"] for term in ["索","索引","连接","should_retry"])
    for mode in ["vector","lexical","hybrid"]:
        scoped=search("secretmustnotleak",mode,code_src)
        assert all(x["source"]["source_id"]==code_src for x in scoped["evidence"])
    cli("source-set","--source-id",other,"--enabled","no")
    assert not search("secretmustnotleak","lexical")["evidence"]
    generation=cli("status")["active_generation"]
    with closing(sqlite3.connect(f"file:{(workspace/'generations'/f'g{generation}'/'lexical.sqlite').as_posix()}?mode=ro",uri=True)) as db:
        assert db.execute("SELECT count(*) FROM chunks WHERE source=?",(other,)).fetchone()[0]==0
    cli("search","secret","--source-id",other,fail="disabled")
    cli("search","secret","--source-id",code_src,"--hops","1",fail="requires --hops 0")

    backup=temp/"archive"
    cli("backup","--backup-dir",backup)
    workspace=temp/"restored"
    cli("restore","--backup-dir",backup)
    assert len(messages())==5 and not search("secretmustnotleak","lexical")["evidence"]
    assert [x["rel"] for x in edges(test_file) if x["rel"].startswith("IMPORTS")]
    assert ingest()["reused_generation"]
    # Removal of an export clears live messages but retains revision heads for
    # this registered account/room. A later stale copy may have a new file ID.
    export.unlink()
    ingest()
    assert not messages()
    export=root/"restored-room.json"
    team["conversations"][0].pop("events")
    save()
    cli("ingest","--root",root,"--embedding","test",fail="history regressed")
    team["conversations"][0]["events"]=[events[0],{**events[2],"event_id":"forged-newer","revision":3}]
    save()
    cli("ingest","--root",root,"--embedding","test",fail="withdrawn")
    team["conversations"][0]["events"]=events
    save()
    ingest()
    fresh={m["message_id"]:m for m in messages()}
    assert len(fresh)==5 and "103" not in fresh and fresh["101"]["logical_message_id"]==group101["logical_message_id"]
    print("PASS mixed-room selection, UTC range, citation graph, idempotent event replay, scoped Top-K, verified backup")
    if legacy:
        old=temp/"legacy"
        legacy_source=temp/"legacy-source"
        legacy_source.mkdir()
        (legacy_source/"a.txt").write_text("Legacy index evidence",encoding="utf-8")
        old_id=run(legacy,"ingest","--root",legacy_source,"--embedding","test","--data-dir",old)["source_id"]
        assert run(exe,"search","legacy","--baseline","--data-dir",old)["evidence"]
        run(exe,"search","legacy","--retrieval-mode","lexical","--data-dir",old,fail="lexical index unavailable")
        run(exe,"search","legacy","--source-id",old_id,"--data-dir",old,fail="predates source filtering")
        run(exe,"repair","--data-dir",old)
        assert run(exe,"search","legacy","--retrieval-mode","hybrid","--source-id",old_id,"--data-dir",old)["evidence"]
        print("PASS genuine older package index, unscoped read, scoped/FTS upgrade by repair")

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--exe",type=Path,default=ROOT/"target/debug/kb.exe")
    parser.add_argument("--legacy-exe",type=Path)
    parser.add_argument("--connectors-only", action="store_true")
    opts=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="kb-verify-im-") as temp:
        exe, path = opts.exe.resolve(), Path(temp).resolve()
        verify_connectors(exe, path)
        verify_im_inbox(exe, path)
        if not opts.connectors_only:
            verify(exe, opts.legacy_exe.resolve() if opts.legacy_exe else None, path)
