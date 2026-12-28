"""Build the CAC extension from the two standalone kb-link builds."""
import argparse
import json
from pathlib import Path
import re
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "integrations/codeagent"
FILES = (
    "codeagent-extension.json", ".cac-plugin/plugin.json", ".mcp.json", "README.md",
    "commands/hkb.md", "commands/hkb-settings.md", "skills/heterokb-query/SKILL.md", "server.cjs",
    "hooks/hooks.json",
)


def agentcenter(manifest, paths):
    # Declare the exact top-level files and recursive directories, including
    # hidden CAC metadata and platform runtimes added during assembly.
    entries = {"agcpm.json"}
    for path in paths:
        name, slash, _ = path.partition("/")
        entries.add(name + slash)
    metadata = dict(name=manifest["name"], version=manifest["version"], type="extension",
                    description=manifest["description"], files=sorted(entries))
    return (json.dumps(metadata, ensure_ascii=False, indent=2) + "\n").encode("utf8")


def package(target, out, legacy_id=False):
    manifest = json.loads((SOURCE / FILES[0]).read_text(encoding="utf8"))
    if (manifest != json.loads((SOURCE / FILES[1]).read_text(encoding="utf8"))
            or manifest["name"] != "codeagent-heterokb" or not manifest["description"].strip()
            or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", manifest["version"])):
        raise ValueError("Inconsistent CAC metadata")
    files = {name: SOURCE / name for name in FILES}
    win = target / "link-helper/kb-link"
    for name in ("kb-link.exe", "kb-transport.exe", "_internal", "notices"):
        path = win / name
        if not path.exists():
            raise FileNotFoundError(path)
        for item in (path.rglob("*") if path.is_dir() else [path]):
            if item.is_file():
                files["windows/" + item.relative_to(win).as_posix()] = item
    files["linux/kb-link"] = target / "link-linux/kb-link"
    if legacy_id:
        manifest["name"] = "heterokb"
    descriptor = agentcenter(manifest, files)
    if len(descriptor) + sum(item.stat().st_size for item in files.values()) > 250_000_000:
        raise ValueError("CAC uncompressed size exceeds 250 MB")
    out.mkdir(parents=True, exist_ok=True)
    dest = out / (manifest["name"] + ".zip")
    with ZipFile(dest, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("agcpm.json", descriptor)
        for name, path in sorted(files.items()):
            if legacy_id and name in ("codeagent-extension.json", ".cac-plugin/plugin.json"):
                archive.writestr(name, json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
            else:
                archive.write(path, name)
    print(dest, len(files) + 1, "entries,", dest.stat().st_size, "bytes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", type=Path, default=ROOT / "target")
    parser.add_argument("--out", type=Path, default=ROOT / "target/codeagent")
    parser.add_argument("--legacy-id", action="store_true",
                        help="Build a separate in-place update for existing heterokb marketplaces")
    args = parser.parse_args()
    package(args.target, args.out, args.legacy_id)
