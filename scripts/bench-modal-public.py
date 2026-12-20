"""Local adaptations. See docs/modal-public-validation.md for inputs and limitations."""

import argparse
import collections
import json
import os
import sqlite3
import statistics
import subprocess
import time
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("lab", type=Path)
parser.add_argument("--kb", type=Path, default=Path("target/debug/kb.exe"))
parser.add_argument("--before", type=Path, default=Path("target/debug/kb-before14.exe"))
parser.add_argument(
    "--model", type=Path, default=Path(".local/models/multilingual-e5-small")
)
parser.add_argument("--key-file", type=Path)
parser.add_argument(
    "action", choices=["prepare", "graph", "tpc", "bird", "hybrid", "memory", "mixed"]
)
args = parser.parse_args()
root = args.lab.resolve()
kb = args.kb.resolve()
old = args.before.resolve()
graph = root / "snb"
manifest = root / "public.json"
env = dict(
    os.environ,
    KB_ENGINE_MANIFESTS=json.dumps([str(manifest)] if manifest.exists() else []),
)


def call(exe, *words, overrides=None):
    c = subprocess.run(
        [str(exe), *map(str, words)],
        env=dict(env, **(overrides or {})),
        capture_output=True,
        timeout=150,
    )
    if c.returncode:
        raise RuntimeError(c.stderr.decode("utf8", "replace")[:350])
    return json.loads(c.stdout)


def graph_case():
    pairs = [
        line.split("|")[:2]
        for line in (root / "knows.csv").read_text().splitlines()[1:]
    ]
    keys = {s: i + 1 for i, s in enumerate(sorted({v for p in pairs for v in p}))}
    neighbours = collections.defaultdict(set)
    for a, b in pairs:
        neighbours[keys[a]].add(keys[b])
        neighbours[keys[b]].add(keys[a])
    if not graph.exists():
        path = root / "edges.csv"
        path.write_text(
            "".join(f"{a},{b}\n" for a, adj in neighbours.items() for b in sorted(adj))
        )
        call(
            kb,
            "fraud-init",
            "--users",
            max(256, len(keys)),
            "--fraud-dir",
            graph,
            "--edges",
            path,
        )
    print("SNB", len(keys), len(pairs))
    for hops in (1, 2, 3):
        sql = f"""SELECT d.user_id, COUNT(*) AS n,SUM(g.hops) AS total
        FROM fraud.user_behavior d CROSS JOIN LATERAL GRAPH_TABLE (fraud.social
          MATCH p = ANY SHORTEST (a:Person)-[:Knows]->{{1,{hops}}}(n:Person) WHERE a.id=d.user_id
          COLUMNS (n.id AS dst,PATH_LENGTH(p) AS hops)) AS g
          WHERE d.user_id<=224 GROUP BY d.user_id ORDER BY d.user_id"""
        expected = []
        for seed in range(1, 225):
            seen = layer = {seed}
            total = 0
            for i in range(1, hops + 1):
                layer = set().union(*(neighbours[n] for n in layer)) - seen
                seen = seen | layer
                total += i * len(layer)
            if total:
                expected.append(dict(user_id=seed, n=len(seen) - 1, total=total))
        for engine in (old, kb):
            opts = ["sql", "--query", sql, "--fraud-dir", graph, "--timeout-ms", 90000]
            r = call(engine, *opts, "--mode", "analyzed")
            assert r["rows"] == expected, (r["rows"][:1], expected[:1])
            b = call(engine, *opts, "--mode", "benchmark", "--repeats", 5)
            print(
                "SNB",
                hops,
                engine.name,
                len(expected),
                round(statistics.median(x["elapsed_ms"] for x in b["trials"][1:]), 2),
                r["multimodal"]["graph"]["native_calls"],
                flush=True,
            )


if args.action == "graph":
    graph_case()


def bird_questions():
    return [
        i
        for i in json.loads((root / "bird-old.json").read_text(encoding="utf8"))
        if i["question_id"] in (1361, 1362, 1378, 1380, 1409, 945, 977)
    ]


def prepare():
    import duckdb
    import psycopg

    # Use a new schema so accidental repeats cannot overwrite existing data.
    with psycopg.connect(os.environ["KB_TEST_POSTGRES_DSN"]) as pg:
        assert pg.info.host == "127.0.0.1" and pg.info.user == "kbtest"
        pg.execute("CREATE SCHEMA modal14")
        tables = []

        def transfer(name, cols, rows, group=None):
            table = "modal14." + name
            pg.execute(
                "CREATE TABLE "
                + table
                + "("
                + ",".join(k + " BIGINT" for k in cols)
                + ")"
            )
            with pg.cursor().copy("COPY " + table + " FROM STDIN") as cp:
                for row in rows:
                    cp.write_row(row)
            pg.execute("ANALYZE " + table)
            n = pg.execute("SELECT count(*) FROM " + table).fetchone()[0]
            t = dict(name=name, schema="modal14", table=name, columns=cols)
            if group:
                distinct = pg.execute(
                    "SELECT count(distinct " + group + ") FROM " + table
                ).fetchone()[0]
                t["optimizer"] = dict(
                    rows=n,
                    scan_us=int(n * 0.06),
                    rtt_us=5000,
                    bandwidth_mib_s=80,
                    max_bind_keys=1024,
                    keys={group: dict(distinct=distinct, allow_bind=False)},
                )
            tables.append(t)
            print(name, n, flush=True)

        for gen, query in [
            (
                "tpch",
                "select l_suppkey,cast(l_extendedprice*100 as bigint),cast(l_quantity as bigint) from lineitem",
            ),
            (
                "tpcds",
                "select ss_item_sk,cast(ss_ext_sales_price*100 as bigint),ss_quantity from store_sales",
            ),
        ]:
            conn = duckdb.connect()
            conn.execute("SET threads=3")
            conn.execute("LOAD " + gen)
            conn.execute(
                "CALL " + ("dbgen" if gen == "tpch" else "dsdgen") + "(sf=0.2)"
            )
            stream = conn.execute(query)
            transfer(
                gen,
                ["owner", "amount", "qty"],
                (
                    row
                    for batch in iter(lambda: stream.fetchmany(5000), [])
                    for row in batch
                ),
                "owner",
            )
            conn.close()
        for name, cols, query, db in [
            (
                "expense",
                "cost_cents pizza date_id",
                "select round(cost*100), expense_description='Pizza',cast(replace(expense_date,'-','') as int) from expense",
                "student_club",
            ),
            (
                "budget",
                "spent_cents food",
                "select round(spent*100), category='Food' from budget",
                "student_club",
            ),
            (
                "zip_code",
                "city_present orange virginia",
                "select city is not null,county='Orange County',state='Virginia' from zip_code",
                "student_club",
            ),
            (
                "circuits",
                "circuit_id adelaide australia",
                "select circuitId,location='Adelaide',country='Australia' from circuits",
                "formula_1",
            ),
            (
                "results",
                "timed status_id race_id",
                "select time is not null,statusId,raceId from results",
                "formula_1",
            ),
        ]:
            src = sqlite3.connect(
                (root / (db + ".sqlite")).as_uri() + "?mode=ro", uri=True
            )
            transfer(
                name,
                cols.split(),
                (
                    [None if x is None else int(x) for x in row]
                    for row in src.execute(query)
                ),
            )
            src.close()
    manifest.write_text(
        json.dumps(
            dict(
                version=1,
                connections=[
                    dict(
                        name="bench",
                        driver="postgresql",
                        dsn_env="KB_TEST_POSTGRES_DSN",
                        enabled=True,
                        tables=tables,
                    )
                ],
            )
        ),
        encoding="utf8",
    )


def tpc():
    for table in ["tpch", "tpcds"]:
        for dist in [1, 5]:
            q = f"""SELECT d.foreign_spend AS band, SUM(s.amount) AS revenue, MAX(s.qty) AS peak FROM
                 fraud.user_behavior d JOIN bench.{table} s ON d.user_id=s.owner
                 WHERE d.user_id%{dist}=0 GROUP BY d.foreign_spend ORDER BY band"""
            expected = None
            for exe in [old, kb]:
                opts = [
                    "sql",
                    "--query",
                    q,
                    "--fraud-dir",
                    graph,
                    "--timeout-ms",
                    120000,
                ]
                r = call(exe, *opts, "--mode", "benchmark", "--repeats", 3)
                if exe == kb:
                    scored = call(exe, *opts, "--mode", "costed")
                    assert (
                        scored["rows"] == call(old, *opts, "--mode", "analyzed")["rows"]
                    )
                    assert (
                        scored["optimization"]["global"]["boundary_bytes"]
                        < scored["optimization"]["native_only"]["boundary_bytes"]
                    )
                if expected is None:
                    expected = r["multiset_sha256"]
                assert expected == r["multiset_sha256"] and r["trials"][0]["rows"] > 0
                c = r["trials"][0]["cumulative_operators"]["relational"]
                print(
                    table,
                    dist,
                    exe.name,
                    c["output_rows"],
                    round(
                        statistics.median(t["elapsed_ms"] for t in r["trials"][1:]), 2
                    ),
                    flush=True,
                )


if args.action == "prepare":
    prepare()
if args.action == "tpc":
    tpc()


def bird():
    if not args.key_file:
        raise ValueError("explicit opt-in via --key-file required")
    notes = (
        " Integer projection. All money columns store cents, return dollars. "
        "Date IDs use YYYYMMDD. pizza, food, city_present, orange, virginia, adelaide, australia, timed are 0/1 flags. "
        "orange means Orange County. Count one row per matching ZIP when counting cities. "
        "Disqualified finishers require status_id 2 and a recorded time, with race bounds exclusive. Return a single number."
    )
    for exe in [old, kb]:
        path = root / (exe.stem + "-bird.jsonl")
        done = (
            {x["id"] for x in map(json.loads, path.read_text().splitlines())}
            if path.exists()
            else set()
        )
        for item in bird_questions():
            qid = item["question_id"]
            if qid in done:
                continue
            src = sqlite3.connect(
                (root / (item["db_id"] + ".sqlite")).as_uri() + "?mode=ro", uri=True
            )
            gold = src.execute(item["SQL"]).fetchone()[0]
            src.close()
            r = dict(id=qid, correct=False)
            start = time.perf_counter()
            try:
                reply = call(
                    exe,
                    "ask",
                    "--data-dir",
                    root / "bird-empty",
                    "--question",
                    item["question"] + notes,
                    "--api-url",
                    "https://api.deepseek.com",
                    "--model",
                    "deepseek-flash",
                    "--protocol",
                    "chat_completions",
                    "--key-file",
                    args.key_file,
                    "--timeout-ms",
                    70000,
                )
                r.update(sql=reply.get("sql"), attempts=reply["attempts"])
                (row,) = reply["result"]["rows"]
                (value,) = row.values()
                r.update(correct=abs(float(value) - gold) < 0.00001, result=value)
            except Exception as e:
                r["failure"] = type(e).__name__
            r["seconds"] = round(time.perf_counter() - start, 2)
            print(exe.name, qid, gold, r.get("result"), r["correct"], flush=True)
            with path.open("a", encoding="utf8") as f:
                f.write(json.dumps(r) + "\n")


if args.action == "bird":
    bird()


def materialize():
    import re

    def norm(t):
        return " ".join(re.findall(r"\w+", t.lower()))

    queries = json.loads((root / "hybrid.json").read_text(encoding="utf8"))[:32]
    corpus = root / "pages"
    corpus.mkdir(exist_ok=True)
    labels = {}
    for idx, item in enumerate(queries):
        t = json.loads((root / f"tables_tok{idx}.json").read_text(encoding="utf8"))
        refs = json.loads((root / f"request_tok{idx}.json").read_text(encoding="utf8"))
        for n, row in enumerate(t["data"]):
            cells = " | ".join(f"{h[0]} = {v[0]}" for h, v in zip(t["header"], row))
            head = f"{t['title']} | {cells}"
            links = list(
                dict.fromkeys(url for cell in row for url in cell[1] if url in refs)
            )
            # All rows get the same treatment. Labels are computed only after rendering.
            content = head + "\n\n" + "\n\n".join(refs[k][:750] for k in links[:4])
            filename = f"t{idx:02d}-r{n:03d}.txt"
            (corpus / filename).write_text(content, encoding="utf8")
            pattern = " " + norm(item["answer-text"]) + " "
            labels[filename] = dict(
                row=pattern in " " + norm(head) + " ",
                linked=pattern in " " + norm(content) + " ",
            )
    (root / "labels.json").write_text(json.dumps(labels))
    if not (root / "pages-index").exists():
        report = call(
            kb,
            "ingest",
            "--root",
            corpus,
            "--extensions",
            "txt",
            "--model-dir",
            args.model,
            "--data-dir",
            root / "pages-index",
        )
        print(report["objects"], report["scan"]["added"])


if args.action == "hybrid":
    materialize()


def memory():
    import re
    import shutil
    import tempfile
    from contextlib import contextmanager

    queries = json.loads((root / "hybrid.json").read_text(encoding="utf8"))[:32]

    def norm(t):
        return " " + " ".join(re.findall(r"\w+", t.lower())) + " "

    @contextmanager
    def session(exe):
        with subprocess.Popen(
            [exe, "__desktop-read"],
            stdin=-1,
            stdout=-1,
            env=dict(env, KB_ENGINE_MANIFESTS="[]"),
        ) as p:

            def rpc(*args):
                p.stdin.write((json.dumps(args) + "\n").encode())
                p.stdin.flush()
                r = json.loads(p.stdout.readline())
                if "error" in r:
                    raise ValueError(r["error"])
                return r["ok"]

            try:
                yield rpc
            finally:
                p.stdin.close()

    with tempfile.TemporaryDirectory(dir=root) as scratch:
        index = str(Path(scratch) / "index")
        shutil.copytree(
            root / "pages-index",
            index,
            ignore=shutil.ignore_patterns("retrieval-feedback.sqlite3*"),
        )
        with session(kb) as rpc:
            docs = rpc(
                "sql",
                "--query",
                "SELECT object_id,file_version,filename,excerpt FROM knowledge.current_objects ORDER BY filename,start_line",
                "--data-dir",
                index,
                "--mode",
                "analyzed",
                "--timeout-ms",
                "90000",
            )["rows"]
        gold = [
            {
                d["object_id"]: d
                for d in docs
                if Path(d["filename"]).name.startswith(f"t{i:02d}-")
                and norm(q["answer-text"]) in norm(d["excerpt"][:700])
            }
            for i, q in enumerate(queries)
        ]
        with session(kb) as rpc:
            raw = scoped = 0
            times = []
            # Test the public table_id prior separately without feeding any labels to SQL.
            for i, item in enumerate(queries):
                start = time.perf_counter()
                sql = """SELECT o.object_id, o.filename, v.rank FROM VECTOR_TABLE(knowledge.chunks QUERY TEXT ($1) TOP 60) AS v
                  JOIN knowledge.current_objects o ON o.object_id=v.object_id ORDER BY v.rank LIMIT 60"""
                candidates = rpc(
                    "sql",
                    "--query",
                    sql,
                    "--data-dir",
                    index,
                    "--params",
                    json.dumps([item["question"]]),
                    "--mode",
                    "analyzed",
                    "--timeout-ms",
                    "90000",
                )["rows"]
                times.append(time.perf_counter() - start)
                raw += int(any(d["object_id"] in gold[i] for d in candidates[:3]))
                within = [
                    d for d in candidates if d["filename"].startswith(f"t{i:02d}-")
                ]
                scoped += int(any(d["object_id"] in gold[i] for d in within[:3]))
            print(
                "Top3 vector vs table restricted",
                raw,
                scoped,
                "median ms",
                round(statistics.median(times) * 1000, 1),
                flush=True,
            )
        print(
            "indexed",
            len(docs),
            "questions with marker",
            sum(map(bool, gold)),
            flush=True,
        )

        def run(exe, label):
            results = []
            times = []
            with session(exe) as rpc:
                for i, item in enumerate(queries):
                    q = "Could you tell me " + item["question"]
                    start = time.perf_counter()
                    rows = rpc(
                        "search",
                        q,
                        "--data-dir",
                        index,
                        "--top-k",
                        "3",
                        "--retrieval-mode",
                        "hybrid",
                        "--hops",
                        "0",
                    )["evidence"][:3]
                    times.append(time.perf_counter() - start)
                    results.append([r["object_id"] for r in rows])
            ok = {i for i, r in enumerate(results) if set(r).intersection(gold[i])}
            print(
                label,
                len(ok),
                "of",
                len(results),
                "median ms",
                round(statistics.median(times) * 1000, 1),
                flush=True,
            )
            return results, ok

        first, hit = run(kb, "cold feedback")
        for vote in range(2):
            for i, possible in enumerate(gold):
                if i in hit or not possible:
                    continue
                doc = next(iter(possible.values()))
                body = dict(
                    action="feedback",
                    workspace=index,
                    query=queries[i]["question"],
                    task_id=f"review-{i}-{vote}",
                    object_id=doc["object_id"],
                    file_version=doc["file_version"],
                    outcome="missed",
                    reason="missing",
                )
                out = subprocess.run(
                    [kb, "__library-action"],
                    input=json.dumps(body).encode(),
                    env=env,
                    capture_output=True,
                    check=True,
                )
                assert json.loads(out.stdout)["accepted"]
            if not vote:
                _, one = run(kb, "one review")
                assert hit == one
        _, legacy = run(old, "two reviews, old binary")
        last, after = run(kb, "two reviews, new binary")
        print(
            "lost",
            sorted(hit - after),
            "gained",
            sorted(after - hit),
            "top1 changed",
            sum(a[:1] != b[:1] for a, b in zip(first, last)),
        )
        assert hit <= after and after - legacy


if args.action == "memory":
    memory()


def mixed():
    if not args.key_file:
        raise ValueError("explicit opt-in via --key-file required")
    fixture = Path("fixtures/federation")
    library = root / "campaign-index"
    if not library.is_dir():
        raise ValueError("Provide isolated campaign-index with the synthetic fixture")
    cases = [
        (
            "graph",
            "取 fraud.user_behavior 中 user_id 从 1 到 50 的用户作为起点，沿 fraud.social 的 Knows 出边找一到三跳可达的其他用户。按起点和终点去重保留最短路径。按起点分组，依次返回起点ID、不同终点数、最短跳数之和。排除无邻居的起点，按起点升序取前 50 行。",
            """SELECT d.user_id,COUNT(*) AS n,SUM(g.hops) AS total
        FROM fraud.user_behavior d CROSS JOIN LATERAL GRAPH_TABLE (fraud.social
          MATCH p = ANY SHORTEST (a:Person)-[:Knows]->{1,3}(n:Person) WHERE a.id=d.user_id
          COLUMNS (n.id AS dst,PATH_LENGTH(p) AS hops)) AS g
        WHERE d.user_id<=50 GROUP BY d.user_id ORDER BY d.user_id LIMIT 50""",
            [],
        ),
        (
            "join",
            "取 fraud.user_behavior 中 user_id 可被5整除的用户，按 user_id 和 bench.tpch.owner 内连接，以 foreign_spend 分组。依次返回 foreign_spend、amount 总和、qty 最大值。按 foreign_spend 升序，全表汇总。",
            "SELECT d.foreign_spend AS band,SUM(s.amount) AS revenue,MAX(s.qty) AS peak FROM fraud.user_behavior d JOIN bench.tpch s ON d.user_id=s.owner WHERE d.user_id%5=0 GROUP BY d.foreign_spend ORDER BY band",
            [],
        ),
        (
            "vector",
            "只在向量检索候选中排名。以“哪个地区12月销售额异常上升？”向量检索前5个片段，按 object_id 连接 knowledge.current_objects，以文件名 region_id-数字.md 对应 remote.sales.region_id。按地区分别统计第11月和第12月的 amount 总额，限两个连续月份都有值。取12月比11月增长金额最大的正增长地区，增长金额并列取向量排名最前者。仅依次返回地区编号、12月总金额、增长金额、object_id、file_version。",
            (fixture / "verified-insight.sql").read_text(encoding="utf8"),
            ["哪个地区12月销售额异常上升？"],
        ),
    ]

    def rows(result):
        return [[row[k] for k in result["columns"]] for row in result["rows"]]

    for name, question, reference, params in cases:
        overrides = dict(
            KB_ENGINE_MANIFESTS=json.dumps(
                [
                    str(
                        (fixture / "campaign.json").resolve()
                        if name == "vector"
                        else manifest
                    )
                ]
            )
        )
        opts = ["--data-dir", library] + (
            ["--fraud-dir", graph] if name != "vector" else []
        )
        oracle = rows(
            call(
                kb,
                "sql",
                *opts,
                "--query",
                reference,
                "--params",
                json.dumps(params),
                "--mode",
                "analyzed",
                "--timeout-ms",
                90000,
                overrides=overrides,
            )
        )
        if name == "vector":
            oracle = [oracle[0][:3] + oracle[0][4:6]]
        assert oracle
        for exe in [old, kb]:
            path = root / (exe.stem + "-" + name + ".json")
            if not path.exists():
                try:
                    r = call(
                        exe,
                        "ask",
                        *opts,
                        "--question",
                        question,
                        "--api-url",
                        "https://api.deepseek.com",
                        "--model",
                        "deepseek-flash",
                        "--protocol",
                        "chat_completions",
                        "--key-file",
                        args.key_file,
                        "--timeout-ms",
                        70000,
                        overrides=overrides,
                    )
                    result = rows(r["result"])
                    if name == "vector" and result == oracle:
                        proof = call(
                            kb,
                            "evidence",
                            "--data-dir",
                            library,
                            "--object-id",
                            result[0][-2],
                            "--file-version",
                            result[0][-1],
                        )
                        assert (
                            proof["status"] == "current"
                            and "212880000" in proof["text"]
                        )
                    score = dict(
                        correct=oracle == result,
                        sql=r["sql"],
                        tries=r["attempts"],
                        ms=r["elapsed_ms"],
                        warning=r.get("strategy_warning"),
                        sample=result[:1],
                        expected=oracle[:1],
                        cost=r.get("optimization"),
                    )
                except RuntimeError as e:
                    score = dict(correct=False, error=str(e)[:190])
                path.write_text(json.dumps(score), encoding="utf8")
            score = json.loads(path.read_text(encoding="utf8"))
            print(
                name,
                exe.name,
                score["correct"],
                score.get("tries"),
                score.get("warning"),
                score.get("error"),
                flush=True,
            )


if args.action == "mixed":
    mixed()
