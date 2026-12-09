//! Bounded process transport shared by independent plugin protocols.
use std::{fs, io, path::Path, process::Stdio};

use anyhow::{Context, Result, ensure};
use sha2::{Digest, Sha256};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    process::Command,
};

pub async fn exchange(
    executable: &Path,
    directory: &Path,
    args: &[String],
    digest: &str,
    input: &[u8],
    input_limit: usize,
    output_limit: usize,
) -> Result<Vec<u8>> {
    ensure!(
        input.len() <= input_limit,
        "plugin request exceeds byte limit"
    );
    let checked = executable.to_owned();
    let digest = digest.to_owned();
    tokio::task::spawn_blocking(move || -> Result<()> {
        let mut file = fs::File::open(checked).context("open plugin executable")?;
        let mut hash = Sha256::new();
        io::copy(&mut file, &mut hash)?;
        ensure!(
            format!("{:x}", hash.finalize()).eq_ignore_ascii_case(&digest),
            "plugin executable checksum mismatch"
        );
        Ok(())
    })
    .await??;

    let mut command = Command::new(executable);
    command
        .args(args)
        .current_dir(directory)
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
    let mut child = command.spawn().context("start plugin executable")?;
    #[cfg(windows)]
    let _job = attach_job(&child).context("track plugin process lifetime")?;
    let mut stdin = child.stdin.take().context("open plugin input")?;
    let stdout = child.stdout.take().context("open plugin output")?;
    let send = async {
        stdin.write_all(input).await?;
        stdin.shutdown().await?;
        drop(stdin);
        Ok::<_, anyhow::Error>(())
    };
    let receive = async {
        let mut response = Vec::new();
        stdout
            .take(output_limit as u64 + 1)
            .read_to_end(&mut response)
            .await?;
        ensure!(
            response.len() <= output_limit,
            "plugin response exceeds byte limit"
        );
        Ok::<_, anyhow::Error>(response)
    };
    let (_, response) = tokio::try_join!(send, receive).context("exchange data with plugin")?;
    ensure!(
        child.wait().await?.success(),
        "plugin exited unsuccessfully"
    );
    Ok(response)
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
        .ok_or_else(|| io::Error::other("plugin exited during startup"))?;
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
