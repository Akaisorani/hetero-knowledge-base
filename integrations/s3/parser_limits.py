"""Shared pacing and bounded, read-only input for one catalog operation."""

from contextlib import contextmanager
import mmap
import os
import stat
import time

MIB = 1024**2
SAMPLE = 64 * 1024


def job_percent():
    """Read the active CPU rate of our desktop job, including any foreground override."""
    import ctypes

    info = (ctypes.c_uint32 * 2)()
    if (
        ctypes.windll.kernel32.QueryInformationJobObject(
            None, 15, ctypes.byref(info), 8, None
        )
        and info[0] & 4
    ):
        return info[1] / 100
    return None


class Budget:
    """Charge before work. A short burst avoids a sleep per metadata operation."""

    def __init__(self, *, bps=8 * MIB, iops=256, entries=2048):
        self.rates = (bps, iops, entries)
        self.dynamic = os.name == "nt" and os.getenv("KB_DESKTOP_WORK") in {
            "eco",
            "balanced",
            "performance",
        }
        self.next_check = 0
        self.slow = False
        self.start = time.monotonic()
        self.due = [self.start] * 3
        self.used = [0] * 3
        self.slept = 0
        self.mapped = 0
        self.peak_window = 0
        self.hdf_remaining = 64 * MIB

    def charge(self, n=0, ops=1, entries=0):
        now = time.monotonic()
        if self.dynamic and now >= self.next_check:
            self.next_check = now + 0.1
            cpu = job_percent()
            if cpu is not None:
                mb = 2 if cpu <= 6 else 4 if cpu <= 10 else 8 if cpu <= 15 else 16
                self.rates = (mb * MIB, mb * 32, mb * 256)
                self.slow |= cpu <= 6
            else:
                self.dynamic = False
        for i, cost in enumerate((n, ops, entries)):
            self.used[i] += cost
            self.due[i] = max(self.due[i], now - 0.032) + cost / self.rates[i]
        wait = max(self.due) - now - 0.032
        if wait > 0:
            time.sleep(wait)
            self.slept += time.monotonic() - now

    def report(self):
        return dict(
            paced_bytes=self.used[0],
            yielded=self.slow,
            operations=self.used[1],
            entries=self.used[2],
            mapped_files=self.mapped,
            peak_window=self.peak_window,
            waited_ms=round(1000 * self.slept),
            elapsed_ms=round(1000 * (time.monotonic() - self.start)),
        )


def bounded_read(path, limit, budget):
    with path.open("rb", buffering=0) as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError("本地解析状态异常或超过大小限制。")
        budget.charge(info.st_size)
        data = file.read(info.st_size + 1)
        if len(data) != info.st_size:
            raise ValueError("本地清单发生变化，请重试。")
        return data


@contextmanager
def sample_window(path, info, budget):
    """Never map the whole file for a prefix. Return a view only within this scope."""
    n = min(info.st_size, SAMPLE)
    with path.open("rb", buffering=0) as f:
        opened = os.fstat(f.fileno())
        if (
            not stat.S_ISREG(opened.st_mode)
            or not os.path.samestat(info, opened)
            or opened.st_size != info.st_size
        ):
            raise OSError("source changed")
        budget.charge(n)
        budget.peak_window = max(budget.peak_window, n)
        view = None
        # Avoid a mapping on platforms where concurrent truncation can raise SIGBUS.
        if os.name == "nt" and n == SAMPLE:
            try:
                view = mmap.mmap(f.fileno(), length=n, access=mmap.ACCESS_READ)
            except (OSError, ValueError):
                pass
        if view is not None:
            budget.mapped += 1
            with view:
                yield view
        else:
            sample = f.read(n)
            if len(sample) != n:
                raise OSError("short read")
            yield sample
