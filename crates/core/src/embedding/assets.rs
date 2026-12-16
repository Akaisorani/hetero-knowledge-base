//! Only pinned model assets are eligible. No source file or workspace data is cached.
use std::{io, path::Path};

pub fn enable() {
    #[cfg(windows)]
    pinned::CACHE.get_or_init(Default::default);
}

pub(crate) fn matches(path: &Path, expected: &str) -> io::Result<bool> {
    #[cfg(windows)]
    if let Some(result) = pinned::verify(path, expected)? {
        return Ok(result);
    }
    Ok(crate::model::file_sha256(path)? == expected)
}

#[cfg(windows)]
mod pinned {
    use super::*;
    use std::{
        collections::VecDeque,
        fs::{File, OpenOptions},
        os::windows::{fs::OpenOptionsExt, io::AsRawHandle},
        path::PathBuf,
        sync::{Mutex, OnceLock},
    };
    use windows_sys::Win32::Storage::FileSystem::{
        FILE_ID_INFO, FILE_SHARE_DELETE, FILE_SHARE_READ, FileIdInfo, GetFileInformationByHandleEx,
    };
    type Identity = (u64, [u8; 16]);
    pub(super) struct Pin {
        path: PathBuf,
        expected: String,
        id: Identity,
        _reader: File,
    }
    pub(super) static CACHE: OnceLock<Mutex<VecDeque<Pin>>> = OnceLock::new();

    fn identity(file: &File) -> Option<Identity> {
        let mut info = FILE_ID_INFO::default();
        // SAFETY: live file handle, correctly sized output buffer for FileIdInfo.
        let valid = unsafe {
            GetFileInformationByHandleEx(
                file.as_raw_handle(),
                FileIdInfo,
                (&mut info as *mut FILE_ID_INFO).cast(),
                size_of::<FILE_ID_INFO>() as u32,
            )
        };
        (valid != 0 && info.FileId.Identifier != [0; 16])
            .then_some((info.VolumeSerialNumber, info.FileId.Identifier))
    }

    pub(super) fn verify(path: &Path, expected: &str) -> io::Result<Option<bool>> {
        let Some(cache) = CACHE.get() else {
            return Ok(None);
        };
        // Deny in-place writes while reusing a digest. Atomic replacement remains
        // allowed and changes the identity seen on the next open.
        let Ok(file) = OpenOptions::new()
            .read(true)
            .share_mode(FILE_SHARE_READ | FILE_SHARE_DELETE)
            .open(path)
        else {
            return Ok(None);
        };
        let Some(id) = identity(&file) else {
            return Ok(None);
        };
        let Ok(mut pins) = cache.lock() else {
            return Ok(None);
        };
        if pins
            .iter()
            .any(|p| p.id == id && p.path == path && p.expected == expected)
        {
            return Ok(Some(true));
        }
        pins.retain(|p| p.path != path);
        if crate::model::reader_sha256(&file)? != expected {
            return Ok(Some(false));
        }
        if pins.len() >= 8 {
            pins.pop_front();
        }
        pins.push_back(Pin {
            path: path.into(),
            expected: expected.into(),
            id,
            _reader: file,
        });
        Ok(Some(true))
    }
}

#[cfg(windows)]
#[test]
fn replacing_a_pinned_file_invalidates_its_digest() -> anyhow::Result<()> {
    let dir = tempfile::tempdir()?;
    let path = dir.path().join("fixture.onnx");
    std::fs::write(&path, b"good")?;
    let hash = crate::model::file_sha256(&path)?;
    enable();
    assert!(matches(&path, &hash)?);
    assert!(matches(&path, &hash)?);
    std::fs::rename(&path, dir.path().join("old"))?;
    std::fs::write(&path, b"evil")?;
    assert!(!matches(&path, &hash)?);
    Ok(())
}
