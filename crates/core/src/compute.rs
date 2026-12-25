//! Local ONNX execution. The desktop resolves the hardware preference before
//! spawning a worker. Never load runtime libraries from a workspace or PATH.
use anyhow::{Context, Result, ensure};
use ort::session::{Session, SessionInputValue, SessionOutputs};
use std::{
    borrow::Cow,
    path::{Path, PathBuf},
};

pub struct ModelSession {
    pub inner: Session,
    model: PathBuf,
    device: Option<i32>,
    kind: &'static str,
    reported: bool,
}

fn build(model: &Path, device: Option<i32>) -> Result<Session> {
    let mut builder = Session::builder()?
        .with_intra_threads(crate::work_budget::threads())?
        .with_inter_threads(1)?;
    if let Some(id) = device {
        let ep = ort::execution_providers::DirectMLExecutionProvider::default()
            .with_device_id(id)
            .build()
            .error_on_failure();
        builder = builder
            .with_memory_pattern(false)?
            .with_parallel_execution(false)?
            .with_execution_providers([ep])?;
    }
    // Explicit diagnostic runs only. Profiles can be large, never enable in the UI.
    if let Some(dir) = std::env::var_os("KB_ORT_PROFILE_DIR")
        .map(PathBuf::from)
        .filter(|dir| dir.is_absolute() && dir.is_dir())
    {
        builder =
            builder.with_profiling(dir.join(model.file_name().context("missing model name")?))?;
    }
    Ok(builder.commit_from_file(model)?)
}

impl ModelSession {
    pub fn open(model: PathBuf, kind: &'static str) -> Result<Self> {
        let exe = std::env::current_exe()?;
        let dir = exe.parent().context("missing executable directory")?;
        let requested = std::env::var("KB_ONNX_DEVICE")
            .ok()
            .and_then(|s| s.parse::<i32>().ok())
            .filter(|id| *id >= 0 && cfg!(windows));
        let dml = dir.join("onnxruntime-dml.dll");
        let mut device = requested.filter(|_| dml.is_file() && dir.join("DirectML.dll").is_file());
        let runtime = if device.is_some() {
            dml
        } else if cfg!(target_os = "linux") {
            dir.join("libonnxruntime.so")
        } else {
            dir.join("onnxruntime.dll")
        };
        ensure!(
            runtime.is_file(),
            "ONNX Runtime library missing beside the application"
        );
        ort::init_from(runtime.to_string_lossy())
            .with_name("knowledge-local")
            .with_telemetry(false)
            .commit()?;
        let inner = match build(&model, device) {
            Err(_) if device.is_some() => {
                device = None;
                build(&model, None)?
            }
            other => other?,
        };
        Ok(Self {
            inner,
            model,
            device,
            kind,
            reported: false,
        })
    }

    pub(crate) fn cpu_sibling(&self) -> Result<Self> {
        ensure!(!self.is_gpu(), "cannot replicate a GPU session");
        Ok(Self {
            inner: build(&self.model, None)?,
            model: self.model.clone(),
            device: None,
            kind: self.kind,
            reported: true,
        })
    }

    pub fn label(&self) -> String {
        self.device
            .map_or_else(|| "cpu".to_owned(), |id| format!("dml:{id}"))
    }

    pub fn is_gpu(&self) -> bool {
        self.device.is_some()
    }

    // Borrow the original tensors so a failed device can be retried once
    // without copying a potentially large image or token buffer.
    pub fn run<T>(
        &mut self,
        inputs: Vec<(Cow<'_, str>, SessionInputValue<'_>)>,
        extract: impl Fn(&SessionOutputs<'_>) -> Result<T>,
    ) -> Result<T> {
        self.run_with_policy(inputs, extract, true)
    }
    pub(crate) fn run_with_policy<T>(
        &mut self,
        inputs: Vec<(Cow<'_, str>, SessionInputValue<'_>)>,
        extract: impl Fn(&SessionOutputs<'_>) -> Result<T>,
        allow_cpu_retry: bool,
    ) -> Result<T> {
        let run = |session: &mut Session| -> Result<T> {
            let views = inputs
                .iter()
                .map(|(k, v)| (k.as_ref(), SessionInputValue::from(&**v)))
                .collect::<Vec<_>>();
            extract(&session.run(views)?)
        };
        let result = match run(&mut self.inner) {
            Err(_) if allow_cpu_retry && self.device.is_some() => {
                self.inner = build(&self.model, None)?;
                self.device = None;
                self.reported = false;
                run(&mut self.inner)?
            }
            other => other?,
        };
        if !self.reported {
            if let Some(dir) = std::env::var_os("KB_ONNX_STATUS_DIR")
                .map(PathBuf::from)
                .filter(|dir| dir.is_absolute() && dir.is_dir())
            {
                let label = self.label();
                let _ = std::fs::write(dir.join(self.kind), label);
            }
            self.reported = true;
        }
        Ok(result)
    }
}
