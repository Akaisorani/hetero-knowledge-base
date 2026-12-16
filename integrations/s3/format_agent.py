"""Generate a restricted Python expression and interpret it over bounded records.

No evaluation of Python code. The output can only contain spans of the input.
"""

import ast
from collections import Counter
import hashlib
import json
from parser_limits import Budget, SAMPLE, bounded_read, sample_window
from pathlib import Path
import re
import subprocess
import time
import tempfile

DELIMS = "|,;:=\t"
MAX_READ = 16 * 1024 * 1024
MAX_CALLS = 4
# Native document formats, opt-in media and sidecars remain in their original scope.
NATIVE = set(
    "md markdown pdf docx pptx xlsx csv tsv ris bib ipynb txt rs py sql tex json jsonl c cpp cc h hpp java js ts png jpg jpeg webp mp4 m4v mov webm mkv wav mp3 m4a aac flac ogg opus srt vtt".split()
)
DENY = set(
    "pem key p12 pfx kdbx keystore env cer crt der gpg ppk asc ovpn jks sqlite sqlite3 db db3 wal shm dll exe sys msi com scr ps1 bat cmd lnk url reg bin bak tmp log cache lock zip tar gz rar 7z iso vhd vhdx onnx safetensors pkl pickle pt pth class jar pyc".split()
)
SENSITIVE = re.compile(
    r"(?i)(?:^|[._ -])(?:id_rsa|id_ed25519|passwords?|passwd|oauth|auth|secrets?|credentials?|cookies?|tokens?|api[_-]?key|private[_-]?key|wallet|session|config|kubeconfig|netrc|login)(?:[._ -]|$)"
)
LEAK = re.compile(
    rb"(?i)-----BEGIN [^-]{0,60}PRIVATE KEY|(?:passwd|password|api[_-]?key|access[_-]?key|token|secret|authorization)\s*[=:]|bearer\s+[a-z0-9._-]+|(?:sk-|AKIA|LTAI)[a-z0-9_-]{14,}"
)


def eligible(name, ext):
    return (
        ext not in NATIVE
        and ext not in DENY
        and not SENSITIVE.search(name)
        and re.fullmatch(r"[a-z0-9][a-z0-9_+-]{0,23}", ext) is not None
    )


def sketch(rows):
    def mask(row):
        # Do not pass identifiers, numbers or arbitrary punctuation to the LLM.
        s = re.sub(
            r"[^\W\d]+|\d+|[^\w]",
            lambda m: "Q"
            if m[0] == '"'
            else m[0]
            if m[0] in DELIMS + "[]{}()<>/- "
            else "N"
            if m[0].isdecimal()
            else "A",
            row[:256],
        )
        return re.sub(r"A+", "A", s)[:96]

    return [mask(row) for _, row in rows[:12]]


def split_quoted(row, sep):
    # Return original spans, including escaped quotes. Never evaluate field values.
    fields = []
    start = i = 0
    quoted = False
    while i < len(row):
        if row[i] == '"':
            if quoted and row[i : i + 2] == '""':
                i += 2
                continue
            if not quoted and i != start:
                raise ValueError("opening quote")
            if quoted and i + 1 < len(row) and row[i + 1] != sep:
                raise ValueError("closing quote")
            quoted = not quoted
        elif row[i] == sep and not quoted:
            fields.append(row[start:i])
            start = i + 1
        i += 1
    if quoted:
        raise ValueError("partial quote")
    fields.append(row[start:])
    return fields


def family(ext, rows, nul):
    """Generalize only rectangular records with a header and stable column types."""
    if len(rows) < 3:
        return
    for sep in DELIMS:
        if sep not in rows[0][1]:
            continue
        try:
            table = [split_quoted(r, sep) for _, r in rows]
        except ValueError:
            continue
        width = len(table[0])
        if not 2 <= width <= 32 or any(len(row) != width for row in table):
            continue
        # Scope to this source, extension, exact header, quoting and value classes.
        classes = [
            sorted(
                {
                    ("q" if v.startswith('"') else "")
                    + (
                        "t"
                        if any(c.isalpha() for c in v)
                        else "n"
                        if v.strip()
                        else "e"
                    )
                    for v in column
                }
            )
            for column in zip(*table[1:])
        ]
        return hashlib.sha256(
            json.dumps([3, ext, nul, rows[0][1], sep, classes]).encode()
        ).hexdigest(), sep


def transferable(code, sep):
    tree = ast.parse(code.strip(), mode="eval").body
    return (
        isinstance(tree, ast.Call)
        and isinstance(tree.func, ast.Name)
        and tree.func.id in ("fields", "quoted")
        and len(tree.args) == 3
        and isinstance(tree.args[0], ast.Call)
        and isinstance(tree.args[0].func, ast.Name)
        and tree.args[0].func.id == "lines"
        and isinstance(tree.args[1], ast.Constant)
        and tree.args[1].value == sep
    )


def local_code(rows):
    if any('"' in row for _, row in rows):
        for sep in DELIMS:
            try:
                table = [split_quoted(r, sep) for _, r in rows]
            except ValueError:
                continue
            width = len(table[0])
            if 2 <= width <= 32 and all(len(r) == width for r in table):
                return f"quoted(lines(), {sep!r}, {list(range(width))})"
        return "lines()"
    for sep in DELIMS:
        widths = Counter(r.count(sep) + 1 for _, r in rows if sep in r)
        if widths:
            width, count = widths.most_common(1)[0]
            if 2 <= width <= 32 and count == len(rows):
                columns = list(range(width))
                if width * count > 128:
                    # Prefer identifiers and textual columns to repeated measurements.
                    values = [r.split(sep) for _, r in rows[1:]]
                    columns = [
                        c
                        for c in columns
                        if c == 0
                        or any(any(ch.isalpha() for ch in row[c]) for row in values)
                    ]
                    if len(columns) * count > 128:
                        return "lines()"
                return f"fields(lines(), {sep!r}, {columns})"
    return "lines()"


def interpret(code, rows):
    """Execute only literal selectors. No globals, attribute lookups or Python calls."""
    if type(code) is not str or not code.isascii() or len(code) > 384 or "#" in code:
        raise ValueError("program")
    expr = ast.parse(code.strip(), mode="eval").body

    def run(node, depth):
        if (
            depth > 4
            or type(node) is not ast.Call
            or type(node.func) is not ast.Name
            or node.keywords
        ):
            raise ValueError("syntax")
        name = node.func.id
        args = node.args
        if name == "lines" and not args:
            return rows
        if name == "metadata" and not args and depth == 0:
            return None
        if len(args) < 2 or type(args[1]) is not ast.Constant:
            raise ValueError("operands")
        source = run(args[0], depth + 1)
        delim = args[1].value
        if name == "skip" and len(args) == 2 and type(delim) is int and 1 <= delim <= 8:
            return source[delim:]
        if type(delim) is not str or len(delim) != 1 or delim not in DELIMS:
            raise ValueError("separator")
        if name == "where" and len(args) == 2:
            return [(i, r) for i, r in source if delim in r]
        if (
            name not in ("fields", "quoted")
            or depth
            or len(args) != 3
            or type(args[2]) is not ast.List
        ):
            raise ValueError("operator")
        cols = []
        for index in args[2].elts:
            if (
                type(index) is not ast.Constant
                or type(index.value) is not int
                or not 0 <= index.value <= 31
                or index.value in cols
            ):
                raise ValueError("column")
            cols.append(index.value)
        if not 1 <= len(cols) <= 32:
            raise ValueError("columns")
        selected = []
        for pos, (i, row) in enumerate(source):
            if name == "fields" and '"' in row:
                raise ValueError("use quoted selector")
            fields = split_quoted(row, delim) if name == "quoted" else row.split(delim)
            if len(fields) <= max(cols) or len(fields) < 2:
                raise ValueError("width")
            # Validate the whole bounded sample, including rows outside the LLM sketch.
            # Keep textual fields even if the generated selector overlooks them.
            if pos or len(source) < 2:
                for c, field in enumerate(fields):
                    if c not in cols and any(ch.isalpha() for ch in field):
                        raise ValueError("lost textual field")
            for col in sorted(cols):
                if fields[col].strip():
                    selected.append((f"{i} 列 {col + 1}", fields[col].strip()))
        return selected

    output = run(expr, 0)
    if output is None:
        return None
    if not output or len(set(str(n).split()[0] for n, _ in output)) < max(
        1, len(rows) // 2
    ):
        raise ValueError("insufficient coverage")
    if not any(any(c.isalpha() for c in value) for _, value in output):
        raise ValueError("no text")
    return output


def render(output, nul, truncated):
    lines = []
    size = 0
    for i, text in output:
        line = f"{'记录' if nul else '行'} {i} · {text[:512]}"
        count = len(line.encode())
        if size + count > 8192 or len(lines) >= 128:
            truncated = True
            break
        truncated |= len(text) > 512
        lines.append(line)
        size += count + 1
    return "\n".join(lines), truncated


class Planner:
    def __init__(self, kb, home, allow_model, refresh=False, budget=None, parsers=None):
        self.budget = budget or Budget()
        self.parsers = parsers
        self.kb = kb
        self.home = home
        self.allow_model = allow_model and kb is not None
        self.deadline = None
        self.stats = Counter()
        self.refresh = refresh
        self.fresh = set()

    def ask(self, profile, retry):
        if not self.allow_model or self.stats["calls"] >= MAX_CALLS:
            return None
        if self.deadline is None:
            self.deadline = time.monotonic() + 32
        left = self.deadline - time.monotonic()
        if left < 1:
            return None
        self.stats["calls"] += 1
        raw = json.dumps(dict(profile, retry=retry)).encode()
        p = subprocess.run(
            [str(self.kb), "__format-plan"],
            input=raw,
            capture_output=True,
            timeout=min(left, 15),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if p.returncode or len(p.stdout) > 2048:
            raise ValueError("planner failed")
        reply = json.loads(p.stdout)
        if reply.get("unavailable"):
            self.allow_model = False
            self.stats["unavailable"] += 1
            return None
        return reply["code"]

    def learn(self, key, code, rows):
        if not key or not transferable(code, key[1]):
            return
        path = self.home / (key[0] + ".learned")
        sample = hashlib.sha256(json.dumps(rows).encode()).hexdigest()
        previous = {}
        if path.is_file() and not path.is_symlink():
            try:
                previous = json.loads(bounded_read(path, 1024, self.budget))
                if not isinstance(previous, dict):
                    previous = {}
            except (OSError, ValueError, RecursionError):
                pass
        ready = previous.get("code") == code and (
            previous.get("ready") is True
            or (previous.get("sample") and previous.get("sample") != sample)
        )
        if ready and previous.get("ready") is True and previous.get("code") == code:
            return
        payload = json.dumps(dict(code=code, sample=sample, ready=bool(ready)))
        self.budget.charge(len(payload))
        with tempfile.NamedTemporaryFile(
            mode="w", dir=self.home, encoding="ascii", delete=False
        ) as tmp:
            tmp.write(payload)
        Path(tmp.name).replace(path)
        if ready:
            self.stats["learned"] += 1

    def parse(self, ext, rows, nul, truncated):
        key = family(ext, rows, nul) if not truncated else None
        profile = dict(layout=sketch(rows), nul_records=nul, truncated=truncated)
        signature = hashlib.sha256(
            json.dumps([2, ext, profile], sort_keys=True).encode()
        ).hexdigest()
        cache = self.home / (signature + ".plan")
        if (
            (not self.refresh or signature in self.fresh)
            and cache.is_file()
            and not cache.is_symlink()
            and cache.stat().st_size <= 384
        ):
            try:
                code = bounded_read(cache, 384, self.budget).decode("ascii")
                output = interpret(code, rows)
                if output is None:
                    raise ValueError("empty cache")
                self.learn(key, code, rows)
                self.stats["cached"] += 1
                return output, "cached"
            except (OSError, SyntaxError, ValueError, RecursionError):
                self.stats["rejected"] += 1
        if key and not self.refresh:
            learned = self.home / (key[0] + ".learned")
            if learned.is_file() and not learned.is_symlink():
                try:
                    plan = json.loads(bounded_read(learned, 1024, self.budget))
                    if isinstance(plan, dict) and plan.get("ready") is True:
                        code = plan["code"]
                        output = interpret(code, rows)
                        if output and transferable(code, key[1]):
                            self.stats["transferred"] += 1
                            return output, "transferred"
                except (SyntaxError, OSError, ValueError, KeyError, RecursionError):
                    self.stats["rejected"] += 1
        for retry in (False, True):
            try:
                code = self.ask(profile, retry)
                if code is None:
                    break
                output = interpret(code, rows)
                if output is not None:
                    with tempfile.NamedTemporaryFile(
                        mode="w", dir=self.home, encoding="ascii", delete=False
                    ) as tmp:
                        self.budget.charge(len(code))
                        tmp.write(code)
                    Path(tmp.name).replace(cache)
                    self.fresh.add(signature)
                    self.learn(key, code, rows)
                self.stats["generated"] += int(output is not None)
                return output, "generated"
            except (
                SyntaxError,
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
                RecursionError,
                subprocess.SubprocessError,
                OSError,
            ):
                self.stats["rejected"] += 1
        self.stats["local"] += 1
        try:
            return interpret(local_code(rows), rows), "local"
        except ValueError:
            return interpret("lines()", rows), "local"

    def extract(self, path, s, ext, stamp):
        if self.stats["sample_bytes"] + min(s.st_size, SAMPLE) > MAX_READ:
            return None, "budget"
        try:
            with sample_window(path, s, self.budget) as sample:
                self.stats["sample_bytes"] += len(sample)
                head = sample[:8]
                if head.startswith(b"\x89HDF\r\n\x1a\n"):
                    return None, "hdf"
                if not sample or LEAK.search(sample):
                    return None, "protected"
                if head.startswith(
                    (b"MZ", b"\x7fELF", b"PK\x03\x04", b"%PDF", b"\x1f\x8b", b"\x89PNG")
                ):
                    return None, "binary"
                partial = s.st_size > len(sample)
                wasm = self.parsers and ext in self.parsers.pins
                if wasm:
                    try:
                        body = self.parsers.select(ext, sample)
                    except Exception:
                        return None, "wasm_failed"
                else:
                    nul = sample.find(b"\0") >= 0
                    end = (
                        sample.rfind(b"\0" if nul else b"\n")
                        if partial
                        else len(sample)
                    )
                    if end < 0:
                        return None, "no_boundary"
                    with memoryview(sample)[:end] as view:
                        text = str(view, "utf-8-sig")
            if stamp(path.lstat()) != stamp(s):
                raise OSError("changed")
            if wasm:
                self.stats["wasm"] += 1
                self.stats["extracted"] += 1
                self.stats["partial"] += int(partial)
                return body, "wasm-partial" if partial else "wasm"
            if any(not c.isprintable() and c not in "\t\n\r\0" for c in text):
                return None, "binary"
            if nul and ("\n" in text or text.count("\0") > len(text) // 5):
                return None, "binary"
            records = text.split("\0") if nul else text.splitlines()
            rows = [
                (i, r.strip())
                for i, r in enumerate(records[:256], 1)
                if r.strip() and not r.lstrip().startswith(("#", "//"))
            ]
            if not rows or max(len(r) for _, r in rows) > 4096:
                return None, "no_boundary"
            output, mode = self.parse(ext, rows, nul, partial or len(records) > 256)
            if output is None:
                return None, "abstained"
            body, cut = render(output, nul, partial or len(records) > 256)
            self.stats["extracted"] += 1
            self.stats["partial"] += int(cut)
            return body, mode + ("-partial" if cut else "")
        except UnicodeDecodeError:
            return None, "binary"
        except (OSError, ValueError):
            return None, "unreadable"
