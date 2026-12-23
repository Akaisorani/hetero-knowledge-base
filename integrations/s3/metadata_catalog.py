"""Local file inventory. The only directory to ingest is the returned cards directory."""

import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import stat
import tempfile
from parser_limits import Budget, bounded_read

HDF = {"h5", "h5ad", "hdf5", "hdf", "loom"}
GROUP = {
    "npz",
    "npy",
    "fastq",
    "fq",
    "fastq.gz",
    "fq.gz",
    "bam",
    "bai",
    "cram",
    "parquet",
}
FILES = (
    HDF
    | GROUP
    | set(
        "csv tsv ipynb pdf docx xlsx pptx md py r gmt txt jpg jpeg tif tiff png rds rdata mtx mtx.gz zip tar tar.gz".split()
    )
)
SKIP = {
    "target",
    "node_modules",
    "__pycache__",
    "venv",
    "credentials",
    "$recycle.bin",
    "system volume information",
}
LIMIT = 2**20
VERSION = 2


def digest(text):
    return hashlib.sha256(text.encode("utf8")).hexdigest()


def detached(s):
    return stat.S_ISLNK(s.st_mode) or getattr(s, "st_file_attributes", 0) & (
        0x400 | 0x1000 | 0x40000 | 0x400000
    )


def label(text):
    return " ".join(str(text).split())[:96]


class Reader:
    """Only allow bounded random reads. No file descriptor handed to HDF5."""

    def __init__(self, file, budget=None):
        self.budget = budget or Budget()
        self.seek = file.seek
        self.tell = file.tell
        self._read = file.readinto
        self.used = 0
        self.calls = 0

    def readinto(self, buf):
        self.calls += 1
        size = memoryview(buf).nbytes
        if (
            size + self.used > LIMIT
            or self.calls > 2048
            or size > self.budget.hdf_remaining
        ):
            raise OSError("metadata budget reached")
        self.budget.charge(size)
        count = self._read(buf)
        self.budget.hdf_remaining -= size
        self.used += count
        return count


def structure(reader):
    os.environ["HDF5_PLUGIN_PRELOAD"] = "::"
    os.environ.pop("HDF5_VOL_CONNECTOR", None)
    import h5py

    def local(group, name):
        if isinstance(group.get(name, getlink=True), h5py.HardLink):
            return group[name]

    def fields(group):
        names = []
        if len(group) > 4096:
            return f"{len(group)} 项（省略字段名）"
        for k in group:
            if len(names) == 64:
                break
            if isinstance(k, str) and isinstance(
                group.get(k, getlink=True), h5py.HardLink
            ):
                names.append(label(k))
        return f"{len(group)} 项，部分或全部字段 " + ", ".join(names)

    with h5py.File(
        "metadata", "r", driver="fileobj", fileobj=reader, rdcc_nbytes=0
    ) as f:
        lines = ["HDF5 根目录 " + fields(f)]
        x = local(f, "X")
        shape = None
        if isinstance(x, h5py.Dataset):
            shape = x.shape
        elif isinstance(x, h5py.Group) and "shape" in x.attrs:
            aid = x.attrs.get_id("shape")
            if aid.shape == (2,) and aid.dtype.kind in "iu" and aid.dtype.itemsize <= 8:
                shape = tuple(int(i) for i in x.attrs["shape"])
        if shape and len(shape) == 2 and min(shape) >= 0:
            lines.append(f"X 矩阵维度 shape {shape[0]} × {shape[1]}")
        for k in ("obs", "var", "obsm", "varm", "layers", "uns", "obsp", "varp"):
            group = local(f, k)
            if isinstance(group, h5py.Group):
                lines.append(k + " " + fields(group))
        return "\n".join(lines)


def stamp(s):
    return (s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_dev, s.st_ino)


def inspect_file(path, info, stats, budget):
    reader = None
    try:
        with path.open("rb", buffering=0) as file:
            opened = os.fstat(file.fileno())
            if (
                not os.path.samestat(opened, info)
                or stamp(opened)[:2] != stamp(info)[:2]
            ):
                raise ValueError("文件已发生变化，请重新扫描。")
            reader = Reader(file, budget)
            try:
                result = structure(reader)
            except ValueError:
                result = None
    except (OSError, RuntimeError, KeyError, TypeError, ImportError, OverflowError):
        result = None
    finally:
        if reader:
            stats["read_bytes"] += reader.used
    if stamp(path.lstat()) != stamp(info):
        raise ValueError("文件已发生变化，请重新扫描。")
    return result


def data_only(ext, size):
    # Keep in sync with kb_core::ingestion::file_limit. Media,
    # ignored paths and credentials must not leak through this fallback.
    if ext in HDF | GROUP | {"rds", "rdata", "mtx", "mtx.gz", "feather", "arrow", "zarr"}:
        return True
    if ext in {"docx", "pptx", "xlsx", "pdf", "csv", "tsv"}:
        return size > 128 * LIMIT
    if ext in "txt md markdown ipynb json jsonl sql tex bib ris rs py c cpp cc h hpp java js ts".split():
        return size > 16 * LIMIT
    return False


def inventory(root, stats, discover=False, budget=None, exclude="", large=False, unknown=True):
    from source_filters import Rules, protect_root
    protect_root(root)
    rules=Rules(exclude)
    from format_agent import eligible, SENSITIVE

    budget = budget or Budget()

    def walk(folder, depth):
        if (
            depth > 96
            or detached(folder.lstat())
            or not folder.resolve().is_relative_to(root)
        ):
            raise ValueError("来源目录已更改或目录层级过深。")
        groups = {}
        with os.scandir(folder) as it:
            for entry in it:
                budget.charge(ops=0, entries=1)
                name = entry.name
                lower = name.lower()
                path = folder / name
                if (
                    rules.excluded(path.relative_to(root).as_posix())
                    or lower.startswith(
                        (
                            "credentials.",
                            "secret.",
                            "secrets.",
                            "token.",
                            "tokens.",
                            "api_key.",
                            "apikey.",
                        )
                    )
                    or lower in SKIP
                    or SENSITIVE.search(lower)
                ):
                    stats["skipped"] += 1
                    continue
                s = path.lstat()  # DirEntry.stat can report a zero file ID on Windows.
                if detached(s):
                    stats["skipped"] += 1
                    continue
                if stat.S_ISDIR(s.st_mode):
                    yield from walk(path, depth + 1)
                    continue
                ext = lower.rsplit(".", 1)[-1] if "." in lower else "extensionless"
                if ext == "gz":
                    ext = ".".join(lower.split(".")[-2:])
                if not stat.S_ISREG(s.st_mode) or not (
                    (discover and ((large and data_only(ext, s.st_size))
                                   or (unknown and (eligible(lower, ext) or ext in GROUP))))
                    or (not discover and (eligible(lower, ext) or ext in FILES))
                ):
                    stats["skipped"] += 1
                    continue
                stats["files"] += 1
                stats["source_bytes"] += s.st_size
                rel = path.relative_to(root).as_posix()
                mark = digest(repr((VERSION, rel, stamp(s))))
                if ext in GROUP:
                    acc = groups.setdefault(ext, [0, 0, 0])
                    acc[0] += 1
                    acc[1] += s.st_size
                    # Directory order is unstable. Accumulate individual path digests in constant space.
                    acc[2] = (acc[2] + int(mark, 16)) % (1 << 256)
                else:
                    yield rel, ext, s.st_size, 1, mark, path, s
        for ext, (count, size, hash_) in sorted(groups.items()):
            rel = (folder.relative_to(root) / ("*." + ext)).as_posix()
            yield (
                rel,
                ext,
                size,
                count,
                digest(f"group-v3:{count}:{size}:{hash_:064x}"),
                None,
                None,
            )

    yield from walk(root, 0)


def build(
    root,
    base,
    workspace="local",
    refresh=False,
    *,
    discover=False,
    large=False,
    unknown=True,
    kb=None,
    allow_model=False,
    parser_dir=None,
    exclude="",
):
    root = Path(root)
    if not root.is_dir() or detached(root.lstat()):
        raise ValueError("请选择可访问的本地目录。")
    root = root.resolve(strict=True)
    if any(part.casefold() == ".git" for part in root.parts):
        raise ValueError("不能扫描 Git 内部目录，请选择仓库工作目录。")
    base = Path(base).resolve()
    if base.is_relative_to(root) or root.is_relative_to(base):
        raise ValueError("原始目录与清单目录必须分开。")
    scope = digest(
        json.dumps([os.path.normcase(str(root)), os.path.normcase(str(workspace))])
    )
    home = base / ("formats-" + scope if discover else scope)
    cards = home / "cards"
    if cards.resolve() != cards or home.resolve() != home:
        raise ValueError("清单目录不能是链接。")
    home.mkdir(parents=True, exist_ok=True)
    budget = Budget()
    planner = None
    if discover:
        from format_agent import Planner

        from wasm_parser import Parsers

        parsers = Parsers(parser_dir, root, budget)
        planner = Planner(kb, home, allow_model, refresh, budget, parsers)
    stats = dict(
        files=0,
        skipped=0,
        source_bytes=0,
        cards=0,
        read_bytes=0,
        card_bytes=0,
        structures=0,
        fallbacks=0,
        reused=0,
    )
    state = home / "manifest.json"
    old = (
        json.loads(bounded_read(state, 8 * 1024**2, budget)) if state.is_file() else {}
    )
    if not isinstance(old, dict) or len(old) > 10000:
        raise ValueError("清单格式无效。")
    current = {}
    with tempfile.TemporaryDirectory(dir=home) as scratch:
        staging = Path(scratch)
        for rel, ext, size, count, mark, path, s in inventory(
            root, stats, discover, budget, exclude, large, unknown
        ):
            if len(current) >= 10000:
                raise ValueError("元数据清单超过一万条，请选择子目录。")
            name = digest(rel) + ".txt"
            if discover:
                mark = digest(mark + ("/data-v1" if large and data_only(ext, size) else "/format-v2") + parsers.pins.get(ext, ""))
            prior = old.get(name, {})
            target = cards / name
            rich = ext in HDF
            if (
                not refresh
                and prior.get("mark") == mark
                and not prior.get("fallback")
                and target.is_file()
                and not detached(target.lstat())
                and target.stat().st_size <= 32768
                and hashlib.sha256(bounded_read(target, 32768, budget)).hexdigest()
                == prior["sha"]
            ):
                stats["reused"] += 1
                stats["structures"] += int(prior.get("rich", rich))
                if planner and prior.get("extracted"):
                    planner.stats["extracted"] += 1
                    planner.stats["partial"] += int(prior.get("partial", False))
                stats["card_bytes"] += target.stat().st_size
                if stats["card_bytes"] > 32 * 1024**2:
                    raise ValueError("清单超过 32 MiB，请选择子目录。")
                current[name] = prior
                continue
            body, mode = None, None
            if planner and not rich and path and not (large and data_only(ext, size)):
                body, mode = planner.extract(path, s, ext, stamp)
                rich = mode == "hdf"
                if not body and not rich:
                    planner.stats[mode] += 1
            schema = (
                inspect_file(path, s, stats, budget)
                if rich and budget.hdf_remaining
                else None
            )
            stats["structures"] += int(bool(schema))
            stats["fallbacks"] += int(rich and not schema)
            stem = path.stem if path else Path(rel).parent.name
            terms = label(re.sub(r"[_.-]+", " ", stem))
            title = label(root.name) + " / " + json.dumps(rel, ensure_ascii=False)
            lines = [
                ("格式解析快照 · " if body else "仅元数据快照 · ") + terms,
                title,
                f"格式 {ext.upper()} · 文件数 {count} · 合计 {size} 字节",
            ]
            if schema:
                lines.append(schema[:4200])
                if len(schema) > 4200:
                    lines.append("部分字段已省略")
            elif rich:
                lines.append("未解析结构，仅登记文件。")
            if body:
                lines.append(
                    "文件开头节选，可能省略记录或字段。"
                    + (
                        "字节从 0 开始，不含结束位置。扩展 SHA-256 " + parsers.pins[ext]
                        if mode.startswith("wasm")
                        else "行列号从 1 开始。"
                    )
                )
                lines.append(body)
            else:
                lines.append("未索引数据值。")
                if mode in (
                    "wasm_failed",
                    "binary",
                    "no_boundary",
                    "unreadable",
                    "abstained",
                    "budget",
                ):
                    lines.append(
                        {
                            "wasm_failed": "本地扩展未通过校验或超出资源限制。",
                            "binary": "未识别二进制布局或编码。",
                            "no_boundary": "有限样本中没有可用的记录边界。",
                            "unreadable": "读取失败，将在下次扫描重试。",
                            "abstained": "格式分析未找到可靠的提取方式。",
                            "budget": "本轮读取预算不足，等待下次扫描。",
                        }[mode]
                    )
            lines.append("下列版本仅用于检测文件属性变化，不是原件哈希。")
            lines.append("属性版本 " + mark)
            payload = ("\n".join(lines) + "\n").encode()
            if stats["card_bytes"] + len(payload) > 32 * 1024**2:
                raise ValueError("清单超过 32 MiB，请选择子目录。")
            if len(payload) > 32768:
                raise ValueError("元数据记录过长。")
            budget.charge(len(payload))
            (staging / name).write_bytes(payload)
            stats["card_bytes"] += len(payload)
            current[name] = dict(
                mark=mark,
                sha=hashlib.sha256(payload).hexdigest(),
                fallback=(rich and not schema)
                or mode in ("unreadable", "budget", "wasm_failed"),
                rich=rich,
                extracted=bool(body),
                partial=bool(mode and mode.endswith("-partial")),
            )
        if not current and not old and not discover:
            raise ValueError("目录中没有可登记的文件。")
        cards.mkdir(exist_ok=True)
        with os.scandir(cards) as items:
            for item in items:
                budget.charge(ops=0, entries=1)
                if (
                    item.name not in old
                    and item.name not in current
                    or detached(item.stat(follow_symlinks=False))
                    or not item.is_file(follow_symlinks=False)
                ):
                    raise ValueError("清单目录中出现未知文件或链接，已停止更新。")
        manifest = json.dumps(current).encode("utf8")
        if len(manifest) > 8 * 1024**2:
            raise ValueError("清单超过大小限制。")
        budget.charge(len(manifest))
        for item in staging.iterdir():
            budget.charge()
            item.replace(cards / item.name)
        for name in old.keys() - current.keys():
            if (
                len(name) == 68
                and name.endswith(".txt")
                and all(c in "0123456789abcdef" for c in name[:64])
            ):
                budget.charge()
                (cards / name).unlink(missing_ok=True)
        tmp = staging / "manifest.json"
        tmp.write_bytes(manifest)
        tmp.replace(state)
    return dict(
        stats,
        agent=dict(planner.stats) if planner else None,
        resources=budget.report(),
        directory=str(cards),
        cards=len(current),
        removed=len(old.keys() - current.keys()),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument(
        "--discover",
        action="store_true",
        help="catalog otherwise unsupported files using bounded local parsers",
    )
    parser.add_argument(
        "--planner-kb",
        type=Path,
        help="enable the built-in model via an explicit trusted kb executable",
    )
    parser.add_argument("--parser-dir", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            build(
                args.root,
                args.output,
                refresh=args.refresh,
                discover=args.discover,
                parser_dir=args.parser_dir,
                kb=args.planner_kb.resolve(strict=True) if args.planner_kb else None,
                allow_model=bool(args.planner_kb),
            )
        )
    )
