use std::{collections::BTreeSet, io::Read, net::IpAddr, time::Duration};

use datafusion::catalog::MemorySchemaProvider;
use futures::StreamExt;
use serde::Deserialize;
use tokio::sync::mpsc;
use tokio_postgres::{
    Config,
    config::{Host, SslMode},
    types::Type,
};

use super::*;

#[derive(Default)]
pub(crate) struct Registry {
    adapters: BTreeMap<String, Arc<dyn Adapter>>,
    pub(super) tables: BTreeMap<(String, String), NativeTable>,
}

impl fmt::Debug for Registry {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Registry")
            .field("connections", &self.adapters.keys().collect::<Vec<_>>())
            .finish()
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Manifest {
    version: u32,
    connections: Vec<Connection>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Connection {
    name: String,
    driver: String,
    dsn_env: Option<String>,
    dsn: Option<String>,
    plugin: Option<process::Config>,
    #[serde(default = "enabled")]
    enabled: bool,
    tables: Vec<Table>,
}

fn enabled() -> bool {
    true
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Table {
    name: String,
    schema: String,
    table: String,
    columns: Vec<String>,
    #[serde(default)]
    insight_rollup: bool,
    optimizer: Option<kb_engine_sdk::OptimizerProfile>,
}

fn identifier(name: &str, lowercase: bool) -> bool {
    name.len() <= 63
        && name
            .bytes()
            .next()
            .is_some_and(|byte| byte.is_ascii_alphabetic() || byte == b'_')
        && name.bytes().all(|byte| {
            (byte.is_ascii_alphanumeric() || byte == b'_')
                && (!lowercase || !byte.is_ascii_uppercase())
        })
}

impl Registry {
    pub(in crate::unified) fn load(fraud: Option<&Path>) -> Result<Arc<Self>> {
        let mut registry = Self::default();
        if let Some(path) = fraud {
            registry
                .adapters
                .insert("fraud".into(), Arc::new(Sqlite(path.to_owned())));
        }
        let manifests = if let Some(paths) = std::env::var_os("KB_ENGINE_MANIFESTS") {
            serde_json::from_str::<Vec<std::path::PathBuf>>(
                paths.to_str().context("invalid engine manifest paths")?,
            )
            .context("invalid engine manifest paths")?
        } else {
            std::env::var_os("KB_ENGINE_MANIFEST")
                .map(std::path::PathBuf::from)
                .into_iter()
                .collect()
        };
        ensure!(
            manifests.len() <= 32,
            "at most 32 engine manifests can be enabled"
        );
        for path in manifests {
            let path = std::fs::canonicalize(path).context("find engine manifest")?;
            let base = path
                .parent()
                .context("engine manifest requires parent directory")?;
            let mut bytes = Vec::new();
            std::fs::File::open(&path)
                .context("open engine manifest")?
                .take(65537)
                .read_to_end(&mut bytes)?;
            ensure!(bytes.len() <= 65536, "engine manifest exceeds 64 KiB");
            let manifest: Manifest = serde_json::from_slice(&bytes).map_err(|error| {
                anyhow::anyhow!(
                    "invalid engine manifest at line {}, column {}",
                    error.line(),
                    error.column()
                )
            })?;
            ensure!(manifest.version == 1, "unsupported engine manifest version");
            for connection in manifest
                .connections
                .into_iter()
                .filter(|connection| connection.enabled)
            {
                ensure!(
                    identifier(&connection.name, true)
                        && !matches!(
                            connection.name.as_str(),
                            "fraud" | "knowledge" | "public" | "information_schema"
                        ),
                    "invalid or reserved external schema name"
                );
                ensure!(
                    !registry.adapters.contains_key(&connection.name),
                    "duplicate engine connection {}",
                    connection.name
                );
                ensure!(
                    !connection.tables.is_empty(),
                    "connection {} has no tables",
                    connection.name
                );
                let (dialect, capabilities, adapter): (_, _, Arc<dyn Adapter>) = match (
                    connection.driver.as_str(),
                    connection.dsn_env,
                    connection.dsn,
                    connection.plugin,
                ) {
                    ("postgresql", Some(dsn_env), None, None) => {
                        ensure!(
                            identifier(&dsn_env, false),
                            "dsn_env must name an environment variable"
                        );
                        (
                            Dialect::Postgres,
                            None,
                            Arc::new(Postgres(PostgresConfig::Environment(dsn_env))),
                        )
                    }
                    ("postgresql", None, Some(dsn), None) => {
                        let config = parse_dsn(&dsn)?;
                        (
                            Dialect::Postgres,
                            None,
                            Arc::new(Postgres(PostgresConfig::Direct(Box::new(config)))),
                        )
                    }
                    ("process", None, None, Some(config)) => {
                        let (dialect, capabilities, plugin) = process::Plugin::bind(base, config)?;
                        (dialect, Some(capabilities), Arc::new(plugin))
                    }
                    _ => bail!(
                        "use exactly one of dsn or dsn_env for PostgreSQL, or plugin for a process adapter"
                    ),
                };
                let source = Source {
                    dialect,
                    connection: connection.name.clone(),
                    capabilities,
                };
                for table in connection.tables {
                    ensure!(
                        identifier(&table.name, true)
                            && identifier(&table.schema, false)
                            && identifier(&table.table, false),
                        "invalid name in registered relation"
                    );
                    ensure!(
                        !table.columns.is_empty()
                            && table.columns.iter().all(|column| identifier(column, true))
                            && table.columns.iter().collect::<BTreeSet<_>>().len()
                                == table.columns.len(),
                        "registered relation requires distinct BIGINT column names"
                    );
                    if let Some(profile) = &table.optimizer {
                        ensure!(
                            profile.valid_for(&table.columns),
                            "invalid optimizer profile for {}",
                            table.name
                        );
                    }
                    if table.insight_rollup {
                        ensure!(
                            table.columns.len() == 7
                                && table.columns[3..]
                                    == ["kb_samples", "kb_valid", "kb_low", "kb_high"],
                            "invalid insight rollup column contract"
                        );
                    }
                    let name = format!("{}.{}", ident(&table.schema), ident(&table.table));
                    let fields = Arc::new(Schema::new(
                        table
                            .columns
                            .into_iter()
                            .map(|name| Field::new(name, DataType::Int64, true))
                            .collect::<Vec<_>>(),
                    ));
                    ensure!(
                        registry
                            .tables
                            .insert(
                                (connection.name.clone(), table.name),
                                NativeTable {
                                    insight_rollup: table.insight_rollup,
                                    source: source.clone(),
                                    name,
                                    fields,
                                    optimizer: table.optimizer,
                                    condition: None
                                }
                            )
                            .is_none(),
                        "duplicate registered relation"
                    );
                }
                registry.adapters.insert(connection.name, adapter);
            }
        }
        Ok(Arc::new(registry))
    }

    pub(in crate::unified) fn register(
        self: &Arc<Self>,
        ctx: &SessionContext,
        resources: &Resources,
    ) -> Result<()> {
        let catalog = ctx
            .catalog("datafusion")
            .context("default SQL catalog unavailable")?;
        let mut schemas = BTreeSet::new();
        for ((schema, table_name), table) in &self.tables {
            if schemas.insert(schema) {
                catalog.register_schema(schema, Arc::new(MemorySchemaProvider::new()))?;
            }
            ctx.register_table(
                TableReference::partial(schema.as_str(), table_name.as_str()),
                Arc::new(RelationProvider {
                    table: table.clone(),
                    registry: self.clone(),
                    control: resources.control.clone(),
                    counts: resources.relation_stats.clone(),
                }),
            )?;
        }
        Ok(())
    }

    pub(in crate::unified) fn contains(&self, reference: &TableReference) -> bool {
        reference.schema().is_some_and(|name| {
            self.tables
                .contains_key(&(name.into(), reference.table().into()))
        })
    }

    pub(crate) fn catalog(&self) -> Vec<Value> {
        self.tables
            .iter()
            .map(|((schema, name), table)| {
                let (engine, pushdown) = match &table.source.capabilities {
                    Some(capabilities) => ("External Plugin", json!(capabilities)),
                    None => (
                        "PostgreSQL",
                        json!([
                            Capability::Projection,
                            Capability::IntegerFilter,
                            Capability::Count,
                            Capability::CountDistinct,
                            Capability::IntegerExtrema,
                            Capability::CheckedIntegerSum,
                            Capability::ParameterizedKeys,
                            Capability::OrderedLimit,
                            Capability::IntegerGroupBy,
                            Capability::SameConnectionInnerEquiJoin,
                        ]),
                    ),
                };
                let columns = table
                    .fields
                    .fields()
                    .iter()
                    .map(|field| json!({"name": field.name(), "type": "Int64", "nullable": true}))
                    .collect::<Vec<_>>();
                json!({
                    "name": format!("{schema}.{name}"),
                    "engine": engine,
                    "columns": columns,
                    "pushdown": pushdown,
                    "optimizer":table.optimizer,
                    "insight_rollup":table.insight_rollup,
                })
            })
            .collect()
    }

    pub(super) fn execution(
        &self,
        query: NativeQuery,
        schema: SchemaRef,
        control: Control,
        counts: Arc<Counters>,
        pushed: bool,
    ) -> DfResult<Arc<dyn ExecutionPlan>> {
        let adapter = self
            .adapters
            .get(&query.source.connection)
            .ok_or_else(|| plan_error("native relation adapter is unavailable"))?
            .clone();
        let metrics = ExecutionPlanMetricsSet::new();
        let run_metrics = metrics.clone();
        let mode = if pushed { "pushed" } else { "scan" };
        let name = query.source.operator();
        let detail = format!(
            "{}, {mode}: {}, bind_count={}",
            query.source.connection,
            query.sql,
            query.params.len()
        );
        let output_schema = schema.clone();
        let native = query.clone();
        let mut stage = Stage::new(name, detail, schema, None, move |_| {
            let baseline = BaselineMetrics::new(&run_metrics, 0);
            let rows = MetricBuilder::new(&run_metrics).global_counter("native_requests");
            let bytes = MetricBuilder::new(&run_metrics).global_counter("arrow_memory_bytes");
            let elapsed = MetricBuilder::new(&run_metrics).global_counter("boundary_elapsed_us");
            let mut since = Instant::now();
            counts.record_request();
            rows.add(1);
            let counts = counts.clone();
            let stream = adapter
                .execute(query.clone(), output_schema.clone(), control.clone())
                .map(move |batch| {
                    let micros = since.elapsed().as_micros() as usize;
                    counts.record_elapsed(micros);
                    elapsed.add(micros);
                    if let Ok(batch) = &batch {
                        counts.record_batch(batch);
                        batch.record_output(&baseline);
                        bytes.add(batch.get_array_memory_size());
                    }
                    since = Instant::now();
                    batch
                });
            Box::pin(RecordBatchStreamAdapter::new(output_schema.clone(), stream))
        });
        Arc::get_mut(&mut stage).unwrap().native = Some(native);
        Ok(Stage::with_metrics(stage, metrics))
    }
}

type Output = mpsc::Sender<DfResult<RecordBatch>>;

pub(super) fn channel(schema: SchemaRef) -> (Output, SendableRecordBatchStream) {
    let (send, receive) = mpsc::channel(2);
    let stream = stream::unfold(receive, |mut receive| async {
        receive.recv().await.map(|batch| (batch, receive))
    });
    (
        send,
        Box::pin(RecordBatchStreamAdapter::new(schema, stream)),
    )
}

#[derive(Debug)]
struct Sqlite(PathBuf);

impl Adapter for Sqlite {
    fn execute(
        &self,
        query: NativeQuery,
        schema: SchemaRef,
        control: Control,
    ) -> SendableRecordBatchStream {
        let path = self.0.clone();
        let (send, stream) = channel(schema.clone());
        tokio::task::spawn_blocking(move || {
            let run = || -> Result<()> {
                control.remaining_ms()?;
                let conn = fraud::open_sqlite(&path, &control)?;
                let mut statement = conn.prepare(&query.sql)?;
                let mut data = statement.query(rusqlite::params_from_iter(query.params.iter()))?;
                loop {
                    control.remaining_ms()?;
                    let mut columns = vec![Vec::new(); schema.fields().len()];
                    let mut rows = 0;
                    while rows < 256 {
                        let Some(row) = data.next()? else {
                            break;
                        };
                        for (index, column) in columns.iter_mut().enumerate() {
                            column.push(row.get(index)?);
                        }
                        rows += 1;
                    }
                    if rows == 0
                        || send
                            .blocking_send(Ok(to_batch(&schema, columns, rows)?))
                            .is_err()
                    {
                        return Ok(());
                    }
                }
            };
            if let Err(error) = run() {
                let _ = send.blocking_send(Err(external(error)));
            }
        });
        stream
    }
}

enum PostgresConfig {
    Direct(Box<Config>),
    Environment(String),
}

struct Postgres(PostgresConfig);

impl fmt::Debug for Postgres {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("Postgres")
    }
}

fn parse_dsn(dsn: &str) -> Result<Config> {
    dsn.parse()
        .map_err(|_| anyhow::anyhow!("invalid PostgreSQL connection configuration"))
}

struct ConnectionTask(tokio::task::JoinHandle<()>);
impl Drop for ConnectionTask {
    fn drop(&mut self) {
        self.0.abort();
    }
}

impl Adapter for Postgres {
    fn execute(
        &self,
        query: NativeQuery,
        schema: SchemaRef,
        control: Control,
    ) -> SendableRecordBatchStream {
        let config = match &self.0 {
            PostgresConfig::Direct(config) => Ok(config.as_ref().clone()),
            PostgresConfig::Environment(env) => std::env::var(env)
                .with_context(|| format!("PostgreSQL connection variable {env} is missing"))
                .and_then(|dsn| parse_dsn(&dsn)),
        };
        let (send, stream) = channel(schema.clone());
        tokio::spawn(async move {
            let run = async {
                let mut config = config?;
                let local = !config.get_hosts().is_empty()
                    && config.get_hosts().iter().all(|host| match host {
                        Host::Tcp(host) => host
                            .parse::<IpAddr>()
                            .is_ok_and(|address| address.is_loopback()),
                        #[cfg(unix)]
                        Host::Unix(_) => true,
                    })
                    && config.get_hostaddrs().iter().all(IpAddr::is_loopback);
                if !local {
                    config.ssl_mode(SslMode::Require);
                }
                let budget = control.deadline.saturating_duration_since(Instant::now());
                control.remaining_ms()?;
                config
                    .options(format!(
                        "-c default_transaction_read_only=on -c statement_timeout={}",
                        budget.as_millis().max(1)
                    ))
                    .connect_timeout(budget.min(Duration::from_secs(5)));
                let tls =
                    postgres_native_tls::MakeTlsConnector::new(native_tls::TlsConnector::new()?);
                let (client, connection) = config.connect(tls).await.map_err(|_| {
                    anyhow::anyhow!(
                        "PostgreSQL connection failed; check endpoint, TLS, and credentials"
                    )
                })?;
                let _connection = ConnectionTask(tokio::spawn(async move {
                    let _ = connection.await;
                }));
                let types = vec![Type::INT8; query.params.len()];
                let parameters = query.params.iter().zip(types);
                let data = client
                    .query_typed_raw(&query.sql, parameters)
                    .await
                    .map_err(postgres_error)?
                    .fuse();
                futures::pin_mut!(data);
                loop {
                    let mut columns = vec![Vec::new(); schema.fields().len()];
                    let mut rows = 0;
                    control.remaining_ms()?;
                    while rows < 256 {
                        let Some(row) = data.try_next().await.map_err(postgres_error)? else {
                            break;
                        };
                        for (index, column) in columns.iter_mut().enumerate() {
                            column.push(row.try_get(index).map_err(|_| {
                                anyhow::anyhow!(
                                    "PostgreSQL result does not match declared BIGINT schema"
                                )
                            })?);
                        }
                        rows += 1;
                    }
                    if rows == 0
                        || send
                            .send(Ok(to_batch(&schema, columns, rows)?))
                            .await
                            .is_err()
                    {
                        return Ok::<_, anyhow::Error>(());
                    }
                }
            };
            tokio::select! {
                _ = send.closed() => {},
                result = run => { if let Err(error) = result { let _ = send.send(Err(external(error))).await; } }
            }
        });
        stream
    }
}

fn postgres_error(error: tokio_postgres::Error) -> anyhow::Error {
    if let Some(code) = error.code() {
        anyhow::anyhow!("PostgreSQL execution failed (SQLSTATE {})", code.code())
    } else {
        anyhow::anyhow!("PostgreSQL execution failed ({error})")
    }
}
