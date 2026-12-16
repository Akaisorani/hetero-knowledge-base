"""Pinned, local Wasm span selectors. No imports, WASI, or host callbacks."""

import hashlib
import json
import re
import stat
import struct
from parser_limits import SAMPLE, bounded_read


def plain(path):
    s = path.lstat()
    return not (stat.S_ISLNK(s.st_mode) or getattr(s, "st_file_attributes", 0) & 0x400)


class Parsers:
    def __init__(self, directory, root, budget):
        self.budget = budget
        self.pins = {}
        self.modules = {}
        self.engine = None
        if directory is None or not directory.exists():
            return
        self.directory = directory.resolve(strict=True)
        if (
            not plain(directory)
            or self.directory.is_relative_to(root)
            or root.is_relative_to(self.directory)
        ):
            raise ValueError("解析器目录必须独立于来源目录，且不能是链接。")
        registry = directory / "registry.json"
        if not registry.exists():
            return
        if not plain(registry):
            raise ValueError("解析器配置不能是链接。")
        pins = json.loads(bounded_read(registry, 8192, budget))
        if (
            not isinstance(pins, dict)
            or len(pins) > 32
            or not all(
                re.fullmatch("[a-z0-9][a-z0-9_+-]{0,23}", ext)
                and isinstance(sha, str)
                and re.fullmatch("[a-f0-9]{64}", sha)
                for ext, sha in pins.items()
            )
        ):
            raise ValueError("请检查解析器扩展名及 SHA-256。")
        self.pins = pins

    def load(self, sha, wasm):
        if self.engine is None:
            cfg = wasm.Config()
            cfg.consume_fuel = True
            cfg.parallel_compilation = False
            cfg.wasm_threads = False
            cfg.wasm_memory64 = False
            cfg.wasm_multi_memory = False
            cfg.memory_reservation = 2 * SAMPLE
            cfg.memory_reservation_for_growth = 0
            cfg.cranelift_opt_level = "none"
            self.engine = wasm.Engine(cfg)
        path = self.directory / (sha + ".wasm")
        if not plain(path):
            raise ValueError("link")
        data = bounded_read(path, 32768, self.budget)
        if not data.startswith(b"\0asm") or hashlib.sha256(data).hexdigest() != sha:
            raise ValueError("hash")
        module = wasm.Module(self.engine, data)
        if module.imports:
            raise ValueError("imports")
        return module

    def select(self, ext, sample):
        import wasmtime as wasm

        sha = self.pins[ext]
        if sha not in self.modules:
            self.modules[sha] = None
            self.modules[sha] = self.load(sha, wasm)
        module = self.modules[sha]
        if not module:
            raise ValueError("disabled")
        with wasm.Store(self.engine) as store:
            store.set_limits(
                memory_size=2 * SAMPLE,
                table_elements=0,
                instances=1,
                tables=0,
                memories=1,
            )
            store.set_fuel(200_000)
            exports = wasm.Instance(store, module, []).exports(store)
            mem = exports["memory"]
            parse = exports["parse"]
            if (
                not isinstance(mem, wasm.Memory)
                or mem.data_len(store) != 2 * SAMPLE
                or not isinstance(parse, wasm.Func)
                or parse.type(store).params != [wasm.ValType.i32()]
                or parse.type(store).results != [wasm.ValType.i32()]
            ):
                raise ValueError("ABI")
            # Single copy across the isolation boundary. Never keep the view during guest code.
            with memoryview(mem.get_buffer_ptr(store, len(sample))).cast("B") as dest:
                dest[:] = sample
            count = parse(store, len(sample))
            if not 1 <= count <= 64:
                raise ValueError("count")
            pairs = mem.read(store, SAMPLE, SAMPLE + count * 8)
        end = 0
        lines = []
        for start, n in struct.iter_unpack("<II", pairs):
            if start < end or not 1 <= n <= 512 or start + n > len(sample):
                raise ValueError("range")
            end = start + n
            # Never trust guest memory for the actual evidence.
            text = sample[start:end].decode("utf8")
            if not text.strip() or not text.isprintable():
                raise ValueError("text")
            lines.append(f"字节 [{start},{end}) · {text}")
        body = "\n".join(lines)
        if len(body.encode()) > 8192:
            raise ValueError("output")
        return body
