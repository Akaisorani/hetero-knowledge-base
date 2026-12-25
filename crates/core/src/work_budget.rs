//! CPU ceilings for scans and cooperative I/O pacing for desktop maintenance.
use std::{
    io::{Read, Result},
    sync::{Mutex, OnceLock},
    time::{Duration, Instant},
};

#[cfg(windows)]
fn rate() -> u32 {
    use windows_sys::Win32::System::JobObjects::*;
    let mut cpu = JOBOBJECT_CPU_RATE_CONTROL_INFORMATION::default();
    unsafe {
        if QueryInformationJobObject(
            std::ptr::null_mut(),
            JobObjectCpuRateControlInformation,
            (&mut cpu as *mut JOBOBJECT_CPU_RATE_CONTROL_INFORMATION).cast(),
            std::mem::size_of_val(&cpu) as u32,
            std::ptr::null_mut(),
        ) != 0
            && cpu.ControlFlags & JOB_OBJECT_CPU_RATE_CONTROL_HARD_CAP != 0
        {
            return cpu.Anonymous.CpuRate / 100;
        }
    }
    30
}
#[cfg(not(windows))]
fn rate() -> u32 {
    30
}

struct Clock {
    checked: Instant,
    limit: u32,
    due: [Instant; 2],
}
static CLOCK: OnceLock<Option<Mutex<Clock>>> = OnceLock::new();
fn scan_limit(cpus: usize, mode: Option<&str>, requested: Option<usize>) -> usize {
    let ceiling = match mode {
        Some("eco") => 1,
        Some("balanced") => (cpus * 3 / 10).clamp(1, 8),
        Some("performance") => (cpus * 55 / 100).max(1),
        _ => cpus,
    };
    ceiling
        .min(requested.filter(|&n| n > 0).unwrap_or(cpus))
        .clamp(1, 128)
}

pub(crate) fn scan_threads() -> usize {
    scan_limit(
        std::thread::available_parallelism().map_or(1, usize::from),
        std::env::var("KB_DESKTOP_WORK").ok().as_deref(),
        std::env::var("KB_SCAN_THREADS")
            .ok()
            .and_then(|s| s.parse().ok()),
    )
}

pub(crate) fn threads() -> usize {
    let limit = match std::env::var("KB_DESKTOP_WORK").as_deref() {
        Ok("eco") => 1,
        Ok("balanced") => 2,
        _ => 4,
    };
    limit.min(scan_threads())
}

#[test]
fn scan_budget_respects_machine_and_desktop_limits() {
    assert_eq!(scan_limit(96, None, None), 96);
    assert_eq!(scan_limit(128, None, Some(192)), 128);
    assert_eq!(scan_limit(128, None, Some(12)), 12);
    assert_eq!(scan_limit(16, Some("eco"), Some(8)), 1);
    assert_eq!(scan_limit(16, Some("balanced"), None), 4);
    assert_eq!(scan_limit(16, Some("performance"), None), 8);
    assert_eq!(scan_limit(1, None, Some(0)), 1);
}

pub(crate) fn charge(bytes: usize, entries: usize) {
    let Some(lock) = CLOCK.get_or_init(|| {
        std::env::var_os("KB_DESKTOP_WORK")?;
        // The desktop already sets BELOW_NORMAL_PRIORITY_CLASS and owns
        // CPU caps. Windows process background mode also trims resident model
        // pages, forcing repeated faults during inference. Pace source I/O here.
        let now = Instant::now();
        Some(Mutex::new(Clock {
            checked: now,
            limit: rate(),
            due: [now; 2],
        }))
    }) else {
        return;
    };
    let Ok(mut clock) = lock.lock() else { return };
    let now = Instant::now();
    if now.duration_since(clock.checked) >= Duration::from_millis(200) {
        clock.limit = rate();
        clock.checked = now;
    }
    let (mib, items) = match clock.limit {
        0..=6 => (4, 512),
        7..=15 => (16, 2048),
        16..=35 => (48, 6144),
        _ => (96, 12288),
    };
    let burst = Duration::from_millis(25);
    let mut wait = Duration::ZERO;
    for (due, (amount, rate)) in clock
        .due
        .iter_mut()
        .zip([(bytes, mib * 1024 * 1024), (entries, items)])
    {
        *due = (*due).max(now - burst) + Duration::from_secs_f64(amount as f64 / rate as f64);
        wait = wait.max(due.saturating_duration_since(now + burst));
    }
    drop(clock);
    if !wait.is_zero() {
        std::thread::sleep(wait);
    }
}

pub(crate) struct Paced<R>(pub R);
impl<R: Read> Read for Paced<R> {
    fn read(&mut self, buffer: &mut [u8]) -> Result<usize> {
        let n = buffer.len().min(64 * 1024);
        let got = self.0.read(&mut buffer[..n])?;
        charge(got, 0);
        Ok(got)
    }
}
