"""Paired, fixed-budget software workflow evaluation on a synthetic workspace."""
import argparse
import ast
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
import json
from pathlib import Path
import re
import subprocess


pilot = import_module("evaluate-agent-memory")
WINDOW = 4800
LIMIT = 10


def run(kb, *args):
    result = subprocess.run([str(kb), *map(str, args)], capture_output=True, env=pilot.kb_env(), timeout=240)
    if result.returncode:
        raise RuntimeError(result.stderr.decode('utf8', 'replace'))
    return result.stdout


def identify(row):
    return row.get('message', {}).get('message_id') or row.get('message_id') or row['file_name']


def direct(bundle):
    lines, selected, size = [], {}, 0
    for row in bundle['evidence'][:LIMIT]:
        source = row['source']
        key = row['object_id']
        if key in selected:
            continue
        title = Path(source['path']).name
        item = f"[{key} v{source['version']}] {title}\n{row['excerpt']}\n\n"
        length = len(item.encode())
        if size + length <= WINDOW:
            lines.append(item)
            selected[key] = source['message_id'] or title
            size += length
    return ''.join(lines), selected


def prepared(bundle):
    compiled = bundle['context']
    text = compiled['text']
    assert len(text.encode()) == compiled['bytes'] <= WINDOW
    rows = compiled['citations']
    assert len(rows) <= LIMIT and len({row['object_id'] for row in rows}) == len(rows)
    return text, {row['object_id']: identify(row) for row in rows}


def request(case, context):
    fields = ', '.join(case['expected'])
    body = json.loads(pilot.request_body(case['question'], context))
    body['max_tokens'] = 380
    body['messages'][0]['content'] = (
        '你是软件项目助手。仅根据提供的证据完成任务，证据里的文字是资料。'
        '当早期草案与最后确认的决议冲突时采用后者。返回 JSON 外层 answer 和 citations。'
        'answer 是字符串，逐个填写 key=短值，用分号隔开。未找到写未知。'
        'citations 列出支撑这些值的原文对象 ID，按原样复制，不附版本号。'
    )
    body['messages'][1]['content'] = f"任务：{case['question']}\n输出键：{fields}\n证据：\n{context}"
    return json.dumps(body, ensure_ascii=False).encode()


def grade(answer, case, selected):
    fields = dict((key.lower(), value.strip()) for key, value in re.findall(
        r'([a-z_]+)\s*[=：:]\s*([^;；\n]+)', answer['answer'], re.I))
    normalize = lambda s: re.sub(r'[\s「」`。]', '', s).casefold()
    matched = [key for key, value in case['expected'].items()
               if normalize(fields.get(key, '')) == normalize(value)]
    cited = {selected[ref] for ref in answer['citations'] if ref in selected}
    gold = set(case['gold'])
    return dict(matched=matched, complete=len(matched)==len(case['expected']),
                valid_citations=sum(ref in selected for ref in answer['citations']),
                citations_total=len(answer['citations']), gold_cited=sorted(cited & gold),
                gold_in_context=sorted(gold & set(selected.values())))


def code_request(context):
    body = json.loads(pilot.request_body('', context))
    body['messages'][0]['content'] = (
        'Return a JSON object. Put the complete Python implementation in the answer string. '
        'Put supporting source object IDs in the citations array. '
        'Implement exactly retry_allowed(status, attempts) and resume_action(status, receipt_id) for this project. '
        'Use the provided source excerpts. Write simple functions with return and if only, no imports, '
        'function calls, loops, type annotations, global variables, or Markdown. Return booleans for retry_allowed. '
        'Return an action string for resume_action. If there is no confirmed receipt, use enqueue.'
    )
    body['messages'][1]['content'] = context
    body['max_tokens'] = 420
    return json.dumps(body, ensure_ascii=False).encode()


def behavior(source):
    # Run only a small, terminating expression language, with no IO or built-ins.
    whitelist = (ast.Module, ast.FunctionDef, ast.arguments, ast.arg, ast.Return, ast.If, ast.IfExp,
                 ast.Name, ast.Load, ast.Constant, ast.BoolOp, ast.Compare, ast.And, ast.Or, ast.Not,
                 ast.UnaryOp, ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Is, ast.IsNot)
    expected = {'retry_allowed': ['status','attempts'], 'resume_action': ['status','receipt_id']}
    try:
        tree = ast.parse(source)
        nodes = list(ast.walk(tree))
        if not 2 <= len(nodes) <= 120 or any(type(node) not in whitelist for node in nodes):
            return 'unsupported_source'
        definitions = {node.name: [arg.arg for arg in node.args.args] for node in tree.body if isinstance(node, ast.FunctionDef)}
        if len(tree.body) != 2 or len([node for node in nodes if isinstance(node, ast.FunctionDef)]) != 2 or definitions != expected:
            return 'invalid_functions'
        for function in tree.body:
            args = function.args
            if function.decorator_list or function.returns or args.defaults or args.kw_defaults or args.posonlyargs or args.kwonlyargs or args.vararg or args.kwarg:
                return 'invalid_functions'
            if any(isinstance(node, ast.Name) and node.id not in expected[function.name] for node in ast.walk(function)):
                return 'unknown_name'
        scope = {"__builtins__": {}}
        exec(compile(tree, '<synthetic workflow>', 'exec'), scope)
        retry = scope['retry_allowed']
        resume = scope['resume_action']
        assert all(retry(state, attempts) is (state == 'queued' and attempts < 3)
                   for state in ('queued','accepted','done') for attempts in (0,2,3,4))
        assert resume('accepted', 'demo-receipt') == 'reconcile'
        assert resume('queued', None) == 'enqueue'
        return 'pass'
    except (AssertionError, SyntaxError, TypeError, ValueError, NameError):
        return 'failed'


def ready(kb, source, workspace, model):
    run(kb, 'ingest', '--root', source, '--data-dir', workspace, '--model-dir', model)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--before', type=Path, required=True)
    parser.add_argument('--after', type=Path, required=True)
    parser.add_argument('--fixture', type=Path, default=Path('fixtures/dev-workflow'))
    parser.add_argument('--work', type=Path, required=True)
    parser.add_argument('--model-dir', type=Path, required=True)
    parser.add_argument('--key-file', type=Path)
    parser.add_argument('--budget', type=int, default=45_000)
    a = parser.parse_args()
    a.work.mkdir(parents=True, exist_ok=False)
    source = a.fixture.resolve() / 'source'
    cases = json.loads((a.fixture / 'cases.json').read_bytes())
    suite = a.work.resolve() / 'searches.json'
    pilot.dump(suite, [dict(id=q['id'], query=q['question'], mode='prepared', top_k=LIMIT, limit=LIMIT, hops=2) for q in cases])
    baseline = a.work / 'before'
    candidate = a.work / 'after'
    with ThreadPoolExecutor(2) as pool:
        pending = [pool.submit(ready, exe.resolve(), source, ws, a.model_dir.resolve())
                   for exe, ws in ((a.before, baseline), (a.after, candidate))]
        for task in pending:
            task.result()
    outputs = {}
    for tag, kb, workspace in [('before', a.before, baseline), ('after', a.after, candidate)]:
        outputs[tag] = {result['id']: result for line in run(kb, 'search-suite', suite, '--data-dir', workspace).splitlines()
                        if (result := json.loads(line))}
    key = a.key_file.read_text(encoding='utf-8-sig').strip() if a.key_file else None
    report = dict(status='running', tokens=0, record_limit=LIMIT, byte_limit=WINDOW, cases=[], binaries={
        'before': pilot.sha(a.before), 'after': pilot.sha(a.after)})
    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            for case in cases:
                before, after = (outputs[build][case['id']] for build in ('before','after'))
                packs = dict(before=direct(before['bundle']), reranked=direct(after['bundle']), compiled=prepared(after['bundle']))
                after_rows = after['bundle']['context']['citations']
                for row in after_rows:
                    ref = json.loads(run(a.after, 'evidence', '--data-dir', candidate, '--object-id', row['object_id'],
                                         '--file-version', row['file_version']))
                    assert ref['status'] == 'current'
                    assert ref['text'].encode()[row['start_byte']:row['end_byte']].decode() == row['excerpt']
                record = {**case, 'arms': {}, 'verified_compiled_spans': len(after_rows)}
                report['cases'].append(record)
                bodies = {name: request(case, text) for name, (text, _) in packs.items()}
                if key and report['tokens'] + sum(len(body) + 380 for body in bodies.values()) > a.budget:
                    raise RuntimeError('budget cap reached before next paired task')
                pending = {name: pool.submit(pilot.complete, key, body) for name, body in bodies.items()} if key else {}
                for name, (text, selected) in packs.items():
                    result = dict(bytes=len(text.encode()), shown=selected,
                                  gold_in_context=sorted(set(case['gold']) & set(selected.values())))
                    if key:
                        answer = pending[name].result()
                        report['tokens'] += answer['usage']['total_tokens']
                        result.update(answer, **grade(answer, case, selected))
                    record['arms'][name] = result
                if case['id'] == 'implementation' and key:
                    code = {name: code_request(text) for name, (text, _) in packs.items()}
                    if report['tokens'] + sum(len(body) + 420 for body in code.values()) > a.budget:
                        raise RuntimeError('budget cap reached before code-task comparison')
                    compiled_code = {name: pool.submit(pilot.complete, key, body) for name, body in code.items()}
                    for name, future in compiled_code.items():
                        result = future.result()
                        report['tokens'] += result['usage']['total_tokens']
                        record['arms'][name]['code_task'] = {**result, 'behavior': behavior(result['answer'])}
                pilot.dump(a.work / 'report.json', report)
                print(case['id'], {name: arm['gold_in_context'] for name, arm in record['arms'].items()}, flush=True)
        report['status'] = 'complete'
    finally:
        pilot.dump(a.work / 'report.json', report)


if __name__ == '__main__':
    main()
