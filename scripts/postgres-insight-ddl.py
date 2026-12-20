"""Print opt-in PG 17 DDL. Never connects to a live database.
Administrator must review permissions, workload, locks and the transaction isolation level.
"""

import argparse
import re


def generate(schema, table, name, dimension, period, measure):
    for s in [schema, table, name, dimension, period, measure]:
        if not re.fullmatch("[a-z_][a-z_0-9]{0,39}", s):
            raise ValueError("Use simple lower-case identifiers up to 40 bytes")
    if (
        len({dimension, period, measure, "kb_samples", "kb_valid", "kb_low", "kb_high"})
        != 7
    ):
        raise ValueError("Column names must be distinct")
    base = f'"{schema}"."{table}"'
    target = f'"{schema}"."{name}"'
    d, t, m = [f'"{k}"' for k in (dimension, period, measure)]
    keys = f"{d},{t}"
    aggregates = f"count(*),count({m}),min({m}),max({m}),sum({m})::bigint"
    # Avoid lost updates with a per-rollup lock. Fresh snapshots are required
    # after waiting. Only intended for moderate writes on non-partitioned tables.
    print(f"""BEGIN;
LOCK TABLE {base} IN SHARE ROW EXCLUSIVE MODE;
DO $guard$
BEGIN
 IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_class WHERE oid='{base}'::regclass
       AND relkind='r' AND NOT relrowsecurity AND NOT relispartition)
    OR EXISTS (SELECT 1 FROM pg_catalog.pg_inherits WHERE inhparent='{base}'::regclass OR inhrelid='{base}'::regclass)
    OR (SELECT count(*) FROM pg_catalog.pg_attribute WHERE attrelid='{base}'::regclass
       AND NOT attisdropped AND attname IN ('{dimension}','{period}','{measure}')
       AND atttypid IN ('int2'::regtype,'int4'::regtype,'int8'::regtype)) <> 3 THEN
   RAISE EXCEPTION 'Rollup requires a plain integer source without inheritance, partitioning or row security';
 END IF;
END $guard$;
CREATE INDEX "{name}_source_keys" ON {base} ({keys});
CREATE TABLE {target} ({d} bigint,{t} bigint,kb_samples bigint NOT NULL,kb_valid bigint NOT NULL,
    kb_low bigint,kb_high bigint,{m} bigint,PRIMARY KEY ({keys}));
INSERT INTO {target}
SELECT {keys},{aggregates} FROM {base}
WHERE {d} IS NOT NULL AND {t} IS NOT NULL GROUP BY {keys};""")
    for event, refs in [
        ("insert", ["new"]),
        ("delete", ["old"]),
        ("update", ["old", "new"]),
        ("truncate", []),
    ]:
        fn = f'"{schema}"."{name}_maintain_{event}"'
        reference = " ".join(f"{k.upper()} TABLE AS {k}_rows" for k in refs)
        affected = " UNION ".join(
            f"SELECT DISTINCT {keys} FROM {k}_rows WHERE {d} IS NOT NULL AND {t} IS NOT NULL"
            for k in refs
        )
        maintenance = f"DELETE FROM {target};"
        if refs:
            maintenance = f"""DELETE FROM {target} r USING ({affected}) a
 WHERE r.{d}=a.{d} AND r.{t}=a.{t};
 INSERT INTO {target}
 SELECT {keys},{aggregates} FROM {base} b JOIN ({affected}) a USING ({keys}) GROUP BY {keys};"""
        print(f"""CREATE FUNCTION {fn}() RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER
SET search_path=pg_catalog AS $$
BEGIN
 IF EXISTS (SELECT 1 FROM pg_catalog.pg_class WHERE oid=TG_RELID AND relrowsecurity) THEN
   RAISE EXCEPTION 'Disable this rollup before enabling row security';
 END IF;
 IF current_setting('transaction_isolation') <> 'read committed' THEN
   RAISE EXCEPTION 'Rollup maintenance requires READ COMMITTED';
 END IF;
 LOCK TABLE {target} IN SHARE ROW EXCLUSIVE MODE;
 {maintenance}
 RETURN NULL;
END $$;
CREATE TRIGGER "{name}_on_{event}" AFTER {event.upper()} ON {base}
 {("REFERENCING " + reference) if refs else ""} FOR EACH STATEMENT EXECUTE FUNCTION {fn}();""")
    print("COMMIT;")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for k in ("schema", "table", "name", "dimension", "period", "measure"):
        p.add_argument(k)
    generate(**vars(p.parse_args()))
