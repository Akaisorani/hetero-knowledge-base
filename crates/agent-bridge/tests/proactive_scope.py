"""Check derived-knowledge isolation and citation round trips over a paired loopback host."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


def verify(kb):
    env = {key: val for key, val in os.environ.items()
           if not key.startswith(("KB_LLM_", "DEEPSEEK_")) and key != "KB_ENGINE_MANIFEST"}

    def run(*args, body=None, ok=True):
        result = subprocess.run([kb, *args], input=body, encoding="utf-8",
                                capture_output=True, env=env, timeout=45)
        if not ok:
            assert result.returncode != 0, args[0]
            return None
        if result.returncode:
            raise RuntimeError(result.stderr)
        return json.loads(result.stdout)

    def dump(path, value):
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    public = "2024-01-01 Ada is the sole owner of Apollo at Acme."
    departure = "Ada left Acme on 2024-02-01."
    successor = "2024-02-10 Dan takes over Apollo at Acme. PRIVATE-HANDOFF."
    preference = "我通勤时喜欢听历史播客。"
    secret = "我通勤时喜欢听悬疑播客。PRIVATE-PREFERENCE."
    dated = "我上周四烤了巧克力蛋糕。"
    repeated = "我上周四烤了香草蛋糕。"
    festival = "I attended the Taipei Film Festival."
    future_plan = "I plan to attend the Winter Film Festival."
    dining = "I prefer vegetarian food for breakfast."
    exercise = "I ran the Riverside 5K last Thursday."

    with tempfile.TemporaryDirectory(prefix="heterokb-proactive-scope-") as temp:
        root = Path(temp)
        data, source, state = (root / name for name in ("db", "private-original", "host"))
        source.mkdir()
        path = source / "mixed-projects.json"

        def msg(mid, text):
            return {"message_id": mid, "author_id": "ada", "role": "member",
                    "created_at": "2024-02-19T00:20:00+08:00", "content": text}

        dump(path, {"provider": "fixture", "tenant_id": "test", "account_id": "same-account",
                    "conversations": [
                        {"conv_id": "project", "title": "Project Alpha", "messages": [
                            msg("public-owner", public), msg("public-leave", departure),
                            msg("public-preference", preference), msg("first-cake", dated), msg("second-cake", repeated),
                            msg("festival", festival), msg("planned-festival", future_plan),
                            msg("food-preference", dining), msg("exercise", exercise)]},
                        {"conv_id": "private", "title": "Private HR", "messages": [
                            msg("private-owner", successor), msg("private-preference", secret)]},
                    ]})
        ingested = run("ingest", "--root", source, "--data-dir", data, "--embedding", "test")
        rooms = {room["title"]: room["selection_id"] for room in run("im-preview", "--file", path)["conversations"]}
        rows = run("sql", "--data-dir", data, "--query", "SELECT object_id, message_id, file_version FROM knowledge.messages")["rows"]

        facts = {
            "public-owner": dict(kind="owner", actor="Ada", organization="Acme", topic="Apollo", valid_from="2024-01-01", quote=public),
            "public-leave": dict(kind="departure", actor="Ada", organization="Acme", valid_from="2024-02-01", quote=departure),
            "private-owner": dict(kind="handoff", actor="Dan", organization="Acme", topic="Apollo", valid_from="2024-02-10", quote=successor),
            "public-preference": dict(kind="preference", topic="commute_audio", value="历史播客", quote=preference),
            "private-preference": dict(kind="preference", topic="commute_audio", value="悬疑播客", quote=secret),
            "first-cake": dict(kind="activity", topic="baking", value="巧克力蛋糕", date_phrase="上周四", quote=dated),
            "second-cake": dict(kind="activity", topic="baking", value="香草蛋糕", date_phrase="上周四", quote=repeated),
            "festival": dict(kind="activity", topic="event_attendance", value="Taipei Film Festival", quote=festival),
            "planned-festival": dict(kind="activity", topic="event_attendance", value="Winter Film Festival", quote=future_plan),
            "food-preference": dict(kind="preference", topic="food", value="vegetarian", quote=dining),
            "exercise": dict(kind="activity", topic="exercise", value="Riverside 5K", date_phrase="last Thursday", quote=exercise),
        }
        written = 0
        for start in range(0, len(rows), 8):
            batch = rows[start:start + 8]
            publication = run("__mcp-host-facts", data, body=json.dumps({
                "refs": {r["object_id"]: r["file_version"] for r in batch},
                "drafts": [{"object_id": r["object_id"], "entities": [], "relations": [],
                           "claims": [dict(facts[r["message_id"]], confidence=0.98)]} for r in batch],
            }))
            written += publication["claims"]
        assert written == len(facts) - 1, written

        full = run("proactive", "Who owns Apollo as project owner?", "--data-dir", data, "--as-of", "2024-02-20")
        assert full["memories"][0]["kind"] == "confirmed_handoff"
        profile = root / "profile.json"
        config = {"version": 1, "workspace_id": "fixture", "scope_id": "project-alpha",
                  "principal_id": "team", "data_dir": str(data), "allow_excerpts": True,
                  "native_grants": [{"source_id": ingested["source_id"],
                                     "conversation_ids": [rooms["Project Alpha"]]}]}
        dump(profile, config)
        invitation = run("remote", "invite", "--state", state, "--profile", profile)
        with subprocess.Popen([kb, "remote", "serve", "--state", state, "--listen", "127.0.0.1:0"],
                              stderr=subprocess.PIPE, stdout=subprocess.DEVNULL, encoding="utf-8", env=env) as host:
            try:
                started = host.stderr.readline()
                assert "127.0.0.1:" in started, started
                cred = root / "device.credential"
                run("remote", "pair", "--url", "http://" + started.split()[-1],
                    "--host-id", invitation["host_id"], "--credential", cred, body=invitation["code"] + "\n")

                def remote(tool, args, ok=True):
                    return run("remote", "call", "--credential", cred, "--tool", tool, body=json.dumps(args), ok=ok)

                day = {"as_of": "2024-02-20", "graph": True}
                limited = remote("search_derived_knowledge", dict(day, query="Who is the owner of Apollo?"))
                assert limited["scope_limited"] and len(limited["memories"]) == 1, limited
                item = limited["memories"][0]
                assert item["kind"] == "successor_unverified" and not item["candidates"], item
                assert {p["citation"]["message_id"] for p in item["supports"]} == {"public-owner", "public-leave"}
                older = remote("search_derived_knowledge", {"query": "owner of Apollo", "as_of": "2024-01-20"})
                assert older["memories"][0]["kind"] == "documented_owner"
                personal = remote("search_derived_knowledge", dict(day, query="通勤时听什么播客"))
                assert len(personal["memories"]) == 1, personal
                citation = personal["memories"][0]["supports"][0]["citation"]
                assert citation["message_id"] == "public-preference"
                assert preference in remote("get_evidence", {key: citation[key] for key in ("object_id", "file_version")})["excerpt"]
                for result in [limited, personal]:
                    serial = json.dumps(result, ensure_ascii=False)
                    assert not any(value in serial for value in ("PRIVATE-", "private-owner", "private-preference",
                                                               "private-original", "file_hash")), serial

                cakes = remote("search_derived_knowledge", dict(day, query="这段时间烤了几个蛋糕", since="2024-02-10"))
                assert len(cakes["memories"]) == 2, cakes
                assert {m["supports"][0]["effective_from"] for m in cakes["memories"]} == {"2024-02-15"}, cakes
                assert all(not any(e["relation"] == "POSSIBLE_RESTATEMENT" for e in m["edges"]) for m in cakes["memories"])
                festivals = remote("search_derived_knowledge", dict(day, query="How many film festivals did I attend?"))
                assert len(festivals["memories"]) == 1, festivals
                fact = festivals["memories"][0]["supports"][0]
                assert fact["value"] == "Taipei Film Festival" and fact["reported_date_only"] is True, fact
                assert fact["citation"]["message_id"] == "festival", fact
                assert any(edge["relation"] == "SUPPORTED_BY" for edge in festivals["memories"][0]["edges"]), festivals
                bounded = remote("search_derived_knowledge", dict(day, query="How many film festivals did I attend?", since="2024-02-10"))
                assert not bounded["memories"], bounded
                workouts = remote("search_derived_knowledge", dict(day, query="How many running workouts did I complete?", since="2024-02-10"))
                assert len(workouts["memories"]) == 1, workouts
                fact = workouts["memories"][0]["supports"][0]
                assert fact["effective_from"] == "2024-02-15" and fact["reported_date_only"] is False, fact
                food = remote("search_derived_knowledge", dict(day, query="What food do I prefer?"))
                assert any(memory["supports"][0]["value"] == "vegetarian" for memory in food["memories"]), food
                config["allow_excerpts"] = False
                dump(profile, config)
                remote("search_derived_knowledge", dict(day, query="owner of Apollo"), ok=False)
                assert "search_derived_knowledge" not in {t["name"] for t in run("remote", "info", "--credential", cred)["tools"]}
            finally:
                host.terminate()
    print("PASS: scoped derived memories, event and report dates, plans, food preferences, citations, and revocation")


if __name__ == "__main__":
    args = argparse.ArgumentParser()
    args.add_argument("--kb", required=True, type=Path)
    verify(args.parse_args().kb.resolve())
