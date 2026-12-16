"""Run all workspace guides against the actual local search and update paths."""

import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KB = ROOT / "target/release/kb.exe"


# Read exactly the same templates the desktop uses, including editable vocabulary.
def templates():
    src = (ROOT / "apps/desktop/ui/domain-guides.js").read_text(encoding="utf8")
    data = json.loads(src.split("export const guides = ", 1)[1].split(";", 1)[0])
    fn = src.split("export function bindGuides", 1)[0].replace("export ", "")
    texts = json.loads(
        subprocess.check_output(
            ["node", "--input-type=module"],
            input=(
                fn + "\nconsole.log(JSON.stringify(guides.map(guideText)))"
            ).encode(),
        )
    )
    return list(zip(data, texts, strict=True))


def verify(tmp):
    ws = tmp / "workspace"
    docs = tmp / "docs"
    docs.mkdir()

    def kb(*args, text=None):
        return json.loads(
            subprocess.check_output(
                [KB, *args, "--data-dir", ws],
                input=text.encode() if text is not None else None,
                timeout=90,
            )
        )

    def search(term):
        return kb(
            "search", term, "--retrieval-mode", "lexical", "--top-k", "3", "--hops", "0"
        )["evidence"]

    examples = templates()
    for i, (guide, _) in enumerate(examples):
        (docs / f"record{i}.md").write_text(
            guide[4].split("=")[-1] + ": alpha" + str(i), encoding="utf8"
        )

    def index():
        kb("ingest", "--root", docs, "--embedding", "test")

    def save(text):
        assert kb("agent-context", "--mode", "save", text=text)["text"] == text

    index()
    for i, (guide, text) in enumerate(examples):
        term = guide[4].split("=")[0]
        assert not search(term), term
        save(text)
        hits = search(term)
        assert len(hits) == 1 and hits[0]["domain_fields"][0]["label"] == term, (
            term,
            hits,
        )
        field = hits[0]["domain_fields"][0]
        assert field["quote"] in hits[0]["excerpt"] and field["quote"].endswith(
            "alpha" + str(i)
        )
        save("")
    save(examples[1][1])
    (docs / "record1.md").write_text("Owner: Beta", encoding="utf8")
    index()
    hits = search("负责人")
    assert hits[0]["domain_fields"][0][
        "quote"
    ] == "Owner: Beta" and "alpha1" not in str(hits)
    save("")
    assert not search("负责人")
    print(
        "PASS",
        len(examples),
        "guides: synonym retrieval, verbatim fields, incremental change and removal",
    )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="kb-guides-") as d:
        verify(Path(d))
