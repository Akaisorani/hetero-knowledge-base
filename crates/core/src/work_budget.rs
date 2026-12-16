//! Cooperative source I/O pacing for desktop-launched maintenance only.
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
pub(crate) fn threads() -> usize {
    match std::env::var("KB_DESKTOP_WORK").as_deref() {
        Ok("eco") => 1,
        Ok("balanced") => 2,
        _ => 4,
    }
}

pub(crate) fn charge(bytes: usize, entries: usize) {
    let Some(lock) = CLOCK.get_or_init(|| {
        std::env::var_os("KB_DESKTOP_WORK")?;
        #[cfg(windows)]
        unsafe {
            use windows_sys::Win32::System::Threading::{
                GetCurrentProcess, PROCESS_MODE_BACKGROUND_BEGIN, SetPriorityClass,
            };
            SetPriorityClass(GetCurrentProcess(), PROCESS_MODE_BACKGROUND_BEGIN);
        }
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
