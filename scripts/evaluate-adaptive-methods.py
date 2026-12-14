"""Frozen synthetic cross-session tasks. Only fixture evidence goes to Sampling."""

from importlib import import_module
import argparse
import json
from pathlib import Path
import tempfile

reviewer = import_module("evaluate-claim-grounding")
CASES = [
    ("museum", "custody", "insurance", "keeper", "coverage"),
    ("festival", "venue", "transport", "capacity", "departure"),
    ("printing", "proof", "delivery", "edition", "courier"),
]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin", type=Path, default=Path("target/debug"))
    parser.add_argument(
        "--model-dir", type=Path, default=Path(".local/models/multilingual-e5-small")
    )
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--budget", type=int, default=45000)
    args = parser.parse_args()
    key = args.key_file.read_text(encoding="utf-8-sig").strip()
    usage = [0]
    kb = (args.bin / "kb.exe").resolve()
    bridge = (args.bin / "kb-agent-bridge.exe").resolve()
    for domain, first, second, field1, field2 in CASES:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, work, profile = (
                root / "sources",
                root / "work",
                root / "profile.json",
            )
            source.mkdir()
            for item, pair in [
                ("Azure", ("pear", "cobalt")),
                ("Coral", ("amber", "elm")),
            ]:
                for role, field, value in zip((first, second), (field1, field2), pair):
                    (source / f"{item}-{role}.md").write_text(
                        f"{domain} {item} {role} register. Confirmed {field} code is {value}.",
                        encoding="utf8",
                    )
            reviewer.workflow.ready(kb, source, work, args.model_dir.resolve())
            profile.write_text(
                json.dumps(
                    dict(
                        version=1,
                        workspace_id="learning",
                        scope_id=domain,
                        principal_id="reviewer",
                        data_dir=str(work),
                        kb_path=str(kb),
                        whole_workspace=True,
                        allow_memory=True,
                        allow_write=True,
                        allow_excerpts=True,
                    )
                ),
                encoding="utf8",
            )
            for method in ["train", "off", "auto"]:
                training = method == "train"
                item = "Azure" if training else "Coral"
                question = f"Reconcile {first} and {second} for {item}. Give the {field1} code and {field2} code separately with their current sources."
                arguments = {"question": question}
                if not training:
                    arguments["task"] = "answer"
                if method == "off":
                    arguments["use_procedures"] = False
                before = usage[0]
                answer, _ = reviewer.review(
                    bridge,
                    profile,
                    {},
                    key,
                    usage,
                    args.budget,
                    tool="learn_procedure_from_task" if training else "run_host_agent",
                    arguments=arguments,
                )
                values = ("pear", "cobalt") if training else ("amber", "elm")
                hits = sum(
                    any(
                        c["status"] == "supported"
                        and value in c["statement"].lower()
                        and any(
                            p["file_name"] == f"{item}-{role}.md"
                            and value in p["quote"].lower()
                            for p in c["evidence"]
                        )
                        for c in answer["claims"]
                    )
                    for role, value in zip((first, second), values)
                )
                print(
                    domain,
                    method,
                    "supported",
                    hits,
                    "learning",
                    answer.get("learning", {}).get("status"),
                    "reason",
                    answer.get("learning", {}).get("reason"),
                    "reused",
                    len(answer["procedures_consulted"]),
                    "extra",
                    answer["follow_up_searches"],
                    "tokens",
                    usage[0] - before,
                    flush=True,
                )
    print("total", usage[0])


if __name__ == "__main__":
    main()
