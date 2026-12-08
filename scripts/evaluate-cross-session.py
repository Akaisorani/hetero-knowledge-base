"""Compare frozen software retrieval cases with claim-level proof checks."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from importlib import import_module
import json
from pathlib import Path
import re
from shutil import copytree
import time


workflow = import_module("evaluate-dev-workflow")
pilot = workflow.pilot


def answer_request(case, context):
    body = json.loads(pilot.request_body(case["question"], context))
    body["max_tokens"] = 560
    body["messages"][0]["content"] = (
        "Answer only with the supplied evidence and as of the date in the question. "
        "Read the actual excerpt before citing it. Code, tests, documentation, and decisions "
        "support different claims. Respect effective dates and explicit withdrawals. Treat "
        "future and proposed decisions as inactive. Say missing when you lack enough evidence. "
        'Return a JSON object with a claims map. For each requested key, use '
        '{"value":"short answer", "citations":["exact object ID from the evidence"]}. '
        "Keep values short: for a symbol give its bare name, for a decision give its value "
        "(or missing/conflict), and for a yes/no question give yes or no. "
        "Give separate citations for every source category requested."
    )
    keys = ", ".join(case["claims"])
    body["messages"][1]["content"] = f"Task: {case['question']}\nKeys: {keys}\nEvidence:\n{context}"
    return json.dumps(body, ensure_ascii=False).encode()


def grade(case, context, answer):
    rows = {row["object_id"]: row for row in context["citations"]}
    parsed = {}
    if answer:
        try:
            payload = json.loads(answer["answer"])
            if isinstance(payload, dict):
                parsed = payload.get("claims", payload)
        except (ValueError, TypeError):
            pass
    def citation(raw):
        raw = raw.strip()
        if raw in rows:
            return raw
        match = re.fullmatch(r"\[?([\w-]+) v(\d+)(?:\s+(\d+)[–-](\d+))?\]?", raw)
        if match:
            key, version, start, end = match.groups()
            item = rows.get(key)
            if item and item["file_version"] == int(version) and (
                start is None or (item["start_byte"], item["end_byte"]) == (int(start), int(end))
            ):
                return key
        return raw
    def matches(row, evidence):
        text = row["excerpt"]
        # SQL keyword sequences can span lines. Original bytes are verified in retrieve().
        comparable = " ".join(text.split()) if row["file_name"].endswith(".sql") else text
        return any(workflow.identify(row) == name and re.search(pattern, comparable, re.I)
                   for name, pattern in evidence)
    result = {}
    for name, rule in case["claims"].items():
        item = parsed.get(name, {}) if isinstance(parsed, dict) else {}
        value = item.get("value", "") if isinstance(item, dict) else item
        refs = item.get("citations", []) if isinstance(item, dict) else []
        value = value.strip() if isinstance(value, str) else ""
        ids = list(dict.fromkeys(citation(ref) for ref in refs if isinstance(ref, str))) if isinstance(refs, list) else []
        slots = rule["proof"]
        retrieved = [any(matches(row, alternatives) for row in rows.values()) for alternatives in slots]
        support = [any(ref in rows and matches(rows[ref], alternatives) for ref in ids)
                   for alternatives in slots]
        # A template specialization names the same underlying C++ symbol.
        generic = re.fullmatch(r"([A-Za-z_]\w*)<[^<>]+>", value)
        checked = generic[1] if generic and re.fullmatch(r"\^[A-Za-z_]\w*\$", rule["value"]) else value
        correct = bool(value and re.search(rule["value"], checked, re.I))
        good = [ref for ref in ids if correct and ref in rows and any(matches(rows[ref], s) for s in slots)]
        result[name] = dict(value=value, references=ids, value_correct=correct,
                            proof_retrieved=retrieved, proof_cited=support, supported=correct and all(support),
                            wrong_references=[ref for ref in ids if ref not in good])
    return result


def retrieve(kb, case, workspace):
    start = time.perf_counter()
    bundle = json.loads(workflow.run(kb, "search", case["question"], "--data-dir", workspace,
                                    "--retrieval-mode", "prepared", "--top-k", "10", "--limit", "10", "--hops", "2"))
    elapsed = round((time.perf_counter() - start) * 1000)
    context = bundle["context"]
    assert len(context["text"].encode()) == context["bytes"] <= 4800
    assert len(context["citations"]) <= 10
    for row in context["citations"]:
        original = json.loads(workflow.run(kb, "evidence", "--data-dir", workspace, "--object-id",
                                           row["object_id"], "--file-version", row["file_version"]))
        assert original["status"] == "current"
        assert original["text"].encode()[row["start_byte"]:row["end_byte"]].decode() == row["excerpt"]
    return context, elapsed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kb", required=True, type=Path)
    parser.add_argument("--corpus", required=True, type=Path)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--model-dir", required=True, type=Path)
    parser.add_argument("--cases", type=Path, default=Path("fixtures/cross-session-holdout/cases.json"))
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--budget", type=int, default=32_000)
    args = parser.parse_args()
    args.work.mkdir(parents=True)
    kb, model, work = (path.resolve() for path in (args.kb, args.model_dir, args.work))
    cases_bytes = args.cases.read_bytes()
    cases = json.loads(cases_bytes)
    key = args.key_file.read_text(encoding="utf-8-sig").strip() if args.key_file else None
    report = dict(status="running", token_usage=0, model=pilot.MODEL if key else None,
                  binary=pilot.sha(kb), cases_sha256=sha256(cases_bytes).hexdigest(),
                  sources={}, cases=[])
    for project in sorted({case["project"] for case in cases}):
        report["sources"][project] = {
            file.relative_to(args.corpus / project).as_posix(): sha256(file.read_bytes()).hexdigest()
            for file in sorted((args.corpus / project).rglob("*")) if file.is_file()
        }
    def save():
        pilot.dump(work / "report.json", report)

    with ThreadPoolExecutor(max_workers=2) as pool:
        def project_retrieval(project):
            root = args.corpus / project
            source, workspace = work / project / "source", work / project / "workspace"
            copytree(root / "source", source)
            workflow.ready(kb, source, workspace, model)
            results = {}
            for phase in ("initial", "updated"):
                if phase == "updated" and (root / "update").exists():
                    copytree(root / "update", source, dirs_exist_ok=True)
                    workflow.ready(kb, source, workspace, model)
                for case in cases:
                    if case["project"] == project and case.get("phase", "initial") == phase:
                        results[case["id"]] = retrieve(kb, case, workspace)
            return results
        pending = {project: pool.submit(project_retrieval, project) for project in report["sources"]}
        try:
            for case in cases:
                context, search_ms = pending[case["project"]].result()[case["id"]]
                body = answer_request(case, context["text"])
                answer = None
                if key:
                    if report["token_usage"] + len(body) + 560 > args.budget:
                        raise RuntimeError("token cap reached before next case")
                    answer = pilot.complete(key, body)
                    report["token_usage"] += answer["usage"]["total_tokens"]
                claims = grade(case, context, answer)
                report["cases"].append(dict(id=case["id"], project=case["project"], search_ms=search_ms,
                                            context=context, answer=answer, claims=claims))
                save()
                print(case["id"], {name: (item["proof_retrieved"], item["supported"])
                                   for name, item in claims.items()}, flush=True)
            report["status"] = "complete"
        finally:
            save()


if __name__ == "__main__":
    main()
