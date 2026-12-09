use anyhow::Result;

use super::Profile;

#[cfg(windows)]
mod windows {
    use std::{io::Error, ptr::NonNull};

    use anyhow::{Context, Result, ensure};
    use windows_sys::Win32::{
        Foundation::ERROR_NOT_FOUND,
        Security::Credentials::{
            CRED_MAX_CREDENTIAL_BLOB_SIZE, CRED_PERSIST_LOCAL_MACHINE, CRED_TYPE_GENERIC,
            CREDENTIALW, CredDeleteW, CredFree, CredReadW, CredWriteW,
        },
    };

    fn target(purpose: &str) -> Result<Vec<u16>> {
        let name = std::env::var("KB_LLM_PROFILE").unwrap_or_else(|_| "default".into());
        ensure!(
            (1..=80).contains(&name.len())
                && name
                    .bytes()
                    .all(|byte| byte.is_ascii_alphanumeric() || b"_-".contains(&byte)),
            "KB_LLM_PROFILE 应为最多 80 位的字母、数字或短横线"
        );
        Ok(format!("com.heterokb.desktop/{purpose}/{name}")
            .encode_utf16()
            .chain([0])
            .collect())
    }

    struct Credential(NonNull<CREDENTIALW>);

    impl Drop for Credential {
        fn drop(&mut self) {
            // CredReadW returns one allocation owned by the caller.
            unsafe { CredFree(self.0.as_ptr().cast()) };
        }
    }

    pub(super) fn load<T: serde::de::DeserializeOwned>(purpose: &str) -> Result<Option<T>> {
        let target = target(purpose)?;
        let mut raw = std::ptr::null_mut();
        // The target is NUL-terminated and the out pointer lives across the call.
        if unsafe { CredReadW(target.as_ptr(), CRED_TYPE_GENERIC, 0, &mut raw) } == 0 {
            let error = Error::last_os_error();
            if error.raw_os_error() == Some(ERROR_NOT_FOUND as i32) {
                return Ok(None);
            }
            return Err(error).context("无法读取 Windows 凭据管理器中的 LLM 配置");
        }
        let credential = Credential(NonNull::new(raw).context("Windows 凭据为空")?);
        let data = unsafe { credential.0.as_ref() };
        ensure!(
            !data.CredentialBlob.is_null()
                && (1..=CRED_MAX_CREDENTIAL_BLOB_SIZE).contains(&data.CredentialBlobSize),
            "已保存的 LLM 配置损坏，请重新保存"
        );
        // The blob belongs to the credential and remains live until it is dropped.
        let bytes = unsafe {
            std::slice::from_raw_parts(data.CredentialBlob, data.CredentialBlobSize as usize)
        };
        let profile = serde_json::from_slice(bytes)
            .map_err(|_| anyhow::anyhow!("已保存的 LLM 配置无效，请重新保存"))?;
        Ok(Some(profile))
    }

    pub(super) fn save<T: serde::Serialize>(purpose: &str, profile: &T) -> Result<()> {
        let mut target = target(purpose)?;
        let mut data = serde_json::to_vec(profile)?;
        ensure!(
            data.len() <= CRED_MAX_CREDENTIAL_BLOB_SIZE as usize,
            "LLM 配置超出 Windows 凭据大小限制"
        );
        let credential = CREDENTIALW {
            Type: CRED_TYPE_GENERIC,
            TargetName: target.as_mut_ptr(),
            CredentialBlobSize: data.len() as u32,
            CredentialBlob: data.as_mut_ptr(),
            Persist: CRED_PERSIST_LOCAL_MACHINE,
            ..Default::default()
        };
        // Windows copies the target and blob during this call.
        if unsafe { CredWriteW(&credential, 0) } == 0 {
            return Err(Error::last_os_error()).context("无法保存 LLM 配置到 Windows 凭据管理器");
        }
        Ok(())
    }

    pub(super) fn remove(purpose: &str) -> Result<()> {
        let target = target(purpose)?;
        // The target is NUL-terminated and remains live across the call.
        if unsafe { CredDeleteW(target.as_ptr(), CRED_TYPE_GENERIC, 0) } == 0 {
            let error = Error::last_os_error();
            if error.raw_os_error() != Some(ERROR_NOT_FOUND as i32) {
                return Err(error).context("无法移除已保存的 LLM 配置");
            }
        }
        Ok(())
    }
}

#[cfg(windows)]
pub(super) fn load() -> Result<Option<Profile>> {
    windows::load("llm")
}

#[cfg(not(windows))]
pub(super) fn load() -> Result<Option<Profile>> {
    Ok(None)
}

#[cfg(windows)]
pub(super) fn save(profile: &Profile) -> Result<()> {
    windows::save("llm", profile)
}

#[cfg(not(windows))]
pub(super) fn save(_: &Profile) -> Result<()> {
    anyhow::bail!("Saving LLM configuration requires Windows Credential Manager")
}

#[cfg(windows)]
pub(super) fn remove() -> Result<()> {
    windows::remove("llm")
}

#[cfg(not(windows))]
pub(super) fn remove() -> Result<()> {
    Ok(())
}

#[cfg(windows)]
pub(super) fn load_enterprise<T: serde::de::DeserializeOwned>() -> Result<Option<T>> {
    windows::load("enterprise-model")
}
#[cfg(windows)]
pub(super) fn save_enterprise<T: serde::Serialize>(session: &T) -> Result<()> {
    windows::save("enterprise-model", session)
}
#[cfg(windows)]
pub(super) fn remove_enterprise() -> Result<()> {
    windows::remove("enterprise-model")
}

#[cfg(not(windows))]
pub(super) fn load_enterprise<T: serde::de::DeserializeOwned>() -> Result<Option<T>> {
    Ok(None)
}
#[cfg(not(windows))]
pub(super) fn save_enterprise<T: serde::Serialize>(_: &T) -> Result<()> {
    anyhow::bail!("enterprise login currently uses Windows Credential Manager")
}
#[cfg(not(windows))]
pub(super) fn remove_enterprise() -> Result<()> {
    Ok(())
}
