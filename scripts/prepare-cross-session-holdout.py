"""Materialize frozen, isolated sources for the cross-session benchmark."""
import argparse
import json
from pathlib import Path
from shutil import copytree
from urllib.request import urlopen


REVISION = "3f383b4616bb91948a6d4859158087ad19bee833"
UPSTREAM = f"https://raw.githubusercontent.com/opengauss-mirror/openGauss-server/{REVISION}"
OPEN_GAUSS = (
    "README.en.md",
    "docs/en/extension_reference/shark_merge_into.md",
    "src/gausskernel/runtime/vecexecutor/vecnode/vecmergeinto.cpp",
    "src/include/vecexecutor/vecmergeinto.h",
    "src/test/regress/sql/single_node_mergeinto.sql",
    "src/test/regress/sql/merge_into_updated.sql",
    "src/test/regress/sql/merge_into_selfmodified.sql",
    "src/test/regress/sql/upsert_returning.sql",
    "src/test/regress/sql/upsert_explain.sql",
    "src/test/regress/sql/gpi_merge_upsert_subpartition.sql",
    "src/test/regress/sql/upsert_where.sql",
    "src/test/regress/sql/upsert_trigger_test.sql",
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--fixture", type=Path, default=Path("fixtures/cross-session-holdout"))
    args = parser.parse_args()
    args.destination.mkdir(parents=True)
    for project in sorted(args.fixture.iterdir()):
        if project.is_dir():
            copytree(project, args.destination / project.name)
    for item in OPEN_GAUSS:
        output = args.destination / "opengauss" / "source" / item
        output.parent.mkdir(parents=True, exist_ok=True)
        with urlopen(f"{UPSTREAM}/{item}", timeout=30) as response:
            output.write_bytes(response.read())
    (args.destination / "upstream.json").write_text(
        json.dumps({"revision": REVISION, "source_files": OPEN_GAUSS}, indent=2) + "\n",
        encoding="utf8",
    )


if __name__ == "__main__":
    main()
