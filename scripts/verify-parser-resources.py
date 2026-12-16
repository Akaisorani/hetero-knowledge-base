"""Synthetic-only checks, using the packaged worker. Never point this at user data."""

import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time
import psutil
import wasmtime

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integrations/s3"))
from parser_limits import Budget, MIB, SAMPLE, sample_window  # noqa: E402


def make_sparse(path):
    with path.open("wb") as f:
        if os.name == "nt":
            import msvcrt

            ok = ctypes.windll.kernel32.DeviceIoControl(
                ctypes.c_void_p(msvcrt.get_osfhandle(f.fileno())),
                0x900C4,
                None,
                0,
                None,
                0,
                ctypes.byref(ctypes.c_ulong()),
                None,
            )
            if not ok:
                raise RuntimeError("requires sparse files")
        f.write(b"\xff\x00REAL" + b" " * (SAMPLE - 6))
        # The Windows CRT truncate implementation can physically write zeros.
        # Verify a small hole before seeking across the full sparse range.
        for size in (8 * MIB, 1 << 40):
            if os.name == "nt" and not path.stat().st_file_attributes & 0x200:
                raise RuntimeError("not a sparse file")
            f.seek(size - 1)
            f.write(b"\0")
            f.flush()
            if os.name == "nt":
                high = ctypes.c_ulong()
                low = ctypes.windll.kernel32.GetCompressedFileSizeW(
                    str(path), ctypes.byref(high)
                )
                assert high.value == 0 and 0 < low < MIB, (low, high.value)


def signature(path):
    s = path.stat()
    with path.open("rb") as f:
        head = f.read(SAMPLE)
        f.seek(-SAMPLE, 2)
        return (
            s.st_size,
            s.st_mtime_ns,
            s.st_ino,
            hashlib.sha256(head + f.read(SAMPLE)).hexdigest(),
        )


PAYLOAD = b"x" * MIB


def probe():
    # Independent foreground work. No file access or timers inside the loop.
    start = time.perf_counter()
    hashlib.sha256(PAYLOAD).digest()
    return (time.perf_counter() - start) * 1000


def run(args, tmp, source):
    cmd = [args.helper, str(tmp / "app" / "storage"), args.kb]
    request = dict(
        action="metadata_catalog", root=str(source), discover=True, scope="synthetic"
    )
    start = time.perf_counter()
    with subprocess.Popen(
        cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    ) as p:
        p.stdin.write(json.dumps(request).encode())
        p.stdin.close()
        process = psutil.Process(p.pid)
        peak = cpu = 0
        ticks = []
        until = start + 45
        while p.poll() is None:
            if time.perf_counter() > until:
                p.kill()
                raise RuntimeError("timeout")
            try:
                mem = process.memory_info()
                peak = max(peak, getattr(mem, "peak_wset", mem.rss))
                times = process.cpu_times()
                cpu = times.user + times.system
            except psutil.NoSuchProcess:
                break
            ticks.append(probe())
            time.sleep(0.02)
        out = p.stdout.read()
        assert p.returncode == 0, p.stderr.read()[:256]
    result = json.loads(out)
    assert "error" not in result, result
    r = result["resources"]
    assert r["background_mode"]
    for cost, rate in zip(
        ("paced_bytes", "operations", "entries"), (8 * MIB, 256, 2048)
    ):
        assert r[cost] / rate <= r["elapsed_ms"] / 1000 + 0.035, (cost, r)
    metrics = dict(
        r,
        peak_working_set_mib=round(peak / MIB, 2),
        cpu_ms=round(cpu * 1000),
        wall_ms=round((time.perf_counter() - start) * 1000),
        probe_median_ms=round(statistics.median(ticks), 3),
        probe_p95_ms=round(
            statistics.quantiles(ticks, n=20, method="inclusive")[18], 3
        ),
        probe_count=len(ticks),
        source_sample_bytes=result["agent"].get("sample_bytes", 0),
        cards_reused=result["reused"],
    )
    assert peak < 512 * MIB
    return result, metrics


def wasm_checks(args, tmp):
    source = tmp / "custom"
    source.mkdir()
    directory = tmp / "app" / "parsers"
    directory.mkdir(parents=True)
    big = source / "large.good"
    make_sparse(big)
    original = signature(big)
    b = Budget()
    with sample_window(big, big.stat(), b) as window:
        assert len(window) == SAMPLE and (os.name != "nt" or b.mapped == 1)
        try:
            window[0] = 0
        except TypeError:
            pass
        else:
            raise AssertionError("writable mapping")
    cases = {
        "good": "i32.const 2 i32.const 88 i32.store8 i32.const 65536 i32.const 2 i32.store i32.const 65540 i32.const 4 i32.store i32.const 1",
        "spin": "loop br 0 end i32.const 0",
        "bounds": "i32.const 65540 i32.const 256 i32.store i32.const 1",
        "trap": "unreachable",
        "tamper": "i32.const 0",
        "grow": "i32.const 1 memory.grow i32.const -1 i32.eq if unreachable end i32.const 65536 i32.const 2 i32.store i32.const 65540 i32.const 2 i32.store i32.const 1",
        "imported": "i32.const 1",
        "memory": "i32.const 1",
    }
    pins = {}
    for ext, body in cases.items():
        extra = '(import "env" "read" (func))' if ext == "imported" else ""
        size = 3 if ext == "memory" else 2
        raw = wasmtime.wat2wasm(
            f'(module {extra} (memory (export "memory") {size}) (func (export "parse") (param i32) (result i32) {body}))'
        )
        sha = hashlib.sha256(raw).hexdigest()
        (directory / (sha + ".wasm")).write_bytes(
            raw if ext != "tamper" else b"invalid"
        )
        pins[ext] = sha
        if ext != "good":
            (source / ("small." + ext)).write_bytes(b"\xff\0DO_NOT_INDEX")
    demo = Path(__file__).resolve().parents[1] / "examples/parsers/label.wat"
    raw = wasmtime.wat2wasm(demo.read_text())
    sha = hashlib.sha256(raw).hexdigest()
    (directory / (sha + ".wasm")).write_bytes(raw)
    pins["kblabel"] = sha
    (source / "demo.kblabel").write_bytes(b"KBL1\x05\x00ORBIT\xffDO_NOT_INDEX")
    registry = directory / "registry.json"
    registry.write_text(json.dumps(pins))
    data, metrics = run(args, tmp, source)
    assert (
        data["agent"].get("wasm") == 2
        and data["agent"]["wasm_failed"] == len(cases) - 1
    ), data
    cards = list(Path(data["directory"]).glob("*.txt"))
    text = "\n".join(p.read_text(encoding="utf8") for p in cards)
    assert "[2,6) · REAL" in text and "XEAL" not in text and "DO_NOT_INDEX" not in text
    assert "[6,11) · ORBIT" in text
    assert signature(big) == original
    registry.unlink()
    data, _ = run(args, tmp, source)
    assert all("REAL" not in p.read_text(encoding="utf8") for p in cards)
    return dict(
        metrics, source_size=original[0], rejected=len(cases) - 1, verified_spans=2
    )


def compare(args, tmp):
    source = tmp / "bulk"
    source.mkdir()
    payload = (b"entry|test example\n" * 4096)[:SAMPLE]
    for i in range(160):
        (source / f"{i}.novel").write_bytes(payload)
    for i in range(512):
        (source / f"{i}.npz").touch()
    idle = []
    process = psutil.Process()
    for _ in range(160):
        process.memory_info()
        process.cpu_times()
        idle.append(probe())
        time.sleep(0.02)
    full, a = run(args, tmp, source)
    assert (
        full["agent"]["extracted"] == 160
        and full["agent"]["sample_bytes"] == 160 * SAMPLE
    )
    assert a["waited_ms"] > 0 and a["peak_window"] == SAMPLE
    if os.name == "nt":
        assert a["mapped_files"] == 160
    reuse, b = run(args, tmp, source)
    assert reuse["reused"] == 161 and not reuse["agent"].get("sample_bytes")
    (source / "0.novel").write_bytes(b"example|changed\n")
    update, c = run(args, tmp, source)
    assert update["reused"] == 160 and update["agent"]["sample_bytes"] == 16
    return dict(
        probe_idle_median_ms=round(statistics.median(idle), 3),
        probe_idle_p95_ms=round(
            statistics.quantiles(idle, n=20, method="inclusive")[18], 3
        ),
        full=a,
        reuse=b,
        incremental=c,
    )


def pacing():
    result = {}
    for name, kwargs in (
        ("bytes", dict(n=SAMPLE)),
        ("ops", dict(ops=2)),
        ("entries", dict(ops=0, entries=16)),
    ):
        budget = Budget()
        for _ in range(64):
            budget.charge(**kwargs)
        report = budget.report()
        assert report["elapsed_ms"] >= 467, report
        result[name + "_elapsed_ms"] = report["elapsed_ms"]
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--helper",
        type=Path,
        default=Path("target/desktop/release/runtime/cloud/kb-storage.exe"),
    )
    parser.add_argument("--kb", type=Path, default=Path("target/release/kb.exe"))
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError("enable assertions")
    args.helper = args.helper.resolve(strict=True)
    args.kb = args.kb.resolve(strict=True)
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d).resolve()
        result = dict(
            wasm=wasm_checks(args, tmp), batch=compare(args, tmp), pacing=pacing()
        )
        report = json.dumps(result, indent=2)
        print(report)
        if args.report:
            args.report.write_text(report + "\n")
