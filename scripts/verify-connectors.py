"""End-to-end connector checks with a temporary registry, engine and synthetic inputs."""

import argparse
import json
from pathlib import Path
import platform
import sys
import tempfile
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from integrations.connectors.publication import Engine, load  # noqa: E402


def record(name, revision, text):
    return {
        "object": dict(
            id=name,
            title=name,
            locator="handbook://" + name,
            revision=revision,
            media_type="text/markdown",
        ),
        "text": text,
    }


def verify_plugin(engine, example):
    workspace = engine.workspace
    workspace.mkdir()
    instance = engine.base / "book"
    instance.mkdir(parents=True)
    cfg = dict(template="plugin", plugin="demo.handbook", source="handbook")
    system = (
        platform.system().lower()
        + "-"
        + platform.machine().lower().replace("amd64", "x86_64")
    )

    def install(version, fixture):
        path = workspace.parent / ("sample-" + version + ".zip")
        with zipfile.ZipFile(path, "w") as package:
            package.write(example, example.name)
            package.writestr(
                "plugin.json",
                json.dumps(
                    dict(
                        version=1,
                        name="Handbook",
                        id=cfg["plugin"],
                        release=version,
                        platform=system,
                        source_protocol=1,
                        permission="trusted_current_user",
                        entry=example.name,
                        requires_host=">=0.9.9, <2.0.0",
                    )
                ),
            )
            package.writestr("snapshot.json", json.dumps(fixture))
        engine.call("plugin", "install-local", engine.plugins, path)

    def authorize():
        engine.call(
            "plugin",
            "authorize",
            engine.plugins,
            cfg["plugin"],
            workspace,
            "--trust-current-user",
        )

    def hits(text):
        return engine.call("search", text, "--baseline", "--data-dir", workspace)[
            "evidence"
        ]

    before = record("policy", "r1", "Arcticset uses three retries.")
    install(
        "1.0.1",
        {
            "snapshot": "s1",
            "active": [before, record("gone", "r1", "Orchidgold")],
            "history": [],
        },
    )
    authorize()
    first = engine.sync(instance, cfg)
    proof = next(row for row in hits("Arcticset") if "three" in row["excerpt"])
    assert not engine.sync(instance, cfg)["changed"]
    install(
        "1.0.2",
        {
            "snapshot": "s2",
            "previous": "s1",
            "removed": ["gone"],
            "history": [before],
            "active": [
                record("policy", "r2", "Arcticset uses nine retries."),
                record("added", "r1", "Pinegreen event."),
            ],
        },
    )
    try:
        engine.sync(instance, cfg)
        raise AssertionError("accepted an unauthorized version")
    except RuntimeError as exc:
        assert "trust" in str(exc) or "authoriz" in str(exc), exc
    authorize()
    # Fail after preparing a new batch, then simulate death immediately after publication.
    original = engine.call

    def interrupt(*args, **kwargs):
        if args[0] == "ingest":
            raise RuntimeError("interrupted")
        return original(*args, **kwargs)

    with patch.object(engine, "call", interrupt):
        try:
            engine.sync(instance, cfg)
            raise AssertionError("interruption ignored")
        except RuntimeError as exc:
            assert str(exc) == "interrupted"
    assert (
        "three"
        in next(row for row in hits("Arcticset") if "Arcticset" in row["excerpt"])[
            "excerpt"
        ]
    )
    assert load(instance / "manifest.json")["state"]["snapshot"] == "s1"
    with patch.object(engine, "finish", side_effect=InterruptedError):
        try:
            engine.sync(instance, cfg)
            raise AssertionError("expected lost response")
        except InterruptedError:
            pass
    restored = engine.sync(instance, cfg)
    assert not restored["changed"] and restored["generation"] > first["generation"]
    assert load(instance / "manifest.json")["state"]["snapshot"] == "s2"
    sources = engine.call("sources", "--data-dir", workspace)["sources"]
    assert len(sources) == 1 and sources[0]["source_id"] == first["source_id"]
    assert any("nine" in row["excerpt"] for row in hits("Arcticset"))
    assert not any("Orchidgold" in row["excerpt"] for row in hits("Orchidgold"))
    assert any("Pinegreen" in row["excerpt"] for row in hits("Pinegreen"))
    previous = engine.call(
        "evidence",
        "--object-id",
        proof["object_id"],
        "--file-version",
        str(proof["source"]["version"]),
        "--data-dir",
        workspace,
    )
    assert previous["status"] != "current"
    # A new manifest may refer to identical content. The receipt still advances
    # in the no-op branch without forcing a fresh generation.
    prior = load(instance / "manifest.json")
    refreshed = engine.sync(instance, cfg, rebuild=True)
    current = load(instance / "manifest.json")
    assert current["receipt"] != prior["receipt"]
    assert (
        current["receipt"]
        == engine.registration(instance / "input")["connector_commit"]
    )
    assert current["generation"] == refreshed["generation"]
    try:
        engine.call("ingest", "--root", instance / "input", "--data-dir", workspace)
        raise AssertionError("managed input was ingested outside connector")
    except RuntimeError as exc:
        assert "managed source" in str(exc), exc

    # Emulate a live v1 plugin delta on the authorized revision, including deletion of the last page.
    def empty_delta(*args, **kwargs):
        if args[:2] == ("plugin", "changes"):
            assert args[-1] == "s2"
            return dict(
                status="ok", snapshot="s3", upserts=[], removed=["added", "policy"]
            )
        return original(*args, **kwargs)

    with patch.object(engine, "call", empty_delta):
        engine.sync(instance, cfg)
    assert not load(instance / "manifest.json")["files"]
    assert not any("Pinegreen" in row["excerpt"] for row in hits("Pinegreen"))
    print(
        "PASS P0 single source, upgrades, authorization, insert/edit/delete, no-op, failed ingest, lost response, citation"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--kb", type=Path, default=ROOT / "target/debug/kb.exe")
    parser.add_argument(
        "--example",
        type=Path,
        default=ROOT / "target/release/kb-demo-virtual-source.exe",
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="hkb-host-") as tmp:
        base = Path(tmp)
        verify_plugin(
            Engine(args.kb, base / "workspace", base / "home", test=True), args.example
        )
