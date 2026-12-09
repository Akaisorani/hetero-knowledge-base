//! Versioned virtual-source protocol. One JSON request and one response per process.
use std::io::{self, Read, Write};

use serde::{Deserialize, Serialize};

pub const VERSION: u32 = 1;
pub const REQUEST_LIMIT: usize = 16 * 1024;
pub const RESPONSE_LIMIT: usize = 2 * 1024 * 1024;
pub const PAGE_LIMIT: usize = 64;

#[derive(Serialize, Deserialize)]
pub struct Request {
    pub version: u32,
    pub source: String,
    #[serde(flatten)]
    pub operation: Operation,
}

#[derive(Serialize, Deserialize)]
#[serde(tag = "operation", rename_all = "snake_case")]
pub enum Operation {
    Enumerate {
        snapshot: Option<String>,
        cursor: Option<String>,
        limit: usize,
    },
    Open {
        object_id: String,
        revision: String,
    },
    Changes {
        since: String,
        cursor: Option<String>,
        limit: usize,
    },
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Object {
    pub id: String,
    pub revision: String,
    pub title: String,
    pub locator: String,
    pub media_type: String,
}

#[derive(Serialize, Deserialize)]
pub struct Response {
    pub version: u32,
    #[serde(flatten)]
    pub result: Output,
}

#[derive(Serialize, Deserialize)]
#[serde(tag = "result", rename_all = "snake_case")]
pub enum Output {
    Page {
        snapshot: String,
        next: Option<String>,
        objects: Vec<Object>,
    },
    ChangePage {
        snapshot: String,
        next: Option<String>,
        upserts: Vec<Object>,
        removed: Vec<String>,
    },
    Document {
        object: Object,
        text: String,
    },
    Missing,
    Unsupported,
}

pub fn read(input: impl Read) -> io::Result<Request> {
    let mut bytes = Vec::new();
    input
        .take(REQUEST_LIMIT as u64 + 1)
        .read_to_end(&mut bytes)?;
    if bytes.len() > REQUEST_LIMIT {
        return Err(io::Error::other("source request exceeds byte budget"));
    }
    let request: Request = serde_json::from_slice(&bytes)?;
    if request.version != VERSION {
        return Err(io::Error::other("unsupported source protocol version"));
    }
    Ok(request)
}

pub fn write(output: impl Write, result: Output) -> io::Result<()> {
    Ok(serde_json::to_writer(
        output,
        &Response {
            version: VERSION,
            result,
        },
    )?)
}
