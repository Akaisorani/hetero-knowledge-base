"""Create a source distribution for hosts that only need the portable Agent bridge."""
import argparse
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path


def package(destination):
    repo = Path(__file__).resolve().parents[1]
    manifest = (repo / "Cargo.toml").read_text(encoding="utf-8")
    selected = {"anyhow", "rusqlite", "serde", "serde_json", "sha2", "uuid", "tokio", "tempfile"}
    deps = manifest.split("[workspace.dependencies]\n")[1].split("\n[")[0].splitlines()
    dependencies = "\n".join(line for line in deps if line.split(" = ")[0] in selected)
    package_meta = manifest.split("[workspace.package]\n")[1].split("\n[")[0]
    with tempfile.TemporaryDirectory(prefix="kb-bridge-src-") as temp:
        stage = Path(temp)
        crate = Path("crates/agent-bridge")
        shutil.copytree(repo / crate, stage / crate, ignore=shutil.ignore_patterns("__pycache__"))
        (stage / "docs").mkdir()
        shutil.copy(repo / "docs/multimodal-sql-agent.md", stage / "docs")
        shutil.copy(repo / "Cargo.lock", stage)
        (stage / "Cargo.toml").write_text(
            '[workspace]\nresolver = "2"\nmembers = ["crates/agent-bridge"]\n\n'
            f'[workspace.package]\n{package_meta}\n[workspace.dependencies]\n{dependencies}\n', encoding="utf-8")
        # Keep workspace dependency versions. Cargo prunes unreachable packages.
        subprocess.run(["cargo", "metadata", "--offline", "--format-version", "1", "--filter-platform",
                        "x86_64-unknown-linux-gnu"], cwd=stage, stdout=subprocess.DEVNULL, check=True)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(destination, "w:gz") as archive:
            for file in sorted(stage.rglob("*")):
                if file.is_file():
                    archive.add(file, arcname="heterokb-agent-bridge/" + file.relative_to(stage).as_posix())
    print(destination.resolve())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    package(parser.parse_args().output)
