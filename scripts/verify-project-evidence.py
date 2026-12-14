"""Isolated source, revision, bibliographic and locator regression tests. No model calls."""

import argparse
import json
from pathlib import Path
import subprocess
import tempfile
from zipfile import ZipFile

# Frozen lookup targets, expected literal evidence and excluded distractors.
PAPERS = [
    ("Atlas", "Orchid", "OrchidMinor"),
    ("Cascade", "Meadow", "MeadowMinor"),
    ("Silver", "Cobalt", "CobaltMinor"),
    ("Spectrum", "Copper", "CopperMinor"),
    ("Signal", "Marble", "MarbleMinor"),
]
QUESTIONS = [
    ("同名论文的正式版是哪个版本", "version = {published}", "version = {draft}"),
    ("题录对应哪个 PMID", "PMID  - 8310", "PMID  - 9310"),
    ("更正通知包含哪个编号", "CORRIGENDUM", "RETRACTED"),
    ("附表分数位于哪个单元格", "[Score] = ", "HIDDEN_DRAFT"),
    ("哪段 Notebook 有该条记录", "Cell #", "UNTRUSTED_OUTPUT"),
    ("有无补充图的原始出处", None, "FigMissing"),
]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--kb", type=Path, default=Path("target/debug/kb.exe"))
    parser.add_argument("--opengauss", type=Path)
    args = parser.parse_args()
    kb = args.kb.resolve()

    def run(*cmd, reject=False, markdown=False):
        result = subprocess.run([kb, *cmd], capture_output=True, encoding="utf-8")
        if reject:
            assert result.returncode or not json.loads(result.stdout)["evidence"]
            return
        assert result.returncode == 0, (cmd, result.stderr[-1200:])
        return result.stdout if markdown else json.loads(result.stdout)

    def ingest(source):
        return run("ingest", "--data-dir", ws, "--root", source, "--embedding", "test")[
            "source_id"
        ]

    def collect(source, query, *opts, **kw):
        return run(
            "dossier",
            "--data-dir",
            ws,
            "--source",
            source,
            "--query",
            query,
            *opts,
            **kw,
        )

    with tempfile.TemporaryDirectory(dir=".local") as folder:
        tmp = Path(folder).resolve()
        ws, repo, other, research = [
            tmp / name for name in ("work", "project", "ci", "books")
        ]
        for directory in [repo, other, research]:
            directory.mkdir()

        def git(*args):
            return subprocess.check_output(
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
                    "-c",
                    "core.autocrlf=false",
                    *args,
                ],
                encoding="utf8",
            ).strip()

        git("init", "-q", "-b", "main")
        symbol = "archive_folio"
        (repo / "library.py").write_bytes(b"def archive_folio():\n    return 'old'\n")
        (repo / "test_library.py").write_bytes(b"assert archive_folio() == 'old'\n")
        git("add", ".")
        git("commit", "-qm", "old")
        old = git("rev-parse", "HEAD")
        git("branch", "obsolete")
        (repo / "library.py").write_bytes(
            b"def archive_folio():\n    return 'current'\n"
        )
        git("commit", "-qam", "new")
        new = git("rev-parse", "HEAD")
        code = ingest(repo)
        for group, expected in [
            ("main", "matches_revision"),
            ("obsolete", "working_copy_differs"),
        ]:
            evidence = collect(code, symbol, "--git", repo, "--ref", group)["evidence"]
            assert len(evidence) >= 2, evidence
            assert any(
                e["git"]["path"] == "library.py" and e["git"]["state"] == expected
                for e in evidence
            ), evidence
            assert not any(e["receipt"] for e in evidence)
        for index, (rev, status) in enumerate(
            [(old, "passed"), (new, "failed"), (new, "passed")]
        ):
            (other / f"{index}.txt").write_text(
                f"role: test-receipt\nsubject: {symbol}\nsuite: suite{index}\ncommit: {rev}\nstatus: {status}\n",
                encoding="utf8",
            )
        ci = ingest(other)
        assert all(
            not r["receipt"] for r in collect(code, symbol, "--git", repo)["evidence"]
        )
        both = collect(code, symbol, "--git", repo, "--source", ci)["evidence"]
        assert {r["receipt"] for r in both} == {
            None,
            "reported_pass",
            "reported_failure",
            "different_or_missing_revision",
        }, both
        run("source-set", "--data-dir", ws, "--source-id", ci, "--enabled", "no")
        collect(ci, symbol, reject=True)
        print(
            "PASS two sources, branch mismatch, missing, old, failed, passed, revoked",
            flush=True,
        )

        if args.opengauss:
            import shutil

            target = tmp / "gauss"
            shutil.copytree(args.opengauss, target)
            gauss = ingest(target)
            found = collect(gauss, "ExecVecMerge")["evidence"]
            assert {"vecmergeinto.h", "vecmergeinto.cpp"} <= {
                Path(r["source"]["path"]).name for r in found
            }, found
            print("PASS openGauss definition and header", flush=True)

        bib, ris, cells, book = [], [], [], []
        for i, (title, ident, distractor) in enumerate(PAPERS):
            for key, version in [(ident, "published"), (distractor, "draft")]:
                bib.append(
                    f"@article{{ref{i}{key},\n title = {{{title}}},\n doi = {{10.0000/{key}}},\n version = {{{version}}}\n}}\n"
                )
                ris.append(
                    f"TY  - JOUR\nTI  - {title}\nDO  - 10.0000/{key}\nPMID  - {83100 + i if key == ident else 93100 + i}\nER  -\n"
                )
            (research / f"notice{i}.md").write_text(
                f"CORRIGENDUM\ncorrects: 10.0000/{ident}\n", encoding="utf8"
            )
            cells.append(
                dict(
                    cell_type="markdown",
                    source=[f"Comparison for {ident}."],
                    outputs=["UNTRUSTED_OUTPUT"],
                )
            )
            n = i + 2
            book.append(
                f'<row><c r="A{n}" t="inlineStr"><is><t>{ident}</t></is></c><c r="B{n}"><v>{n * 11}</v></c></row>'
            )
        (research / "library.bib").write_text("".join(bib), encoding="utf8")
        (research / "zotero.ris").write_text("".join(ris), encoding="utf8")
        (research / "notes.ipynb").write_text(
            json.dumps(dict(cells=cells)), encoding="utf8"
        )
        (research / "appendix.csv").write_text(
            'name,note\nOrchid,"part one\npart two"\nOther,unused\n', encoding="utf8"
        )
        (research / "measure.tsv").write_text(
            "item\tmeasure\nOrchid\tQ55\nOther\tQ77", encoding="utf8"
        )
        with ZipFile(research / "measurements.xlsx", "w") as f:
            f.writestr(
                "xl/workbook.xml",
                '<workbook xmlns:r="urn:r"><sheet name="Extras" r:id="rId7"/></workbook>',
            )
            f.writestr(
                "xl/_rels/workbook.xml.rels",
                '<Relationships><Relationship Id="rId7" Target="worksheets/sheet2.xml"/></Relationships>',
            )
            f.writestr("xl/sharedStrings.xml", "<sst><si><t>Score</t></si></sst>")
            f.writestr(
                "xl/worksheets/sheet2.xml",
                '<worksheet><row><c r="B1" t="s"><v>0</v></c></row>'
                + "".join(book)
                + '<row hidden="1"><c r="A8" t="inlineStr"><is><t>Orchid HIDDEN_DRAFT</t></is></c></row></worksheet>',
            )
        books = ingest(research)
        passed = 0
        for i, (_, ident, other_key) in enumerate(PAPERS):
            packet = collect(books, ident)
            rows = packet["evidence"]
            assert all(other_key not in r["text"] for r in rows)
            assert any(r["metadata"].get("doi") == "10.0000/" + ident for r in rows), (
                rows
            )
            assert (
                packet["notices"]
                and packet["notices"][0]["target"] == "10.0000/" + ident
            ), packet
            for question, required, excluded in QUESTIONS:
                if required is None:
                    assert collect(books, ident + "FigMissing")["evidence"] == []
                else:
                    if required.startswith("PMID"):
                        required += str(i)
                    if required.startswith("[Score]"):
                        required = f"Extras!B{i + 2} " + required + str((i + 2) * 11)
                    if required.startswith("Cell #"):
                        required += str(i + 1)
                    assert any(
                        required in r["text"] and ident in r["text"] for r in rows
                    ), (question, required, [r["text"] for r in rows])
                    assert all(excluded not in r["text"] for r in rows)
                passed += 1
            if not i:
                assert any(
                    "part one\npart two" in r["text"].replace("\r\n", "\n")
                    and "unused" not in r["text"]
                    for r in rows
                ), [r["text"] for r in rows]
                assert any("Q55" in r["text"] and "Q77" not in r["text"] for r in rows)
                assert "Extras!B2" in collect(books, ident, "--markdown", markdown=True)
        print(
            f"PASS {passed} locator checks (five independent packets, six checks each), quoted CSV, TSV, Markdown",
            flush=True,
        )


if __name__ == "__main__":
    main()
