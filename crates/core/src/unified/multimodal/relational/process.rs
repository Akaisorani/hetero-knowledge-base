use std::{fs, io, path::Path, process::Stdio};

use kb_engine_sdk::{
    Column, MAX_ROWS, PROTOCOL_VERSION, QueryRequest, QueryResponse, REQUEST_BYTES, RESPONSE_BYTES,
};
use serde::Deserialize;
use sha2::{Digest, Sha256};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    process::Command,
};

use super::*;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Config {
    protocol: u32,
    executable: PathBuf,
    sha256: String,
    dialect: kb_engine_sdk::Dialect,
    #[serde(default)]
    args: Vec<String>,
    #[serde(default)]
    capabilities: BTreeSet<Capability>,
}

#[derive(Clone, Debug)]
pub(super) struct Plugin {
    directory: PathBuf,
    executable: PathBuf,
    sha256: String,
    args: Vec<String>,
}

impl Plugin {
    pub(super) fn bind(
        directory: &Path,
        config: Config,
    ) -> Result<(Dialect, BTreeSet<Capability>, Self)> {
        ensure!(
            config.protocol == PROTOCOL_VERSION,
            "unsupported engine plugin protocol version"
        );
        ensure!(
            !config.executable.as_os_str().is_empty(),
            "engine plugin requires an executable path"
        );
        #[cfg(windows)]
        ensure!(
            config
                .executable
                .extension()
                .and_then(|ext| ext.to_str())
                .is_some_and(|ext| ext.eq_ignore_ascii_case("exe")),
            "Windows engine plugin must be an .exe file"
        );
        ensure!(
            config.sha256.len() == 64 && config.sha256.bytes().all(|byte| byte.is_ascii_hexdigit()),
            "engine plugin requires a SHA-256 digest"
        );
        let dialect = match config.dialect {
            kb_engine_sdk::Dialect::Sqlite => Dialect::Sqlite,
            kb_engine_sdk::Dialect::Postgresql => Dialect::Postgres,
        };
        Ok((
            dialect,
            config.capabilities,
            Self {
                directory: directory.into(),
                executable: directory.join(config.executable),
                sha256: config.sha256,
                args: config.args,
            },
        ))
    }

    async fn run(&self, query: NativeQuery, schema: &SchemaRef) -> Result<Rows> {
        let executable = self.executable.clone();
        let digest = self.sha256.clone();
        tokio::task::spawn_blocking(move || -> Result<()> {
            let mut file = fs::File::open(executable).context("open engine plugin executable")?;
            let mut hash = Sha256::new();
            io::copy(&mut file, &mut hash)?;
            ensure!(
                format!("{:x}", hash.finalize()).eq_ignore_ascii_case(&digest),
                "engine plugin executable checksum mismatch"
            );
            Ok(())
        })
        .await??;
        let request = QueryRequest {
            version: PROTOCOL_VERSION,
            sql: query.sql,
            parameters: query.params,
            columns: schema
                .fields()
                .iter()
                .map(|field| Column {
                    name: field.name().clone(),
                    nullable: field.is_nullable(),
                })
                .collect(),
            max_rows: MAX_ROWS,
        };
        let request = serde_json::to_vec(&request)?;
        ensure!(
            request.len() <= REQUEST_BYTES,
            "engine plugin request exceeds byte limit"
        );
        let mut command = Command::new(&self.executable);
        command
            .args(&self.args)
            .current_dir(&self.directory)
            .env_clear()
            .kill_on_drop(true)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        #[cfg(windows)]
        {
            command.creation_flags(windows_sys::Win32::System::Threading::CREATE_NO_WINDOW);
            if let Some(root) = std::env::var_os("SystemRoot") {
                command.env("SystemRoot", root);
            }
        }
        let mut child = command.spawn().context("start engine plugin executable")?;
        #[cfg(windows)]
        let _job = attach_job(&child).context("track engine plugin process lifetime")?;
        let mut input = child.stdin.take().context("open engine plugin input")?;
        let output = child.stdout.take().context("open engine plugin output")?;
        let send = async move {
            input.write_all(&request).await?;
            input.shutdown().await?;
            drop(input);
            Ok::<_, io::Error>(())
        };
        let receive = async move {
            let mut response = Vec::new();
            output
                .take((RESPONSE_BYTES + 1) as u64)
                .read_to_end(&mut response)
                .await?;
            Ok::<_, io::Error>(response)
        };
        let (_, response) =
            tokio::try_join!(send, receive).context("exchange data with engine plugin")?;
        ensure!(
            response.len() <= RESPONSE_BYTES,
            "engine plugin response exceeds byte limit"
        );
        ensure!(
            child.wait().await?.success(),
            "engine plugin exited unsuccessfully"
        );
        let definition = schema.clone();
        tokio::task::spawn_blocking(move || decode(response, &definition)).await?
    }
}

#[cfg(windows)]
fn attach_job(child: &tokio::process::Child) -> io::Result<std::os::windows::io::OwnedHandle> {
    use std::{
        os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle},
        ptr,
    };
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JobObjectExtendedLimitInformation,
        SetInformationJobObject,
    };

    // The job is unnamed and its handle is non-inheritable. Closing it kills the
    // plugin even if Windows terminates the CLI before Rust can drop the child.
    let raw = unsafe { CreateJobObjectW(ptr::null(), ptr::null()) };
    if raw.is_null() {
        return Err(io::Error::last_os_error());
    }
    let job = unsafe { OwnedHandle::from_raw_handle(raw) };
    let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    let process = child
        .raw_handle()
        .ok_or_else(|| io::Error::other("engine plugin exited during startup"))?;
    if unsafe {
        SetInformationJobObject(
            job.as_raw_handle(),
            JobObjectExtendedLimitInformation,
            ptr::from_ref(&limits).cast(),
            size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
        )
    } == 0
        || unsafe { AssignProcessToJobObject(job.as_raw_handle(), process) } == 0
    {
        return Err(io::Error::last_os_error());
    }
    Ok(job)
}

type Rows = Vec<Vec<Option<i64>>>;

fn decode(bytes: Vec<u8>, schema: &SchemaRef) -> Result<Rows> {
    let response: QueryResponse = serde_json::from_slice(&bytes)
        .map_err(|_| anyhow::anyhow!("invalid engine plugin response"))?;
    ensure!(
        response.version == PROTOCOL_VERSION,
        "engine plugin returned incompatible protocol version"
    );
    ensure!(
        response.rows.len() <= MAX_ROWS,
        "engine plugin returned too many rows"
    );
    for row in &response.rows {
        ensure!(
            row.len() == schema.fields().len(),
            "engine plugin returned an unexpected column count"
        );
        ensure!(
            row.iter()
                .zip(schema.fields())
                .all(|(value, field)| value.is_some() || field.is_nullable()),
            "engine plugin returned null in a nonnullable column"
        );
    }
    Ok(response.rows)
}

impl Adapter for Plugin {
    fn execute(
        &self,
        query: NativeQuery,
        schema: SchemaRef,
        control: Control,
    ) -> SendableRecordBatchStream {
        let (send, stream) = registry::channel(schema.clone());
        let plugin = self.clone();
        tokio::spawn(async move {
            let result = tokio::select! {
                _ = send.closed() => return,
                result = tokio::time::timeout_at(control.deadline.into(), plugin.run(query, &schema)) => result,
            };
            let result = match result {
                Ok(result) => result.map_err(external),
                Err(_) => Err(external("engine plugin query timed out")),
            };
            match result {
                Ok(rows) => {
                    for batch in rows.chunks(256) {
                        let mut columns =
                            vec![Vec::with_capacity(batch.len()); schema.fields().len()];
                        for row in batch {
                            for (column, value) in columns.iter_mut().zip(row) {
                                column.push(*value);
                            }
                        }
                        if send
                            .send(to_batch(&schema, columns, batch.len()))
                            .await
                            .is_err()
                        {
                            break;
                        }
                    }
                }
                Err(error) => {
                    let _ = send.send(Err(error)).await;
                }
            }
        });
        stream
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn plugin_response_must_match_the_planned_schema() {
        let schema = Arc::new(Schema::new(vec![Field::new("n", DataType::Int64, false)]));
        assert_eq!(
            decode(
                br#"{"version":1,"rows":[[9223372036854775807]]}"#.to_vec(),
                &schema
            )
            .unwrap(),
            vec![vec![Some(i64::MAX)]]
        );
        for (json, diagnostic) in [
            (r#"{"version":2,"rows":[]}"#, "protocol version"),
            (r#"{"version":1,"rows":[[]]}"#, "column count"),
            (r#"{"version":1,"rows":[[null]]}"#, "nonnullable column"),
            (
                r#"{"version":1,"rows":[["1"]]}"#,
                "invalid engine plugin response",
            ),
        ] {
            let error = decode(json.as_bytes().to_vec(), &schema).unwrap_err();
            assert!(error.to_string().contains(diagnostic), "{error}");
        }
    }
}
