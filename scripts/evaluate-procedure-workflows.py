"""Paired real-model developer workflows, from learning through source revision."""
import argparse
import ast
from importlib import import_module
import json
from pathlib import Path
import re
from shutil import copytree
import subprocess


grounding = import_module("evaluate-claim-grounding")
workflow = grounding.workflow
pilot = grounding.pilot


def proof_matches(proof, expected):
    name, pattern = expected
    quote = proof["quote"]
    if name.endswith(".sql"):
        quote = " ".join(quote.split())
    return (proof.get("file_name") == name or proof.get("message_id") == name) and bool(re.search(pattern, quote, re.I))


def grade(answer, expected):
    sources = [
        (word, any(claim["status"] == "supported" and word.casefold() in claim["statement"].casefold()
                   and any(proof_matches(proof, spec) for proof in claim["evidence"])
                   for claim in answer["claims"]))
        for word, *spec in expected
    ]
    quoted = [proof for claim in answer["claims"] if claim["status"] == "supported" for proof in claim["evidence"]]
    on_target = sum(any(proof_matches(proof, spec) for _, *spec in expected) for proof in quoted)
    return dict(supported=sum(passed for _, passed in sources), expected=len(sources),
                quote_count=len(quoted), relevant_quotes=on_target, details=dict(sources))


def safe_behavior(program, expected):
    """Execute only a bounded pure function with two value parameters."""
    allowed = (ast.Module, ast.FunctionDef, ast.arguments, ast.arg, ast.If, ast.IfExp, ast.Return,
               ast.Compare, ast.Eq, ast.NotEq, ast.Name, ast.Load, ast.Constant)
    try:
        tree = ast.parse(program)
        nodes = list(ast.walk(tree))
        if len(tree.body) != 1 or len(nodes) > 60 or any(type(node) not in allowed for node in nodes):
            return False
        func = tree.body[0]
        if not isinstance(func, ast.FunctionDef) or func.name != "action" or func.decorator_list or func.returns:
            return False
        args = func.args
        names = [arg.arg for arg in args.args]
        if names != ["observed", "expected"] or args.defaults or args.posonlyargs or args.kwonlyargs or args.vararg or args.kwarg:
            return False
        if any(isinstance(node,ast.FunctionDef) and node is not func or isinstance(node,ast.Name)
               and node.id not in names or isinstance(node,ast.arg) and node.annotation for node in nodes):
            return False
        scope = {"__builtins__": {}}
        exec(compile(tree, "<isolated benchmark function>", "exec"), scope)
        return all(scope["action"](a,b) == expected[0 if a != b else 1] for a,b in [(1,1),(0,1),(4,3),(7,7)])
    except (SyntaxError, TypeError, ValueError, NameError, RecursionError, KeyError):
        return False


def generate_function(case, answer, key, usage, cap):
    body = json.loads(pilot.request_body("", ""))
    body["max_tokens"] = 220
    body["messages"] = [
        {"role":"system","content":"Implement a single pure Python function action(observed, expected) from the project evidence. Return JSON with answer (Python source) and citations (array of original IDs). Only if/return and equality; no imports, builtins or Markdown. Infer the equality case from original context. Output compilable code."},
        {"role":"user","content":json.dumps({"task":case["question"],"findings":[claim for claim in answer["claims"] if claim["status"] == "supported"]},ensure_ascii=False)},
    ]
    payload = json.dumps(body,ensure_ascii=False).encode()
    if usage[0] + len(payload) + body["max_tokens"] > cap:
        raise RuntimeError("token cap reached before implementation check")
    output = pilot.complete(key,payload)
    usage[0] += output["usage"]["total_tokens"]
    return dict(pass_=safe_behavior(output["answer"],case["behavior"]),result=output)


def tool(kb, profile, name, args):
    """One ephemeral host, with no Sampling, for revision checks."""
    frames = [
        {"id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25"}},
        {"method":"notifications/initialized"},
        {"id":2,"method":"tools/call","params":{"name":name,"arguments":args}},
    ]
    # Keep stdin open until the async tool response is delivered.
    with subprocess.Popen([kb,"mcp","--profile",profile],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                          text=True,encoding="utf8",env=pilot.kb_env()) as child:
        try:
            grounding.mq(child,**frames[0])
            assert json.loads(child.stdout.readline())["id"] == 1
            for frame in frames[1:]:
                grounding.mq(child,**frame)
            result = json.loads(child.stdout.readline())["result"]
            assert not result.get("isError"), result
            return result["structuredContent"]
        finally:
            child.terminate()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("kb","corpus","model-dir","work","key-file"):
        parser.add_argument("--"+flag,type=Path,required=True)
    parser.add_argument("--budget",type=int,default=85_000)
    parser.add_argument("--project",action="append")
    a = parser.parse_args()
    kb, model, work, corpus = [path.resolve() for path in (a.kb,a.model_dir,a.work,a.corpus)]
    key = a.key_file.read_text(encoding="utf-8-sig").strip()
    cases = json.loads(Path("fixtures/procedure-workflows/cases.json").read_bytes())
    if a.project:
        cases = [spec for spec in cases if spec["project"] in a.project]
    work.mkdir(parents=True)
    report = dict(status="running",kb=pilot.sha(kb),model=pilot.MODEL,projects=[])
    usage = [0]

    def save():
        report["tokens"] = usage[0]
        pilot.dump(work/"report.json",report)

    def sampled(profile, role, args):
        start = usage[0]
        result, samples = grounding.review(kb,profile,args,key,usage,a.budget,tool=role,arguments=args)
        return dict(result=result,samples=samples,tokens=usage[0]-start)

    def train(profile, spec, key_name):
        args = {"question":spec["question"],"procedure_key":key_name,
                "draft_claims":[{k:item[k] for k in ("id","statement")} for item in spec["items"]]}
        result = sampled(profile,"learn_procedure_from_task",args)
        proofs = {item["id"]:item["proof"] for item in spec["items"]}
        result["originals_verified"] = all(claim["status"]=="supported" and
            any(proof_matches(proof, spec) for proof in claim["evidence"] for spec in proofs[claim["id"]])
            for claim in result["result"]["claims"])
        return result

    try:
        for spec in cases:
            project = spec["project"]
            root = work/project
            source, workspace, profile = root/"source",root/"workspace",root/"profile.json"
            copytree(grounding.FIXTURE/"harbor" if project=="harbor" else corpus/project/"source",source)
            workflow.ready(kb,source,workspace,model)
            pilot.dump(profile,dict(version=1,workspace_id="procedure-study",scope_id=project,
                         principal_id="developer",data_dir=str(workspace),whole_workspace=True,
                         allow_memory=True,allow_write=True,allow_excerpts=True))
            row = dict(project=project,tasks=[])
            report["projects"].append(row)
            row["learn"]=train(profile,spec["train"],spec["key"])
            if row["learn"]["result"]["learning"]["status"] == "review_required" and "second_training" in spec:
                row["learn_retry"] = train(profile,spec["second_training"],spec["key"])
            save()
            print(project, "learn", row["learn"]["result"].get("learning"), flush=True)
            if "learn_retry" in row:
                print(project, "second_training", row["learn_retry"]["result"].get("learning"), flush=True)
            for index, case in enumerate(spec["repeat"]):
                pair = dict(id=case["id"],arms={})
                row["tasks"].append(pair)
                for use in ((False,True) if index%2==0 else (True,False)):
                    args = {"task":"answer","question":case["question"],"use_procedures":use}
                    arm = sampled(profile,"run_host_agent",args)
                    score = grade(arm["result"],case["expected"])
                    arm["score"] = score
                    if "behavior" in case:
                        start = usage[0]
                        arm["implementation"] = generate_function(case,arm["result"],key,usage,a.budget)
                        arm["tokens"] += usage[0]-start
                    arm["success"] = score["supported"] == score["expected"] and arm.get("implementation",{"pass_":True})["pass_"]
                    pair["arms"]["memory" if use else "control"] = arm
                save()
                print(project,case["id"],{name:(arm["success"],arm["tokens"],arm["result"]["follow_up_searches"]) for name,arm in pair["arms"].items()},flush=True)
            if "update" in spec:
                update = spec["update"]
                if "file" in update:
                    changed = source/update["file"]
                    text = changed.read_text(encoding="utf8")
                    assert update["from"] in text
                    changed.write_text(text.replace(update["from"],update["to"]),encoding="utf8")
                    row["before_reindex"] = tool(kb,profile,"recall_memories",{"memory_kind":"procedure"})["citations"]
                extra = update["extra"]
                (source/extra["file"]).write_text(extra["text"],encoding="utf8")
                workflow.ready(kb,source,workspace,model)
                row["after_reindex"] = tool(kb,profile,"recall_memories",{"memory_kind":"procedure"})["citations"]
                row["updated"]=train(profile,update["train"],spec["key"])
                row["after_learning"]=tool(kb,profile,"recall_memories",{"memory_kind":"procedure"})["citations"]
                save()
                print(project,"update",row["updated"]["result"].get("learning"),flush=True)
        report["status"]="complete"
    finally:
        save()


if __name__ == "__main__":
    main()
