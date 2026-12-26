"""Exercise desktop policies using isolated synthetic files only."""

import json
from pathlib import Path
from subprocess import run
import sys
from tempfile import TemporaryDirectory

base = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(base / "integrations/s3"))
from git_catalog import build  # noqa: E402

with TemporaryDirectory() as temp:
    tmp = Path(temp)
    repo = tmp / "Atlas"
    db = tmp / "test-db"

    def call(*args):
        p = run(
            [base / "target/release/kb.exe", *args], capture_output=True, timeout=90
        )
        assert not p.returncode, p.stderr.decode("utf8", "replace")[:500]
        return json.loads(p.stdout)

    def git(*args):
        run(
            [
                "git",
                "-C",
                repo,
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            check=True,
            capture_output=True,
        )

    def write(name, text):
        dest = repo / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf8")

    for name in [
        ".credentials.json",
        ".hidden/.secret.md",
        "secrets-prod.md",
        "id_dsa.txt",
        ".pki/store.md",
        ".ssh/key.txt",
        ".ssh/nested/config",
        ".ssh/id_rsa",
        ".ssh/id_custom.md",
        ".venv/pip.md",
        "__pycache__/cache.txt",
        ".codex/auth.json",
        ".codex/sessions/s.txt",
        ".aws/credentials.txt",
        "private/info.md",
        "tmp/x/z1.md",
        "branch/debug.txt",
        "test.pem",
        "src/secret.json",
    ]:
        write(name, "REDACTEDCANARY")
    write(
        ".ssh/config",
        "Host AtlasServer\n User REDACTEDCANARY\n HostName REDACTEDCANARY\n",
    )
    write(".ssh/ssh_config", "Host MercurySrv\n IdentityFile REDACTEDCANARY\n")
    write(".env", "ENVIRONMENTTAG=REDACTEDCANARY\n")
    write(".env.local", "export BREAKPOINT=REDACTEDCANARY\n")
    write(".codex/skills/guide/SKILL.md", "CYPRESSAGENT")
    write(".project/README.md", "FROSTWORK")
    write("src/code.md", "INDEPENDENTBODY")
    write("branch/private/info.md", "NONROOTED")
    git("init", "-b", "main")
    git("add", "src/code.md")
    git("commit", "-m", "ProjectNova")
    git("remote", "add", "origin", "https://fake:REDACTEDCANARY@example.invalid/Atlas")
    git("add", "private/info.md")
    git("commit", "-m", "REDACTEDCANARY")
    patterns = "# extra rules\n/private/\n**/debug.txt\ntmp/**/z?.md"

    def scan(rules):
        return call(
            "ingest",
            "--data-dir",
            db,
            "--root",
            repo,
            "--embedding",
            "test",
            "--exclude",
            rules,
        )

    def find(q):
        return call("search", q, "--data-dir", db, "--retrieval-mode", "lexical")[
            "evidence"
        ]

    preview = call("preview", "--root", repo, "--exclude", patterns)
    assert preview["selected_files"] == 8, preview
    for invalid in ("!id_rsa", "dir\\sub", "../credentials", "docs/**name", "[abc]"):
        rejected = run(
            [
                base / "target/release/kb.exe",
                "preview",
                "--root",
                repo,
                "--exclude",
                invalid,
            ],
            capture_output=True,
            timeout=20,
        )
        assert rejected.returncode, invalid
    scan(patterns)
    for term in [
        "AtlasServer",
        "MercurySrv",
        "ENVIRONMENTTAG",
        "BREAKPOINT",
        "CYPRESSAGENT",
        "FROSTWORK",
        "NONROOTED",
    ]:
        hit = find(term)
        assert hit, term
        item = hit[0]
        proof = call(
            "evidence",
            "--object-id",
            item["object_id"],
            "--file-version",
            str(item["source"]["version"]),
            "--data-dir",
            db,
        )
        assert term in proof["text"] and "REDACTEDCANARY" not in str(proof), term
    assert not find("REDACTEDCANARY")
    scan(patterns + "\n.project/")
    assert not find("FROSTWORK")
    print(
        "PASS hidden docs, env and SSH projection, readback, blocked secrets, scoped rules + reindex"
    )

    def catalog(**options):
        result = build(repo, tmp / "snapshots", "test", exclude=patterns, **options)
        data = "".join(
            file.read_text(encoding="utf8")
            for file in Path(result["directory"]).glob("*.txt")
        )
        assert "REDACTEDCANARY" not in data and "INDEPENDENTBODY" not in data
        assert "origin" in data and "src/code.md" in data
        return result, data

    r, content = catalog()
    assert r["commits"] == 1 and "ProjectNova" in content
    assert catalog()[0]["reused"] == 2
    git("switch", "-c", "feature/recall")
    write("src/code.md", "INDEPENDENTBODY v2")
    git("commit", "-am", "NextIteration")
    r, content = catalog(titles=False)
    assert (
        r["commits"] == 2
        and "feature/recall" in content
        and "ProjectNova" not in content
        and "NextIteration" not in content
    )
    assert catalog(limit=1)[0]["commits"] == 1
    write("test/regress/recall.sql", "INDEPENDENTBODY")
    git("add", "test/regress/recall.sql")
    git("commit", "-m", "regression")
    git("switch", "main")
    git("merge", "--no-ff", "-m", "!407 Fix planner order", "feature/recall")
    _, merged = catalog(limit=1)
    assert "!407" in merged and "第一父提交" in merged
    assert "测试路径 test/regress/recall.sql" in merged
    git("switch", "-c", "feature/mixed")
    write("src/code.md", "INDEPENDENTBODY v3")
    write("private/info.md", "changed")
    git("commit", "-am", "restricted")
    git("switch", "main")
    git("merge", "--no-ff", "-m", "REDACTEDCANARY", "feature/mixed")
    _, mixed = catalog(limit=1)
    assert "未收录提交标题" in mixed and "private/info.md" not in mixed
    print(
        "PASS Git branch, remote redaction, incremental update, title suppression, path exclusions + retention"
    )

    large = tmp / "large"

    def register(rules):
        return call(
            "large-source", "register", large, repo, "md", "test", "--exclude", rules
        )["source_id"]

    sid = register(patterns)
    call("large-source", "scan", large, sid)

    def contains(key):
        return bool(
            call("search", key, "--data-dir", large, "--retrieval-mode", "lexical")[
                "evidence"
            ]
        )

    assert contains("FROSTWORK") and not contains("REDACTEDCANARY")
    assert register(patterns + "\n.project/") == sid
    call("large-source", "scan", large, sid, "--refresh")
    assert not contains("FROSTWORK") and contains("CYPRESSAGENT")
    print(
        "PASS partitioned source refresh honors exclusions and retains unaffected files"
    )
