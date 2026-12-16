//! One governor per desktop process. The kernel owns the worker tree limits.
use std::{
    io,
    os::windows::io::{AsRawHandle, OwnedHandle},
    sync::atomic::{AtomicU32, Ordering::SeqCst},
    time::{Duration, Instant},
};
use tokio::sync::Notify;
use windows_sys::Win32::{
    Foundation::FILETIME,
    System::{
        JobObjects::*,
        SystemInformation::{GlobalMemoryStatusEx, MEMORYSTATUSEX},
        Threading::GetSystemTimes,
    },
};

static MODE: AtomicU32 = AtomicU32::new(1);
static READS: AtomicU32 = AtomicU32::new(0);
static WORKERS: AtomicU32 = AtomicU32::new(0);
static CHANGED: Notify = Notify::const_new();
static YIELDS: AtomicU32 = AtomicU32::new(0);
static THROTTLED: AtomicU32 = AtomicU32::new(0);
static NAMES: [&str; 3] = ["eco", "balanced", "performance"];

#[tauri::command]
pub fn resource_policy(mode: Option<String>) -> Result<serde_json::Value, String> {
    if let Some(mode) = mode {
        let pos = NAMES
            .iter()
            .position(|n| *n == mode)
            .ok_or("未知的资源模式")?;
        MODE.store(pos as u32, SeqCst);
        CHANGED.notify_waiters();
    }
    Ok(
        serde_json::json!({"model_worker":super::resident::warm(),"index_worker":super::resident::index_warm(),"mode":name(),"workers":WORKERS.load(SeqCst),"foreground":READS.load(SeqCst),"yields":YIELDS.load(SeqCst),"throttled":THROTTLED.load(SeqCst)}),
    )
}
pub fn name() -> &'static str {
    NAMES[MODE.load(SeqCst) as usize]
}

pub struct Activity(&'static AtomicU32);
impl Activity {
    pub fn begin(background: bool) -> Self {
        let count = if background { &WORKERS } else { &READS };
        count.fetch_add(1, SeqCst);
        CHANGED.notify_waiters();
        Self(count)
    }
}
impl Drop for Activity {
    fn drop(&mut self) {
        self.0.fetch_sub(1, SeqCst);
        CHANGED.notify_waiters();
    }
}

fn policy(mode: usize, parser: bool, queries: u32, workers: u32, busy: bool) -> u32 {
    let percent = if queries > 0 {
        [2, 4, 6][mode]
    } else if busy {
        [4, 6, 10][mode]
    } else if parser {
        [8, 15, 25][mode]
    } else {
        [12, 30, 55][mode]
    };
    (percent * 100 / workers.max(1)).max(100)
}
fn rate(parser: bool, busy: bool) -> u32 {
    let (quiet, idle) = super::library_ui::load_state();
    let mut mode = MODE.load(SeqCst) as usize;
    if idle && !quiet && !busy && READS.load(SeqCst) == 0 && mode == 1 {
        mode = 2;
    }
    policy(
        mode,
        parser,
        READS.load(SeqCst),
        WORKERS.load(SeqCst),
        busy || quiet,
    )
}
fn apply(job: &OwnedHandle, limit: u32) -> io::Result<()> {
    let cpu = JOBOBJECT_CPU_RATE_CONTROL_INFORMATION {
        ControlFlags: JOB_OBJECT_CPU_RATE_CONTROL_ENABLE | JOB_OBJECT_CPU_RATE_CONTROL_HARD_CAP,
        Anonymous: JOBOBJECT_CPU_RATE_CONTROL_INFORMATION_0 { CpuRate: limit },
    };
    if unsafe {
        SetInformationJobObject(
            job.as_raw_handle(),
            JobObjectCpuRateControlInformation,
            (&cpu as *const JOBOBJECT_CPU_RATE_CONTROL_INFORMATION).cast(),
            std::mem::size_of_val(&cpu) as u32,
        )
    } == 0
    {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}
pub fn initialize(job: &OwnedHandle, parser: bool) -> io::Result<()> {
    apply(job, rate(parser, false))
}

pub fn memory_pressure() -> bool {
    let mut memory = MEMORYSTATUSEX {
        dwLength: std::mem::size_of::<MEMORYSTATUSEX>() as u32,
        ..Default::default()
    };
    (unsafe { GlobalMemoryStatusEx(&mut memory) }) != 0
        && (memory.dwMemoryLoad >= 88 || memory.ullAvailPhys < 1024 * 1024 * 1024)
}

#[derive(Default)]
struct Sample {
    cpu: Option<(u64, u64)>,
    io: Option<(u64, Instant)>,
}
impl Sample {
    fn pressure(&mut self, job: &OwnedHandle) -> bool {
        let low = memory_pressure();
        let (mut idle, mut kernel, mut user) = (
            FILETIME::default(),
            FILETIME::default(),
            FILETIME::default(),
        );
        let ticks = |t: FILETIME| (t.dwHighDateTime as u64) << 32 | t.dwLowDateTime as u64;
        let mut hot = false;
        if unsafe { GetSystemTimes(&mut idle, &mut kernel, &mut user) } != 0 {
            let now = (ticks(idle), ticks(kernel) + ticks(user));
            if let Some((i, t)) = self.cpu.replace(now) {
                let dt = now.1.saturating_sub(t);
                hot = dt > 0 && now.0.saturating_sub(i) * 100 < dt * 12;
            }
        }
        let mut info = JOBOBJECT_BASIC_AND_IO_ACCOUNTING_INFORMATION::default();
        let mut heavy = false;
        if unsafe {
            QueryInformationJobObject(
                job.as_raw_handle(),
                JobObjectBasicAndIoAccountingInformation,
                (&mut info as *mut JOBOBJECT_BASIC_AND_IO_ACCOUNTING_INFORMATION).cast(),
                std::mem::size_of_val(&info) as u32,
                std::ptr::null_mut(),
            )
        } != 0
        {
            let bytes = info.IoInfo.ReadTransferCount + info.IoInfo.WriteTransferCount;
            let now = Instant::now();
            if let Some((last, at)) = self.io.replace((bytes, now)) {
                heavy = bytes.saturating_sub(last) as f64
                    > now.duration_since(at).as_secs_f64()
                        * [20., 64., 128.][MODE.load(SeqCst) as usize]
                        * 1048576.;
            }
        }
        low || hot || heavy
    }
}

pub async fn govern(job: Option<&OwnedHandle>, parser: bool) -> String {
    let Some(job) = job else {
        return std::future::pending().await;
    };
    let mut sample = Sample::default();
    let mut check = Instant::now();
    let mut until = check;
    let mut last = 0;
    let mut yielding = false;
    loop {
        let now = Instant::now();
        if now >= check {
            if sample.pressure(job) {
                until = now + Duration::from_millis(1000);
                THROTTLED.fetch_add(1, SeqCst);
            }
            check = now + Duration::from_millis(500);
        }
        let next = rate(parser, now < until);
        if last != next {
            if let Err(e) = apply(job, next) {
                return format!("无法更新后台资源限制，已停止任务。{e}");
            }
            last = next;
        }
        let foreground = READS.load(SeqCst) > 0;
        if foreground && !yielding {
            YIELDS.fetch_add(1, SeqCst);
        }
        yielding = foreground;
        tokio::select! {_ = CHANGED.notified()=>{}, _ = tokio::time::sleep(Duration::from_millis(100))=>{}}
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn foreground_always_wins() {
        for mode in 0..3 {
            for parser in [false, true] {
                let normal = policy(mode, parser, 0, 1, false);
                assert!(policy(mode, parser, 1, 1, false) < policy(mode, parser, 0, 1, true));
                assert!(policy(mode, parser, 0, 1, true) < normal);
                assert_eq!(policy(mode, parser, 0, 2, false) * 2, normal);
            }
        }
    }
}
