use std::{
    collections::{BTreeMap, BTreeSet, VecDeque},
    fs,
    path::PathBuf,
    sync::{Mutex, atomic::AtomicUsize},
};

use anyhow::{Context, ensure};
use arrow_array::Int64Array;
use arrow_schema::{DataType, Field, Schema};
use datafusion::datasource::MemTable;
use futures::stream;
use lbug::{LogicalType, Value};
use rusqlite::{Connection, OpenFlags, params};

use super::*;

const MARKER: &str = "kb-synthetic-fraud-v1";
const MAX_PAIRS: usize = 1_000_000;
const MAX_GRAPH_ROWS: usize = 100_000;
const SCORE_CACHE_SIZE: usize = 4_096;
const SQL: &str = include_str!("../../../../fixtures/fraud/fraud.sql");
const SAMPLE_SOURCE: &str = "fraud_neighbors(70, 2, 256)";
const SOURCE_SQL: &str = "SELECT user_id, behavior_score FROM user_behavior
    WHERE user_id > ?1 AND behavior_score >= ?2 ORDER BY user_id LIMIT ?3";

#[derive(Debug, Default)]
pub(super) struct Counters {
    candidate_batches: AtomicUsize,
    candidates: AtomicUsize,
    graph_calls: AtomicUsize,
    graph_rows: AtomicUsize,
    pairs: AtomicUsize,
    sqlite_calls: AtomicUsize,
    lookup_ids: AtomicUsize,
    max_pairs: AtomicUsize,
    max_lookup_ids: AtomicUsize,
}
#[derive(Debug, Serialize)]
pub struct Stats {
    candidate_batches: usize,
    candidates: usize,
    graph_calls: usize,
    graph_rows: usize,
    root_neighbor_pairs: usize,
    sqlite_lookup_calls: usize,
    sqlite_lookup_ids: usize,
    max_pairs_per_batch: usize,
    max_lookup_ids_per_batch: usize,
}
impl Counters {
    pub(super) fn snapshot(&self) -> Stats {
        let load = |c: &AtomicUsize| c.load(Ordering::Relaxed);
        Stats {
            candidate_batches: load(&self.candidate_batches),
            candidates: load(&self.candidates),
            graph_calls: load(&self.graph_calls),
            graph_rows: load(&self.graph_rows),
            root_neighbor_pairs: load(&self.pairs),
            sqlite_lookup_calls: load(&self.sqlite_calls),
            sqlite_lookup_ids: load(&self.lookup_ids),
            max_pairs_per_batch: load(&self.max_pairs),
            max_lookup_ids_per_batch: load(&self.max_lookup_ids),
        }
    }
}

pub fn init_fraud(path: &Path, users: usize) -> Result<()> {
    init_edges(path, users, None)
}

/// Offline test fixture. IDs are dense 1-based keys, with synthetic behavior.
pub fn init_edges(path: &Path, users: usize, edges: Option<&Path>) -> Result<()> {
    ensure!(
        (256..=50_000).contains(&users),
        "synthetic users must be 256..50000"
    );
    fs::create_dir(path).context("create a new fraud dataset directory (must not exist)")?;
    let mut conn = Connection::open(path.join("behavior.db"))?;
    conn.execute_batch(
        "CREATE TABLE user_behavior (
        user_id INTEGER PRIMARY KEY, failed_attempts INTEGER NOT NULL,
        foreign_spend INTEGER NOT NULL, behavior_score INTEGER NOT NULL
    )",
    )?;
    let tx = conn.transaction()?;
    {
        let mut row = tx.prepare("INSERT INTO user_behavior VALUES (?1,?2,?3,?4)")?;
        for index in 0..users {
            let slot = index % 256;
            if slot == 255 {
                continue;
            } // node without behavior data
            let group = index / 256;
            let risky_peer = (72..120).contains(&slot) && (slot + group) % 7 < group % 6;
            let failed = if slot < 64 {
                7 + slot % 3
            } else if risky_peer {
                8
            } else {
                slot % 4
            };
            let foreign = if slot < 64 || risky_peer { 1 } else { 0 };
            row.execute(params![
                index as i64 + 1,
                failed as i64,
                foreign,
                (failed * 8 + foreign as usize * 24).min(100) as i64
            ])?;
        }
    }
    tx.commit()?;
    let path_graph = path.join("social.lbdb");
    let graph = open_graph(&path_graph, false)?;
    let conn = lbug::Connection::new(&graph)?;
    conn.query("CREATE NODE TABLE Person(id INT64, PRIMARY KEY(id))")?;
    conn.query("CREATE REL TABLE Knows(FROM Person TO Person)")?;
    conn.query("BEGIN TRANSACTION")?;
    let mut nodes = conn.prepare("UNWIND $ids AS id CREATE (:Person {id:id})")?;
    for start in (0..users).step_by(512) {
        let values = (start..users.min(start + 512)).map(|id| id as i64 + 1);
        conn.execute(&mut nodes, vec![("ids", int_list(values))])?;
    }
    let edge_type = LogicalType::Struct {
        fields: vec![
            ("a".into(), LogicalType::Int64),
            ("b".into(), LogicalType::Int64),
        ],
    };
    let mut statement = conn.prepare(
        "UNWIND $pairs AS e MATCH (a:Person {id:e.a}), (b:Person {id:e.b}) CREATE (a)-[:Knows]->(b)",
    )?;
    let mut pairs = vec![];
    let mut add = |a, b| {
        if a < users && b < users {
            pairs.push(Value::Struct(vec![
                ("a".into(), Value::Int64(a as i64 + 1)),
                ("b".into(), Value::Int64(b as i64 + 1)),
            ]));
        }
    };
    if let Some(file) = edges {
        use std::io::{BufRead, Read};
        let input = fs::File::open(file)?;
        ensure!(input.metadata()?.len() <= 16_000_000, "edge list too large");
        for (i, line) in std::io::BufReader::new(input.take(16_000_001))
            .lines()
            .enumerate()
        {
            ensure!(i < 500_000, "too many test edges");
            let line = line?;
            let (a, b) = line.split_once(',').context("expected two integer keys")?;
            let (a, b) = (a.parse::<usize>()?, b.parse::<usize>()?);
            ensure!(
                (1..=users).contains(&a) && (1..=users).contains(&b),
                "invalid edge"
            );
            add(a - 1, b - 1);
        }
    } else {
        // Multiple paths to each neighbor, shared neighbors across roots, a cycle,
        // isolated candidates and neighbors with no relational features.
        for base in (0..users).step_by(256) {
            for root in 1..64 {
                for hub in 0..3 {
                    add(base + root, base + 64 + (root + hub) % 8);
                }
            }
            for hub in 64..72 {
                for neighbor in 72..120 {
                    add(base + hub, base + neighbor);
                }
                add(base + hub, base + 255);
                add(base + hub, base + 1);
            }
        }
    }
    let mut out_degree = vec![0usize; users];
    let mut in_degree = out_degree.clone();
    for edge in &pairs {
        if let Value::Struct(fields) = edge
            && let [(_, Value::Int64(a)), (_, Value::Int64(b))] = fields.as_slice()
        {
            out_degree[*a as usize - 1] += 1;
            in_degree[*b as usize - 1] += 1;
        }
    }
    in_degree.sort_unstable();
    out_degree.sort_unstable();
    let profile = serde_json::json!({"vertices":users,"edges":pairs.len(),"out":out_degree[users*95/100],"incoming":in_degree[users*95/100],"max_out":out_degree[users-1],"max_in":in_degree[users-1]});
    fs::write(path.join("degree.json"), profile.to_string())?;
    for batch in pairs.chunks(512) {
        conn.execute(
            &mut statement,
            vec![("pairs", Value::List(edge_type.clone(), batch.to_vec()))],
        )?;
    }
    conn.query("COMMIT")?;
    conn.query("CHECKPOINT")?;
    fs::write(path.join(".fraud-fixture"), MARKER)?;
    Ok(())
}

fn int_list(ids: impl IntoIterator<Item = i64>) -> Value {
    Value::List(
        LogicalType::Int64,
        ids.into_iter().map(Value::Int64).collect(),
    )
}
pub(super) fn open_graph(path: &Path, read_only: bool) -> Result<lbug::Database> {
    if read_only {
        ensure!(path.is_file(), "missing synthetic social graph");
    }
    Ok(lbug::Database::new(
        path,
        lbug::SystemConfig::default()
            .read_only(read_only)
            .buffer_pool_size(256 * 1024 * 1024)
            .max_num_threads(2)
            .max_db_size(4 * 1024 * 1024 * 1024),
    )?)
}

#[cfg(test)]
#[test]
fn ladybug_supports_native_shortest_path_on_the_fraud_graph() -> Result<()> {
    let scratch = tempfile::tempdir()?;
    let fixture = scratch.path().join("fraud");
    init_fraud(&fixture, 256)?;
    let database = open_graph(&fixture.join("social.lbdb"), true)?;
    let connection = lbug::Connection::new(&database)?;
    let mut statement = connection.prepare(
        "MATCH (a:Person)-[edge:Knows* SHORTEST 1..8]->(b:Person)
         WHERE a.id = $source AND b.id = $target
         RETURN length(edge) AS hops",
    )?;
    let rows = connection
        .execute(
            &mut statement,
            vec![("source", Value::Int64(2)), ("target", Value::Int64(73))],
        )?
        .collect::<Vec<_>>();
    assert!(matches!(rows.as_slice(), [row] if matches!(row.as_slice(), [Value::Int64(2)])));
    Ok(())
}
pub(super) fn check_fixture(path: &Path) -> Result<()> {
    ensure!(
        fs::read_to_string(path.join(".fraud-fixture")).is_ok_and(|text| text == MARKER),
        "synthetic fraud dataset is missing or incomplete; run kb fraud-init"
    );
    Ok(())
}

#[derive(Debug, Serialize)]
struct Timing {
    elapsed_ms: f64,
    stats: Stats,
    handoff_bytes: usize,
}

#[derive(Debug, Serialize)]
pub struct Benchmark {
    rows: usize,
    matched_results: bool,
    warmup_per_mode: usize,
    batch_size: i64,
    unified_median_ms: f64,
    three_stage_median_ms: f64,
    three_stage_global_dedup_median_ms: f64,
    unified: Vec<Timing>,
    three_stage: Vec<Timing>,
    three_stage_global_dedup: Vec<Timing>,
}

pub async fn benchmark(path: &Path, repeats: usize, batch_size: i64) -> Result<Benchmark> {
    ensure!(
        (1..=9).contains(&repeats) && (1..=1024).contains(&batch_size),
        "repeats must be 1..9 and batch size 1..1024"
    );
    let unified_sql = SQL.replace(
        SAMPLE_SOURCE,
        &format!("fraud_neighbors(70, 2, {batch_size})"),
    );
    let baseline_sql = SQL.replace(SAMPLE_SOURCE, "three_stage_neighbors");
    let mut timings = [vec![], vec![], vec![]];
    let mut expected = None;
    for round in 0..=repeats {
        // Rotate the measurement order to avoid favoring a fixed warm-cache position.
        for offset in 0..3 {
            let mode = (round + offset) % 3;
            let control = Control::new(Duration::from_secs(60));
            let _cancel = CancelOnDrop(control.clone());
            let (ctx, stats) = context(Path::new("."), Some(path), control.clone());
            let start = Instant::now();
            let (rows, handoff_bytes) = tokio::time::timeout(Duration::from_secs(60), async {
                let sql = if mode == 0 {
                    &unified_sql
                } else {
                    &baseline_sql
                };
                let bytes = if mode != 0 {
                    let (path, stats) = (path.to_owned(), stats.clone());
                    let (batch, bytes) = tokio::task::spawn_blocking(move || {
                        three_stage(&path, &control, &stats, mode == 2)
                    })
                    .await??;
                    ctx.register_table(
                        "three_stage_neighbors",
                        Arc::new(MemTable::try_new(joined_schema(), vec![vec![batch]])?),
                    )?;
                    bytes
                } else {
                    0
                };
                let result = ctx
                    .sql_with_options(sql, read_only())
                    .await?
                    .collect()
                    .await?;
                let mut writer = datafusion::arrow::json::ArrayWriter::new(Vec::new());
                writer.write_batches(&result.iter().collect::<Vec<_>>())?;
                writer.finish()?;
                Ok::<_, anyhow::Error>((
                    serde_json::from_slice::<Vec<serde_json::Value>>(&writer.into_inner())?,
                    bytes,
                ))
            })
            .await
            .context("fraud benchmark query timed out after 60 seconds")??;
            let elapsed_ms = start.elapsed().as_secs_f64() * 1000.0;
            if let Some(expected) = &expected {
                ensure!(*expected == rows, "unified and three-stage reports differ");
            } else {
                expected = Some(rows);
            }
            if round != 0 {
                timings[mode].push(Timing {
                    elapsed_ms,
                    stats: stats.snapshot(),
                    handoff_bytes,
                });
            }
        }
    }
    let median = |trials: &[Timing]| {
        let mut values = trials.iter().map(|x| x.elapsed_ms).collect::<Vec<_>>();
        values.sort_by(f64::total_cmp);
        (values[(values.len() - 1) / 2] + values[values.len() / 2]) * 0.5
    };
    let [unified, three_stage, three_stage_global_dedup] = timings;
    Ok(Benchmark {
        rows: expected.unwrap_or_default().len(),
        matched_results: true,
        warmup_per_mode: 1,
        batch_size,
        unified_median_ms: median(&unified),
        three_stage_median_ms: median(&three_stage),
        three_stage_global_dedup_median_ms: median(&three_stage_global_dedup),
        unified,
        three_stage,
        three_stage_global_dedup,
    })
}

fn three_stage(
    path: &Path,
    control: &Control,
    stats: &Counters,
    global_dedup: bool,
) -> Result<(RecordBatch, usize)> {
    // Three native calls: candidates, whole graph expansion, and feature lookup.
    // The basic baseline uses JSON handoffs in RAM. The global-dedup baseline
    // retains typed intermediate collections and avoids those round trips.
    let conn = open_sqlite(path, control)?;
    let roots = candidate_page(&conn, 0, 70, 50_001)?;
    stats
        .candidate_batches
        .store(usize::from(!roots.is_empty()), Ordering::Relaxed);
    stats.candidates.store(roots.len(), Ordering::Relaxed);
    let mut ids = roots.iter().map(|r| r.0).collect::<Vec<_>>();
    let mut handoff_bytes = 0;
    if !global_dedup {
        let payload = serde_json::to_vec(&ids)?;
        handoff_bytes += payload.len();
        ids = serde_json::from_slice(&payload)?;
    }
    let graph = open_graph(&path.join("social.lbdb"), true)?;
    let graph_conn = lbug::Connection::new(&graph)?;
    graph_conn.set_query_timeout(control.remaining_ms()?);
    let mut stmt = graph_conn.prepare(
        "UNWIND $ids AS id
        MATCH (a:Person {id:id})-[:Knows*1..2]->(b:Person)
        WHERE a.id <> b.id RETURN DISTINCT a.id,b.id LIMIT 1000001",
    )?;
    let mut edges = BTreeSet::new();
    for (index, row) in graph_conn
        .execute(&mut stmt, vec![("ids", int_list(ids))])?
        .enumerate()
    {
        ensure!(
            index < MAX_PAIRS,
            "three-stage graph result exceeds 1000000 pairs"
        );
        let [Value::Int64(root), Value::Int64(neighbor)] = row.as_slice() else {
            bail!("unexpected graph pair schema");
        };
        edges.insert((*root, *neighbor));
    }
    stats.graph_calls.store(1, Ordering::Relaxed);
    stats.graph_rows.store(edges.len(), Ordering::Relaxed);
    stats.pairs.store(edges.len(), Ordering::Relaxed);
    stats.max_pairs.store(edges.len(), Ordering::Relaxed);
    let scores = if global_dedup {
        lookup(
            &conn,
            &edges.iter().map(|&(_, neighbor)| neighbor).collect(),
            control,
            stats,
        )?
    } else {
        control.remaining_ms()?;
        let edge_bytes = serde_json::to_vec(&edges)?;
        handoff_bytes += edge_bytes.len();
        drop(edges);
        edges = serde_json::from_slice(&edge_bytes)?;
        let mut stmt = conn.prepare(
            "SELECT b.user_id,b.behavior_score FROM json_each(?1) e
            CROSS JOIN user_behavior b WHERE b.user_id = json_extract(e.value,'$[1]')",
        )?;
        let payload = std::str::from_utf8(&edge_bytes)?;
        let scores = stmt
            .query_map([payload], |r| Ok((r.get(0)?, r.get(1)?)))?
            .collect::<rusqlite::Result<BTreeMap<_, _>>>()?;
        stats.sqlite_calls.store(1, Ordering::Relaxed);
        stats.lookup_ids.store(edges.len(), Ordering::Relaxed);
        stats.max_lookup_ids.store(edges.len(), Ordering::Relaxed);
        scores
    };
    Ok((
        pair_batch(&with_roots(&roots, &edges), Some(&scores))?,
        handoff_bytes,
    ))
}
pub(super) fn open_sqlite(path: &Path, control: &Control) -> Result<Connection> {
    check_fixture(path)?;
    let conn =
        Connection::open_with_flags(path.join("behavior.db"), OpenFlags::SQLITE_OPEN_READ_ONLY)?;
    let control = control.clone();
    conn.progress_handler(1_000, Some(move || control.stopped()))?;
    Ok(conn)
}
fn candidate_page(conn: &Connection, cursor: i64, min: i64, limit: i64) -> Result<Vec<(i64, i64)>> {
    let mut stmt = conn.prepare_cached(SOURCE_SQL)?;
    Ok(stmt
        .query_map(params![cursor, min, limit], |row| {
            Ok((row.get(0)?, row.get(1)?))
        })?
        .collect::<rusqlite::Result<_>>()?)
}

fn schema(columns: &[(&str, bool)]) -> SchemaRef {
    Arc::new(Schema::new(
        columns
            .iter()
            .map(|(name, nullable)| Field::new(*name, DataType::Int64, *nullable))
            .collect::<Vec<_>>(),
    ))
}
fn roots_schema() -> SchemaRef {
    schema(&[("root_id", false), ("own_score", false)])
}
fn pairs_schema() -> SchemaRef {
    schema(&[
        ("root_id", false),
        ("own_score", false),
        ("neighbor_id", true),
    ])
}
fn joined_schema() -> SchemaRef {
    schema(&[
        ("root_id", false),
        ("own_score", false),
        ("neighbor_id", true),
        ("neighbor_score", true),
    ])
}

fn int(batch: &RecordBatch, index: usize) -> &Int64Array {
    batch
        .column(index)
        .as_any()
        .downcast_ref()
        .expect("internal fraud plans use Int64 columns")
}
type Pairs = Vec<(i64, i64, Option<i64>)>;
fn with_roots(roots: &[(i64, i64)], pairs: &BTreeSet<(i64, i64)>) -> Pairs {
    let mut rows = vec![];
    for &(root, own) in roots {
        let mut neighbors = pairs.range((root, i64::MIN)..=(root, i64::MAX)).peekable();
        if neighbors.peek().is_none() {
            rows.push((root, own, None));
        }
        rows.extend(neighbors.map(|&(_, neighbor)| (root, own, Some(neighbor))));
    }
    rows
}
fn pair_batch(pairs: &Pairs, scores: Option<&BTreeMap<i64, i64>>) -> Result<RecordBatch> {
    let mut arrays: Vec<arrow_array::ArrayRef> = vec![
        Arc::new(Int64Array::from_iter_values(pairs.iter().map(|r| r.0))),
        Arc::new(Int64Array::from_iter_values(pairs.iter().map(|r| r.1))),
        Arc::new(Int64Array::from_iter(pairs.iter().map(|r| r.2))),
    ];
    let schema = if let Some(scores) = scores {
        arrays.push(Arc::new(Int64Array::from_iter(
            pairs
                .iter()
                .map(|r| r.2.and_then(|id| scores.get(&id).copied())),
        )));
        joined_schema()
    } else {
        pairs_schema()
    };
    Ok(RecordBatch::try_new(schema, arrays)?)
}

fn batched_graph(
    graph: &lbug::Database,
    roots: &[(i64, i64)],
    hops: i64,
    control: &Control,
    stats: &Counters,
) -> Result<BTreeSet<(i64, i64)>> {
    let conn = lbug::Connection::new(graph)?;
    let mut stmt = conn.prepare("UNWIND $ids AS id MATCH (a:Person {id:id})-[:Knows]->(b:Person) RETURN a.id,b.id LIMIT 100001")?;
    let mut frontier = roots
        .iter()
        .map(|&(root, _)| (root, root))
        .collect::<BTreeSet<_>>();
    let mut visited = frontier.clone();
    for _ in 0..hops {
        if frontier.is_empty() {
            break;
        }
        let unique = frontier
            .iter()
            .map(|&(_, node)| node)
            .collect::<BTreeSet<_>>();
        conn.set_query_timeout(control.remaining_ms()?);
        let mut adjacency = BTreeMap::<i64, Vec<i64>>::new();
        let rows = conn.execute(&mut stmt, vec![("ids", int_list(unique))])?;
        stats.graph_calls.fetch_add(1, Ordering::Relaxed);
        for (index, row) in rows.enumerate() {
            ensure!(
                index < MAX_GRAPH_ROWS,
                "graph edge batch exceeds 100000 rows"
            );
            let [Value::Int64(a), Value::Int64(b)] = row.as_slice() else {
                bail!("unexpected graph edge schema");
            };
            adjacency.entry(*a).or_default().push(*b);
            stats.graph_rows.fetch_add(1, Ordering::Relaxed);
        }
        let mut next = BTreeSet::new();
        for (root, source) in frontier {
            control.remaining_ms()?;
            for &neighbor in adjacency.get(&source).into_iter().flatten() {
                if visited.insert((root, neighbor)) {
                    ensure!(
                        visited.len() <= MAX_GRAPH_ROWS + roots.len(),
                        "graph pair batch exceeds 100000 rows"
                    );
                    next.insert((root, neighbor));
                }
            }
        }
        frontier = next;
    }
    visited.retain(|(root, neighbor)| root != neighbor);
    Ok(visited)
}

fn lookup(
    conn: &Connection,
    ids: &BTreeSet<i64>,
    control: &Control,
    stats: &Counters,
) -> Result<BTreeMap<i64, i64>> {
    let mut scores = BTreeMap::new();
    if !ids.is_empty() {
        control.remaining_ms()?;
        let input = serde_json::to_string(ids)?;
        let mut stmt = conn.prepare_cached(
            "SELECT b.user_id,b.behavior_score FROM json_each(?1) i
            CROSS JOIN user_behavior b WHERE b.user_id=i.value",
        )?;
        let rows = stmt.query_map([input], |r| Ok((r.get(0)?, r.get(1)?)))?;
        for row in rows {
            let (id, score) = row?;
            scores.insert(id, score);
        }
        stats.sqlite_calls.fetch_add(1, Ordering::Relaxed);
        stats.lookup_ids.fetch_add(ids.len(), Ordering::Relaxed);
        stats.max_lookup_ids.fetch_max(ids.len(), Ordering::Relaxed);
    }
    Ok(scores)
}

#[derive(Default)]
struct ScoreCache {
    values: BTreeMap<i64, Option<i64>>,
    inserted: VecDeque<i64>,
}
impl ScoreCache {
    fn resolve(
        &mut self,
        conn: &Connection,
        ids: BTreeSet<i64>,
        control: &Control,
        stats: &Counters,
    ) -> Result<BTreeMap<i64, i64>> {
        let mut scores = BTreeMap::new();
        let misses = ids
            .into_iter()
            .filter(|id| match self.values.get(id) {
                Some(score) => {
                    if let Some(score) = score {
                        scores.insert(*id, *score);
                    }
                    false
                }
                None => true,
            })
            .collect::<BTreeSet<_>>();
        let loaded = lookup(conn, &misses, control, stats)?;
        for id in misses {
            if self.values.len() == SCORE_CACHE_SIZE
                && let Some(oldest) = self.inserted.pop_front()
            {
                self.values.remove(&oldest);
            }
            self.inserted.push_back(id);
            self.values.insert(id, loaded.get(&id).copied());
        }
        scores.extend(loaded);
        Ok(scores)
    }
}

pub(super) fn register(ctx: &SessionContext, path: &Path, control: Control, stats: Arc<Counters>) {
    let path = path.to_owned();
    table_function(ctx, "fraud_neighbors", move |args| {
        let [min_score, hops, size] = args else {
            return Err(plan_error(
                "usage: fraud_neighbors(min_behavior_score, hops, batch_size)",
            ));
        };
        Ok(neighborhood(
            path.clone(),
            control.clone(),
            stats.clone(),
            integer(min_score, 0, 100, "min_behavior_score")?,
            integer(hops, 1, 2, "hops")?,
            integer(size, 1, 1024, "batch_size")?,
        ))
    });
}

fn neighborhood(
    path: PathBuf,
    control: Control,
    stats: Arc<Counters>,
    min: i64,
    hops: i64,
    limit: i64,
) -> Arc<Stage> {
    let (scan_path, scan_control, scan_stats) = (path.clone(), control.clone(), stats.clone());
    let roots = Stage::new(
        "SqliteCandidateScanExec",
        format!(
            "SQLite user_behavior WHERE behavior_score >= {min}; keyset batches of at most {limit} roots"
        ),
        roots_schema(),
        None,
        move |_| {
            let state = (
                scan_path.clone(),
                scan_control.clone(),
                scan_stats.clone(),
                0,
                None::<Connection>,
            );
            let stream = stream::try_unfold(
                state,
                move |(path, control, stats, cursor, conn)| async move {
                    tokio::task::spawn_blocking(move || -> Result<_> {
                        control.remaining_ms()?;
                        let conn = match conn {
                            Some(conn) => conn,
                            None => open_sqlite(&path, &control)?,
                        };
                        let rows = candidate_page(&conn, cursor, min, limit)?;
                        let Some(last) = rows.last().map(|r| r.0) else {
                            return Ok(None);
                        };
                        stats.candidate_batches.fetch_add(1, Ordering::Relaxed);
                        stats.candidates.fetch_add(rows.len(), Ordering::Relaxed);
                        let batch = RecordBatch::try_new(
                            roots_schema(),
                            vec![
                                Arc::new(Int64Array::from_iter_values(rows.iter().map(|r| r.0))),
                                Arc::new(Int64Array::from_iter_values(rows.iter().map(|r| r.1))),
                            ],
                        )?;
                        Ok(Some((batch, (path, control, stats, last, Some(conn)))))
                    })
                    .await
                    .map_err(external)?
                    .map_err(external)
                },
            );
            Box::pin(RecordBatchStreamAdapter::new(roots_schema(), stream))
        },
    );
    let (graph_path, graph_control, graph_stats) = (path.clone(), control.clone(), stats.clone());
    let graph = Stage::new(
        "BatchApplyExec",
        format!(
            "GraphExpandExec (LadybugDB), one root batch at a time, directed Knows 1..{hops} hops, deduplicate (root_id, neighbor_id) and share frontier IDs"
        ),
        pairs_schema(),
        Some(roots),
        move |input| {
            let (path, control, stats) = (
                graph_path.clone(),
                graph_control.clone(),
                graph_stats.clone(),
            );
            let db = Mutex::new(None);
            blocking_batches(
                input.expect("graph requires seed input"),
                pairs_schema(),
                move |batch| {
                    control.remaining_ms()?;
                    let mut db = db
                        .lock()
                        .map_err(|_| anyhow::anyhow!("graph connection lock poisoned"))?;
                    if db.is_none() {
                        *db = Some(open_graph(&path.join("social.lbdb"), true)?);
                    }
                    let roots = int(&batch, 0)
                        .values()
                        .iter()
                        .copied()
                        .zip(int(&batch, 1).values().iter().copied())
                        .collect::<Vec<_>>();
                    let edges =
                        batched_graph(db.as_ref().unwrap(), &roots, hops, &control, &stats)?;
                    stats.pairs.fetch_add(edges.len(), Ordering::Relaxed);
                    stats.max_pairs.fetch_max(edges.len(), Ordering::Relaxed);
                    pair_batch(&with_roots(&roots, &edges), None)
                },
            )
        },
    );
    Stage::new(
        "BatchLookupExec",
        "SQLite primary-key lookup by distinct neighbor ID; 4096-entry query cache; correlate each root",
        joined_schema(),
        Some(graph),
        move |input| {
            let (path, control, stats) = (path.clone(), control.clone(), stats.clone());
            let state = Mutex::new((None, ScoreCache::default()));
            blocking_batches(
                input.expect("lookup requires graph input"),
                joined_schema(),
                move |batch| {
                    control.remaining_ms()?;
                    let mut state = state
                        .lock()
                        .map_err(|_| anyhow::anyhow!("lookup connection lock poisoned"))?;
                    let (conn, cache) = &mut *state;
                    if conn.is_none() {
                        *conn = Some(open_sqlite(&path, &control)?);
                    }
                    let ids = int(&batch, 2).iter().flatten().collect();
                    let scores = cache.resolve(conn.as_ref().unwrap(), ids, &control, &stats)?;
                    let roots = int(&batch, 0).values();
                    let own = int(&batch, 1).values();
                    let pairs = int(&batch, 2)
                        .iter()
                        .enumerate()
                        .map(|(i, neighbor)| (roots[i], own[i], neighbor))
                        .collect();
                    pair_batch(&pairs, Some(&scores))
                },
            )
        },
    )
}
