//! Single-query process protocol for Hetero Knowledge Base relational engines.
use std::io::{self, Read, Write};

use serde::{Deserialize, Serialize};

pub mod source;

pub const PROTOCOL_VERSION: u32 = 1;
pub const REQUEST_BYTES: usize = 256 * 1024;
pub const RESPONSE_BYTES: usize = 32 * 1024 * 1024;
pub const MAX_ROWS: usize = 100_000;

#[derive(Clone, Copy, Debug, Eq, PartialEq, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Dialect {
    Sqlite,
    Postgresql,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Capability {
    Projection,
    IntegerFilter,
    Count,
    CountDistinct,
    IntegerExtrema,
    CheckedIntegerSum,
    ParameterizedKeys,
    OrderedLimit,
    IntegerGroupBy,
    SameConnectionInnerEquiJoin,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Column {
    pub name: String,
    pub nullable: bool,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct QueryRequest {
    pub version: u32,
    pub sql: String,
    pub parameters: Vec<Option<i64>>,
    pub columns: Vec<Column>,
    pub max_rows: usize,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct QueryResponse {
    pub version: u32,
    pub rows: Vec<Vec<Option<i64>>>,
}

pub fn read_request(input: impl Read) -> io::Result<QueryRequest> {
    let mut bytes = Vec::new();
    input
        .take((REQUEST_BYTES + 1) as u64)
        .read_to_end(&mut bytes)?;
    if bytes.len() > REQUEST_BYTES {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "request exceeds byte limit",
        ));
    }
    let request: QueryRequest = serde_json::from_slice(&bytes)?;
    if request.version != PROTOCOL_VERSION || !(1..=MAX_ROWS).contains(&request.max_rows) {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "unsupported protocol version or row limit",
        ));
    }
    Ok(request)
}

pub fn write_response(output: impl Write, rows: Vec<Vec<Option<i64>>>) -> io::Result<()> {
    serde_json::to_writer(
        output,
        &QueryResponse {
            version: PROTOCOL_VERSION,
            rows,
        },
    )?;
    Ok(())
}

/// Optional manifest statistics. Costs are calibrated microseconds, never raw
/// PostgreSQL planner units. Only listed key columns permit incoming bindings.
#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct OptimizerProfile {
    pub rows: u64,
    pub scan_us: u64,
    pub rtt_us: u64,
    pub bandwidth_mib_s: u32,
    pub max_bind_keys: u32,
    pub keys: std::collections::BTreeMap<String, KeyProfile>,
}
#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct KeyProfile {
    pub distinct: u64,
    /// Omit if the remote optimizer does not offer an indexed access path.
    pub lookup_us: Option<u64>,
    #[serde(default)]
    pub allow_bind: bool,
}
impl OptimizerProfile {
    pub fn valid_for(&self, columns: &[String]) -> bool {
        self.rows > 0
            && self.scan_us > 0
            && self.bandwidth_mib_s > 0
            && (1..=8192).contains(&self.max_bind_keys)
            && self.keys.iter().all(|(name, k)| {
                columns.contains(name)
                    && (1..=self.rows).contains(&k.distinct)
                    && k.lookup_us != Some(0)
            })
    }
}
