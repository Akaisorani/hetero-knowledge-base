//! Adapter selection is per installation, never part of a synced workspace.
use super::{app_data, message, resident, worker};
use serde::Serialize;
use std::{
    fs,
    path::{Path, PathBuf},
    sync::RwLock,
};
use tauri::AppHandle;
use tokio::process::Command;
use windows::Win32::Graphics::{
    Direct3D::D3D_FEATURE_LEVEL_11_0,
    Direct3D12::{D3D12CreateDevice, ID3D12Device},
    Dxgi::{CreateDXGIFactory1, DXGI_ADAPTER_FLAG_SOFTWARE, IDXGIFactory1},
};

#[derive(Serialize, Clone)]
struct Adapter {
    key: String,
    index: u32,
    name: String,
    memory: u64,
}

fn adapters() -> Vec<Adapter> {
    let mut cards = vec![];
    // SAFETY: COM handles are scoped to this call. A null output asks D3D12
    // to check device support without creating a device or allocating VRAM.
    unsafe {
        let Ok(factory) = CreateDXGIFactory1::<IDXGIFactory1>() else {
            return cards;
        };
        for index in 0..64 {
            let Ok(adapter) = factory.EnumAdapters1(index) else {
                break;
            };
            let Ok(desc) = adapter.GetDesc1() else {
                continue;
            };
            if desc.Flags & DXGI_ADAPTER_FLAG_SOFTWARE.0 as u32 != 0
                || D3D12CreateDevice::<_, ID3D12Device>(
                    &adapter,
                    D3D_FEATURE_LEVEL_11_0,
                    std::ptr::null_mut(),
                )
                .is_err()
            {
                continue;
            }
            let end = desc
                .Description
                .iter()
                .position(|&v| v == 0)
                .unwrap_or(desc.Description.len());
            let name = String::from_utf16_lossy(&desc.Description[..end]);
            let prefix = format!(
                "{:04x}-{:04x}-{:08x}-",
                desc.VendorId, desc.DeviceId, desc.SubSysId
            );
            let ordinal = cards.iter().filter(|a| a.key.starts_with(&prefix)).count();
            cards.push(Adapter {
                key: format!("{prefix}{ordinal}"),
                index,
                name,
                memory: (desc.DedicatedVideoMemory >> 20) as u64,
            });
        }
    }
    cards
}

fn select(cards: &[Adapter], key: &str) -> Option<Adapter> {
    match key {
        "cpu" => None,
        "auto" => cards
            .iter()
            .max_by_key(|c| (c.memory, std::cmp::Reverse(c.index)))
            .cloned(),
        _ => cards.iter().find(|c| c.key == key).cloned(),
    }
}

#[derive(Clone)]
struct Policy {
    key: String,
    cards: Vec<Adapter>,
    gpu: Option<Adapter>,
    dir: PathBuf,
    installed: bool,
}
static POLICY: RwLock<Option<Policy>> = RwLock::new(None);

fn resolve(path: &Path, exe: &Path, key: String, cards: Vec<Adapter>) -> Policy {
    let installed = ["onnxruntime-dml.dll", "DirectML.dll"]
        .iter()
        .all(|n| exe.with_file_name(n).is_file());
    let gpu = select(&cards, &key).filter(|_| installed);
    let dir = path.join(
        gpu.as_ref()
            .map(|g| format!("gpu-{}-{}", g.key, g.index))
            .unwrap_or_else(|| "cpu".into()),
    );
    let _ = fs::create_dir_all(&dir);
    Policy {
        key,
        cards,
        gpu,
        dir,
        installed,
    }
}

pub fn initialize(app: &AppHandle) -> Result<(), String> {
    let dir = app_data(app)?.join("compute");
    let key = fs::read_to_string(dir.join("device")).unwrap_or_else(|_| "auto".into());
    *POLICY.write().map_err(message)? = Some(resolve(&dir, &worker(app)?, key, adapters()));
    Ok(())
}

fn use_gpu(key: &str, task: &str) -> bool {
    match key {
        "cpu" => false,
        // Small interactive requests pay the DirectML initialization cost too.
        "auto" => matches!(
            task,
            "ingest" | "large-source" | "vision-index" | "reembed" | "index-agent"
        ),
        _ => true,
    }
}

pub fn configure(cmd: &mut Command, task: &str) {
    if let Ok(guard) = POLICY.read()
        && let Some(policy) = guard.as_ref()
    {
        cmd.env_remove("KB_ONNX_STATUS_DIR");
        if let Some(gpu) = policy.gpu.as_ref().filter(|_| use_gpu(&policy.key, task)) {
            cmd.env("KB_ONNX_DEVICE", gpu.index.to_string())
                .env("KB_ONNX_STATUS_DIR", &policy.dir);
        } else {
            cmd.env("KB_ONNX_DEVICE", "cpu");
        }
    }
}

#[tauri::command]
pub async fn compute_device(
    app: AppHandle,
    choice: Option<String>,
) -> Result<serde_json::Value, String> {
    if let Some(key) = choice {
        let cards = adapters();
        if key != "auto" && key != "cpu" && !cards.iter().any(|c| c.key == key) {
            return Err("显卡不可用，请重新选择。".into());
        }
        let dir = app_data(&app)?.join("compute");
        let policy = resolve(&dir, &worker(&app)?, key, cards);
        resident::release_reader().await?;
        let mut guard = POLICY.write().map_err(message)?;
        fs::write(dir.join("device"), &policy.key).map_err(message)?;
        *guard = Some(policy);
    }
    let guard = POLICY.read().map_err(message)?;
    let p = guard.as_ref().ok_or("设备尚未就绪")?;
    let mut fallback = vec![];
    if p.gpu.is_some() {
        for (file, label) in [
            ("e5", "E5"),
            ("siglip-image", "SigLIP 图像"),
            ("siglip-text", "SigLIP 文本"),
        ] {
            if fs::read_to_string(p.dir.join(file)).is_ok_and(|s| s == "cpu") {
                fallback.push(label);
            }
        }
    }
    Ok(
        serde_json::json!({"choice":p.key,"cards":p.cards,"selected":p.gpu,"installed":p.installed,"fallback":fallback}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn adapter_keys_survive_reordering_and_missing_devices() {
        let card = |i, mem, key: &str| Adapter {
            key: key.to_owned(),
            name: key.to_owned(),
            memory: mem,
            index: i,
        };
        let cards = [card(0, 128, "i"), card(2, 8192, "d")];
        assert_eq!(select(&cards, "auto").unwrap().index, 2);
        assert_eq!(select(&cards, "i").unwrap().index, 0);
        assert!(select(&cards, "cpu").is_none());
        assert!(select(&cards[..1], "d").is_none());
        assert!(select(&[], "auto").is_none());
    }
    #[test]
    fn auto_targets_indexing_while_explicit_choices_apply_to_both() {
        for name in ["ingest", "large-source", "vision-index", "reembed"] {
            assert!(use_gpu("auto", name));
            assert!(!use_gpu("cpu", name));
        }
        for name in ["search", "related", "vision-search", "__desktop-read"] {
            assert!(!use_gpu("auto", name));
            assert!(use_gpu("explicit", name));
        }
    }
    #[test]
    fn enumerate_local_devices() {
        println!("{}", serde_json::to_string(&adapters()).unwrap());
    }
}
