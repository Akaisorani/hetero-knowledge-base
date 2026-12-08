use super::Credential;
use anyhow::{Context, Result, ensure};
use std::{
    fs,
    io::{Read, Write},
    path::Path,
};

pub(super) fn save(path: &Path, value: &Credential) -> Result<()> {
    let parent = path
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let mut tmp = tempfile::NamedTempFile::new_in(parent)?;
    let data = serde_json::to_vec(value)?;
    #[cfg(windows)]
    let data = dpapi(data, true)?;
    tmp.write_all(&data)?;
    tmp.as_file().sync_all()?;
    tmp.persist_noclobber(path)
        .context("save new device credential")?;
    Ok(())
}

pub(super) fn read(path: &Path) -> Result<Credential> {
    let metadata = fs::symlink_metadata(path)?;
    ensure!(metadata.is_file(), "credential must be a regular file");
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        ensure!(
            metadata.permissions().mode() & 0o077 == 0,
            "device credential requires owner-only permissions"
        );
    }
    let mut bytes = Vec::new();
    fs::File::open(path)?.take(16_385).read_to_end(&mut bytes)?;
    ensure!(bytes.len() <= 16_384, "invalid device credential");
    #[cfg(windows)]
    let bytes = dpapi(bytes, false)?;
    serde_json::from_slice(&bytes).context("invalid device credential")
}

#[cfg(windows)]
pub(super) fn dpapi(mut bytes: Vec<u8>, encrypt: bool) -> Result<Vec<u8>> {
    use windows_sys::Win32::{
        Foundation::LocalFree,
        Security::Cryptography::{
            CRYPT_INTEGER_BLOB, CRYPTPROTECT_UI_FORBIDDEN, CryptProtectData, CryptUnprotectData,
        },
    };
    let src = CRYPT_INTEGER_BLOB {
        cbData: bytes.len().try_into()?,
        pbData: bytes.as_mut_ptr(),
    };
    let mut dst = CRYPT_INTEGER_BLOB {
        cbData: 0,
        pbData: std::ptr::null_mut(),
    };
    // DPAPI allocates the output buffer. Both input and output live throughout this copy.
    unsafe {
        let ok = if encrypt {
            CryptProtectData(
                &src,
                std::ptr::null(),
                std::ptr::null(),
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                CRYPTPROTECT_UI_FORBIDDEN,
                &mut dst,
            )
        } else {
            CryptUnprotectData(
                &src,
                std::ptr::null_mut(),
                std::ptr::null(),
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                CRYPTPROTECT_UI_FORBIDDEN,
                &mut dst,
            )
        };
        ensure!(ok != 0, "device credential protection unavailable");
        let out = std::slice::from_raw_parts(dst.pbData, dst.cbData as usize).to_vec();
        LocalFree(dst.pbData.cast());
        Ok(out)
    }
}
