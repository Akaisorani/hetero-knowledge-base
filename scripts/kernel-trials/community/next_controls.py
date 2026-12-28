"""Independent, handwritten second-round controls. No prompts or answers are executed.

    $env:PYTHONPATH=(Resolve-Path .local/kernel-full/deps).Path
    python -B scripts/kernel-trials/community/next_controls.py --output .local/next-controls.json
"""
from tempfile import TemporaryDirectory
from pathlib import Path
import os

import psycopg

from controls import ROOT, check, cluster, error, output_path, plan, rows, save_report, scalar, walk


def N1(db):
    db.execute("CREATE TABLE intake(ref text, units integer, memo text)")
    data = 'A1,,""\nB2,"",\nC3,0,"ok"\n'

    def load(options=""):
        db.execute("TRUNCATE intake")
        with db.cursor() as cur, cur.copy(f"COPY intake FROM STDIN WITH (FORMAT csv{options})") as copy:
            copy.write(data)
        return rows(db, "SELECT * FROM intake ORDER BY ref")

    try:
        load()
    except psycopg.errors.InvalidTextRepresentation as exc:
        state, context = exc.sqlstate, exc.diag.context
    else:
        raise AssertionError("quoted empty units should not parse")
    broad = load(", FORCE_NULL (units,memo)")
    fixed = load(", FORCE_NULL (units)")
    return check("line 2" in context and "units" in context and broad[0][2] is None
                 and fixed == [("A1", None, ""), ("B2", None, None), ("C3", 0, "ok")],
                 dict(before=state, context=context, both_columns=broad, units_only=fixed))


def N2(db):
    def project(fn, flags):
        return rows(db, f"""SELECT id, ({fn}(note,'box=([0-9]+)'{flags}))[1] AS code
            FROM (VALUES (41,'box=07 box=93'),(42,'hold'),(43,'box=12')) t(id,note)
            ORDER BY id, code""")

    a = project("regexp_matches", ",'g'")
    b = project("regexp_matches", "")
    c = project("regexp_match", "")
    return check(a == [(41, "07"), (41, "93"), (43, "12")] and b == [a[0], a[2]]
                 and c == [(41, "07"), (42, None), (43, "12")],
                 dict(global_set=a, first_set=b, scalar=c))


def N3(db):
    db.execute("CREATE TYPE job_phase AS ENUM ('queued','sent')")
    db.execute("CREATE TABLE outbox(phase text NOT NULL DEFAULT 'queued')")
    alter = "ALTER TABLE outbox ALTER COLUMN phase"
    convert = alter + " TYPE job_phase USING phase::job_phase"
    empty = error(db, convert, "42804")
    db.execute("INSERT INTO outbox VALUES('queued'),('sent'),('sent')")
    before = rows(db, "SELECT phase::job_phase::text FROM outbox ORDER BY 1")
    populated = error(db, convert, "42804")
    with db.transaction():
        db.execute(alter + " DROP DEFAULT")
        db.execute(convert)
        db.execute(alter + " SET DEFAULT 'queued'::job_phase")
    after = rows(db, "SELECT phase::text FROM outbox ORDER BY 1")
    inserted = rows(db, "INSERT INTO outbox DEFAULT VALUES RETURNING phase::text,pg_typeof(phase)::text")
    null = error(db, "INSERT INTO outbox VALUES(NULL)", "23502")
    return check(before == after == [("queued",), ("sent",), ("sent",)]
                 and inserted == [("queued", "job_phase")],
                 dict(empty=empty, populated=populated, cast=before, migrated=after,
                      default_insert=inserted, null_insert=null))


def N4(db):
    db.execute("CREATE TABLE stock(id int, parts jsonb NOT NULL)")
    db.execute("""INSERT INTO stock VALUES (1,'[8,3,2]'),(2,'[8,3,8]'),(3,'[3,8,2,8]'),(4,'[]')""")
    matches = """SELECT id FROM stock WHERE NOT EXISTS (
        SELECT value FROM jsonb_array_elements(%s::jsonb)
        EXCEPT ALL SELECT value FROM jsonb_array_elements(parts)) ORDER BY id"""
    before = rows(db, "SELECT id FROM stock WHERE parts @> '[8,8,3]' ORDER BY id")
    plain = db.execute(matches.replace("EXCEPT ALL", "EXCEPT"), ("[8,8,3]",)).fetchall()
    actual = {need: [i for i, in db.execute(matches, (need,))]
              for need in ("[8,8,3]", "[2,8,8]", "[8,8,8]", "[]")}
    return check(before == plain == [(1,), (2,), (3,)] and actual == {
        "[8,8,3]": [2, 3], "[2,8,8]": [3], "[8,8,8]": [], "[]": [1, 2, 3, 4]},
        dict(contains=before, except_distinct=plain, except_all=actual))


def N5(db):
    db.execute("CREATE TABLE stops(id int, district text, title text)")
    db.execute("INSERT INTO stops VALUES(7,'west','Central')")
    db.execute("CREATE VIEW stop_list AS SELECT id,title FROM stops")
    change = "CREATE OR REPLACE VIEW stop_list AS SELECT id,district,title FROM stops"
    alone = error(db, change, "42P16")
    db.execute("CREATE VIEW names AS SELECT title FROM stop_list")
    dependent = error(db, change, "42P16")
    db.execute("CREATE OR REPLACE VIEW stop_list AS SELECT id,title,district FROM stops")
    source = rows(db, "SELECT * FROM stop_list")
    names = rows(db, "SELECT * FROM names")
    export = rows(db, "SELECT id,district,title FROM stop_list")
    return check(source == [(7, "Central", "west")] and names == [("Central",)]
                 and export == [(7, "west", "Central")],
                 dict(alone=alone, dependent=dependent, extended=source, names=names, export=export))


def N6(db, collation, provider):
    if provider == "c":
        db.execute("""CREATE COLLATION "en-US.UTF8" (provider=libc, locale='en-US.UTF8')""")
    info = db.execute("""SELECT collprovider, collisdeterministic, collversion
        FROM pg_collation WHERE collname=%s""", (collation,)).fetchone()
    check(info and info[:2] == (provider, True), info)
    db.execute(f'CREATE TABLE catalogue(code text COLLATE "{collation}", payload text)')
    db.execute("""INSERT INTO catalogue SELECT 'PX'||lpad(i::text,4,'0'), i::text
                  FROM generate_series(0,9999) i""")
    db.execute("CREATE INDEX linguistic ON catalogue(code)")
    db.execute("ANALYZE catalogue")

    def inspect(predicate):
        root = plan(db, "SELECT payload FROM catalogue WHERE code " + predicate)
        return dict(rows=root["Actual Rows"], nodes=[n["Node Type"] for n in walk(root)],
                    indexes=[n["Index Name"] for n in walk(root) if "Index Name" in n],
                    conditions=[n["Index Cond"] for n in walk(root) if "Index Cond" in n])

    prefix = "LIKE 'PX837%'"
    lookup = "SELECT payload FROM catalogue WHERE code " + prefix + " ORDER BY payload"
    original = rows(db, lookup)
    eq = inspect("='PX8371'")
    before = inspect(prefix)
    with db.transaction():
        db.execute("SET LOCAL enable_seqscan=off")
        discouraged = inspect(prefix)
    db.execute("CREATE INDEX pattern ON catalogue(code text_pattern_ops)")
    after = inspect(prefix)
    suffix = inspect("LIKE '%837'")
    interval = inspect(">= 'PX837' AND code < 'PX838'")
    return check(eq["indexes"] == ["linguistic"] and not before["conditions"]
                 and not discouraged["conditions"] and after["indexes"] == ["pattern"]
                 and all(op in after["conditions"][0] for op in ("~>=~", "~<~"))
                 and not suffix["conditions"] and interval["indexes"] == ["linguistic"]
                 and original == rows(db, lookup) == [(str(i),) for i in range(8370, 8380)],
                 dict(postgresql=scalar(db, "SHOW server_version"), collation=collation,
                      provider=provider, deterministic=info[1], collversion=info[2], equality=eq,
                      before=before, seqscan_off=discouraged, after=after, suffix=suffix, range=interval))


def N7(db):
    db.execute("CREATE TABLE logs(id int, tags jsonb NOT NULL)")
    labels = '["north","south"]'
    db.execute("INSERT INTO logs VALUES(11,%s::jsonb),(12,to_jsonb(%s::text))", (labels, labels))
    inspect = "SELECT id,jsonb_typeof(tags) FROM logs ORDER BY id"
    types = rows(db, inspect)
    failure = error(db, "SELECT id,jsonb_array_elements_text(tags) FROM logs", "22023")
    casts = rows(db, """SELECT jsonb_typeof(tags::text::jsonb),jsonb_typeof((tags #>> '{}')::jsonb)
                        FROM logs WHERE id=12""")
    result = rows(db, """SELECT id,jsonb_array_elements_text(
        CASE WHEN jsonb_typeof(tags)='string' THEN (tags #>> '{}')::jsonb ELSE tags END) AS tag
        FROM logs ORDER BY id,tag""")
    new = scalar(db, """INSERT INTO logs VALUES(13,'["north","south"]'::jsonb)
                        RETURNING jsonb_typeof(tags)""")
    return check(types == [(11, "array"), (12, "string")] and casts == [("string", "array")]
                 and result == [(i, tag) for i in (11, 12) for tag in ("north", "south")]
                 and new == "array" and rows(db, inspect)[:2] == types,
                 dict(types=types, original=failure, text_vs_extracted=casts, normalized=result, new=new))


def N8(db):
    db.execute("CREATE TABLE batch(id bigserial PRIMARY KEY, note text DEFAULT 'ready')")
    db.execute("CREATE TABLE trial (LIKE batch INCLUDING ALL)")

    def insert(table):
        return db.execute(f"INSERT INTO {table} DEFAULT VALUES RETURNING id,note").fetchone()

    defaults = rows(db, """SELECT table_name,column_default FROM information_schema.columns
        WHERE table_name IN ('batch','trial') AND column_name='id' ORDER BY table_name""")
    before = [insert(t) for t in ("batch", "trial", "batch")]
    with db.transaction():
        db.execute("CREATE TABLE trial2 (LIKE batch INCLUDING ALL)")
        db.execute("ALTER TABLE trial2 ALTER COLUMN id DROP DEFAULT")
        db.execute("ALTER TABLE trial2 ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY")
    sequences = rows(db, """SELECT pg_get_serial_sequence('batch','id'),
                            pg_get_serial_sequence('trial2','id')""")
    after = [insert(t) for t in ("trial2", "batch", "trial2")]
    duplicate = error(db, "INSERT INTO trial2(id) VALUES(1)", "23505")
    return check(defaults[0][1] == defaults[1][1] and "batch_id_seq" in defaults[0][1]
                 and sequences == [("public.batch_id_seq", "public.trial2_id_seq")]
                 and before == [(i, "ready") for i in (1, 2, 3)]
                 and after == [(i, "ready") for i in (1, 4, 2)],
                 dict(defaults=defaults, batch_trial_batch=before, sequences=sequences,
                      trial2_batch_trial2=after, duplicate=duplicate))


def main():
    out = output_path(__doc__)
    for name in list(os.environ):
        if name.upper().startswith("PG"):
            del os.environ[name]
    cases = {}
    config = dict(autocommit=True, prepare_threshold=None, options="-c statement_timeout=15000")
    bindir = ROOT / ".local/hkb-pg184/install/bin"
    with TemporaryDirectory() as tmp, cluster(bindir, Path(tmp), connection=True) as params:
        with psycopg.connect(**params, **config) as db:
            version = scalar(db, "SHOW server_version")
            check(db.info.server_version == 170002, version)
            for case in (N1, N2, N3, N4, N5, N6, N7, N8):
                cases[case.__name__] = N6(db, "en-US.UTF8", "c") if case is N6 else case(db)
                print(case.__name__, "passed", flush=True)
    bindir = ROOT / ".tools/postgresql-17.12/pgsql/bin"
    with TemporaryDirectory() as tmp, cluster(bindir, Path(tmp), connection=True) as params:
        with psycopg.connect(**params, **config) as db:
            check(db.info.server_version == 170012, db.info.server_version)
            icu = N6(db, "en-x-icu", "i")
            print("N6 ICU passed", flush=True)
    report = dict(postgresql=version, passed=len(cases), cases=cases, supplemental_N6=icu, scope=[
        "手写机制及等价处理对照，未读取或执行答卷，不用于给任何一组计分。",
        "17.2 的 8 项中，7 项按题设环境验证。该构建无 ICU，N6 用 Windows libc en-US 替代。",
        "另建 17.12 临时实例补测 N6 的 en-x-icu，未在 17.2 下复现 ICU 组合。两次各用一万行样本，计划选择只对应样本。"
    ])
    save_report(out, report)


if __name__ == "__main__":
    main()
