"""Offline legacy private notes -> an explicitly mapped center principal.

Run in the legacy cloud environment with the new Link modules on PYTHONPATH.
Use a private copy of host.db + identity.json. Never infer owners from names.
"""

import argparse
import json
from pathlib import Path
import tempfile

from cloud_host import Host
from cloud_store import Cloud
from federation import db, state
from hub import encode, invoke, require
from hashlib import sha256


def migrate(legacy, old, home, username, runtime, apply):
    with db(state(home), True) as c:
        rows = c.execute(
            """SELECT DISTINCT m.principal FROM members m JOIN enrollments e
            ON e.principal=m.principal JOIN devices d ON d.id=e.device
            WHERE m.name=? AND d.active AND e.share='private:'||m.principal""",
            (username,),
        ).fetchall()
    require(len(rows) == 1, "Missing or ambiguous personal enrollment")
    principal = rows[0][0]
    folder = state(home).parent / "personal" / principal
    require(
        (folder / ".knowledge-workspace").is_file()
        and folder.resolve().parent == (state(home).parent / "personal").resolve()
    )
    owner = legacy.one("SELECT personal FROM users WHERE name=?", old)
    require(owner, "Unknown legacy account")
    pending = []
    for record in legacy.run(
        "SELECT * FROM records WHERE space=? ORDER BY id", owner["personal"]
    ):
        note = legacy.memory(record)
        require(note["visibility"] == "private" and not note["evidence"])
        require(
            note["title"].strip()
            and len(note["title"].encode()) <= 320
            and note["text"].strip()
            and len(note["text"].encode()) <= 8192,
            "A note exceeds native limits. Nothing was truncated.",
        )
        rid = "import-" + sha256(encode([owner["personal"], record["oid"]])).hexdigest()
        pending.append(
            dict(
                kind="memory.put",
                visibility="private",
                evidence=[],
                memory_kind="handoff",
                title=note["title"],
                text=note["text"],
                record_id=rid,
                expected_revision=0,
                idempotency_key=rid,
            )
        )
    verified = 0
    if apply:
        with tempfile.TemporaryDirectory(dir=home) as tmp:
            profile = Path(tmp) / "private.json"
            profile.write_bytes(
                encode(
                    dict(
                        version=1,
                        workspace_id="personal",
                        scope_id="personal",
                        principal_id=principal,
                        data_dir=str(folder),
                        flat_share=True,
                        whole_workspace=False,
                        allow_excerpts=True,
                        allow_write=True,
                        allow_memory=True,
                        kb_path=str(runtime / "kb"),
                    )
                )
            )
            source = dict(bridge=str(runtime / "kb-agent-bridge"), profile=str(profile))
            for data in pending:
                receipt = invoke(source, "apply_knowledge_change", data)
                require(receipt["object_id"] == "memory:" + data["record_id"])
                check = invoke(
                    source,
                    "get_evidence",
                    dict(object_id=receipt["object_id"], file_version=1),
                )
                require(
                    all(
                        check[k] == data[k]
                        for k in ("title", "text", "visibility", "evidence")
                    )
                )
                verified += 1
    return dict(private_records=len(pending), verified=verified)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("legacy", "config", "home", "runtime"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--source", required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    keys = json.loads((args.legacy / "identity.json").read_bytes())
    cfg = json.loads(args.config.read_bytes())
    cloud = Cloud(args.legacy, cfg, bytes.fromhex(keys["secret"]), keys["host"])
    host = Host(args.legacy, keys["route"], cloud)
    print(
        json.dumps(
            migrate(
                host,
                args.source,
                args.home.resolve(),
                args.target,
                args.runtime.resolve(),
                args.apply,
            )
        )
    )
