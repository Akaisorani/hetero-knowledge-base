"""On-demand evidence fusion. The caller supplies only explicitly selected sources."""

from datetime import datetime, timezone
import hashlib
import json
import queue
import re
import threading
import time
from urllib.parse import urljoin, urlsplit

if __package__:
    from .wiki_transport import Client, Failure
else:
    from wiki_transport import Client, Failure


_TOOLS = {("search", "read"), ("wiki_search", "wiki_read"),
          ("search_pages", "get_page"), ("search_knowledge", "get_evidence")}
_SLOTS = threading.BoundedSemaphore(32)


def _label(value, limit):
    return (isinstance(value, str) and 0 < len(value) <= limit and value.isprintable()
            and value == value.strip())


def validate(config):
    """Normalize a host-authorized configuration. Never pass raw LLM output here."""
    if not isinstance(config, dict) or config.get("template") not in (
            "wiki.rest", "wiki.mcp", "wiki.mediawiki"):
        raise ValueError("unsupported wiki template")
    cfg = config.copy()
    fields = {"template", "endpoint", "token_env", "timeout_ms", "scope"}
    for key, value in dict(version=1, capabilities=["search"], retention="online", share=False).items():
        if cfg.get(key, value) != value:
            raise ValueError("invalid online-only wiki policy")
        fields.add(key)
    endpoint = cfg.get("endpoint")
    if (not _label(endpoint, 2048) or not endpoint.isascii() or
            any(c in endpoint for c in "\\@?# ")):
        raise ValueError("invalid wiki endpoint")
    url = urlsplit(endpoint)
    if (not url.hostname or url.port == 0 or url.path.startswith("//")
            or not (url.scheme == "https" or (url.scheme == "http"
                    and url.hostname in {"localhost", "127.0.0.1", "::1"}))):
        raise ValueError("wiki endpoint requires HTTPS or loopback HTTP")
    if "token_env" in cfg and not (_label(cfg["token_env"], 128)
                                   and re.fullmatch(r"HKB_(WIKI|CONNECTOR)_[A-Z0-9_]+", cfg["token_env"])):
        raise ValueError("use a dedicated HKB_WIKI_ or HKB_CONNECTOR_ token reference")
    if "scope" in cfg and not _label(cfg["scope"], 256):
        raise ValueError("invalid wiki scope")
    timeout = cfg.setdefault("timeout_ms", 3000)
    if type(timeout) is not int or not 50 <= timeout <= 30000:
        raise ValueError("invalid wiki timeout")
    if cfg["template"] == "wiki.mediawiki" and not re.fullmatch(r"0|[1-9][0-9]{0,8}", cfg.get("scope", "0")):
        raise ValueError("use a single MediaWiki namespace number as scope")
    if cfg["template"] == "wiki.mcp":
        fields.update(["search_tool", "read_tool"])
        pair = cfg.setdefault("search_tool", "search"), cfg.setdefault("read_tool", "read")
        if not all(isinstance(name, str) for name in pair) or pair not in _TOOLS:
            raise ValueError("unsupported wiki tool pair")
        if pair[0] == "search_knowledge" and "scope" in cfg:
            raise ValueError("HKB MCP scope is determined by the device credential")
    if cfg.keys() - fields:
        raise ValueError("unsupported wiki configuration fields")
    return cfg


def _binding(config):
    selected = {k: config[k] for k in
                ("template", "endpoint", "token_env", "scope", "read_tool", "search_tool") if k in config}
    return hashlib.sha256(json.dumps(selected, sort_keys=True).encode()).hexdigest()


def _identifier(value):
    value = str(value) if type(value) is int else value
    if not _label(value, 256) or value in (".", "..") or any(c in value for c in "\\/%"):
        raise Failure("invalid_response")
    return value


def _locator(config, url):
    if not _label(url, 2048) or "\\" in url:
        return None
    endpoint = urlsplit(config["endpoint"])
    value = urljoin(config["endpoint"], url)
    parts = urlsplit(value)
    if parts.scheme == endpoint.scheme and parts.netloc == endpoint.netloc:
        return value
    return None


def _evidence(source_id, cfg, row, *, full=False):
    if cfg.get("scope") is not None and cfg["scope"] != row.get("scope"):
        raise Failure("denied")
    object_id = _identifier(row.get("object_id", row.get("id")))
    revision = row.get("revision", row.get("file_version"))
    if revision is not None:
        if type(revision) is int:
            revision = str(revision)
        if not _label(revision, 256):
            raise Failure("invalid_response")
    title = row.get("title") or row.get("file_name") or object_id
    if not _label(title, 1024):
        raise Failure("invalid_response")
    text = row.get("text", row.get("content"))
    excerpt = row.get("excerpt", row.get("snippet", text or ""))
    if not isinstance(excerpt, str) or (text is not None and not isinstance(text, str)):
        raise Failure("invalid_response")
    ref = dict(source_id=source_id, object_id=object_id, revision=revision)
    item = dict(**ref, kind="online", title=title, excerpt=excerpt[:2048],
                locator=_locator(cfg, row.get("locator", row.get("url"))),
                verified_at_utc=datetime.now(timezone.utc).isoformat(),
                citation=dict(**ref, binding=_binding(cfg)))
    if full:
        item.update(text=(text or excerpt)[:65536], truncated=len(text or excerpt) > 65536)
    return item


def _lookup(client, source_id, query, limit):
    data = client.fetch(query, limit)
    if isinstance(data, dict):
        data = data.get("results", data.get("citations", data.get("items")))
    if not isinstance(data, list):
        raise Failure("invalid_response")
    unique = {}
    for row in data[:limit]:
        item = _evidence(source_id, client.config, row)
        unique.setdefault(item["object_id"], item)
    return list(unique.values())


def _fetch(sources, tokens, operation, local=None):
    # Bound wall time even if a DNS lookup stalls or the peer trickles bytes.
    # A process-wide slot stays occupied until the actual request has finished.
    results = {}
    pending = {}
    ready = queue.Queue()

    def run(source_id, cfg, deadline):
        try:
            token = None if tokens is None else tokens.get(source_id)
            client = Client(cfg, deadline, token, allow_env=tokens is None)
            output = "ok", operation(client, source_id)
        except Failure as error:
            output = str(error), None
        except TimeoutError:
            output = "timeout", None
        except OSError:
            output = "unavailable", None
        except Exception:
            # Never include upstream content, credentials or raw exceptions in diagnostics.
            output = "invalid_response", None
        finally:
            _SLOTS.release()
        ready.put((source_id, time.monotonic(), output))

    if len(sources) > 16:
        raise ValueError("select up to 16 online sources")
    for source_id, config in sources.items():
        if not _label(source_id, 256):
            raise ValueError("invalid online source identifier")
        try:
            cfg = validate(config)
        except ValueError:
            results[source_id] = "invalid_config", None
            continue
        if not _SLOTS.acquire(blocking=False):
            results[source_id] = "busy", None
            continue
        pending[source_id] = time.monotonic() + cfg["timeout_ms"] / 1000
        threading.Thread(target=run, args=(source_id, cfg, pending[source_id]), daemon=True).start()

    if local is not None:
        try:
            rows = local()["evidence"]
            if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
                raise ValueError("invalid local evidence")
            results[None] = "ok", rows
        except Exception:
            results[None] = "unavailable", None

    while pending:
        try:
            key, finished, output = ready.get(timeout=max(0, min(pending.values()) - time.monotonic()))
            if key in pending:
                results[key] = output if finished <= pending.pop(key) else ("timeout", None)
        except queue.Empty:
            for key, deadline in list(pending.items()):
                if deadline <= time.monotonic():
                    results[key] = "timeout", None
                    del pending[key]
    return results


def search(sources, query, *, local=None, limit=10, tokens=None):
    """Fuse results by within-source rank, independent of latency or score ranges."""
    if not isinstance(query, str) or not query.strip() or len(query.encode("utf-8")) > 4096:
        raise ValueError("invalid online query")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("invalid online search limit")
    results = _fetch(sources, tokens, lambda c, key: _lookup(c, key, query, limit), local)
    reports = []
    ranked = []
    for source_id in ([None] if local is not None else []) + list(sources):
        status, rows = results[source_id]
        reports.append(dict(id=source_id if source_id is not None else "local",
                            kind="online" if source_id is not None else "local",
                            status=status, count=len(rows or [])))
        if rows:
            ranked.extend(enumerate(rows[:limit]))
    ranked.sort(key=lambda pair: pair[0])
    return dict(evidence=[item for _, item in ranked[:limit]], sources=reports,
                partial=any(r["status"] != "ok" for r in reports))


def read(sources, citation, *, tokens=None):
    """Reauthorize by fetching again. Never attest to changed or unversioned text."""
    if not isinstance(citation, dict):
        return {"status": "invalid_reference"}
    key = citation.get("source_id")
    if not _label(key, 256) or key not in sources:
        return {"status": "denied"}
    try:
        object_id = _identifier(citation.get("object_id"))
    except Failure:
        return {"status": "invalid_reference"}
    revision = citation.get("revision")
    if revision is not None and not _label(revision, 256):
        return {"status": "invalid_reference"}

    def resolve(client, source_id):
        if citation.get("binding") != _binding(client.config):
            raise Failure("source_changed")
        row = client.fetch(ref=dict(object_id=object_id, revision=revision))
        item = _evidence(source_id, client.config, row, full=True)
        if item["object_id"] != object_id:
            raise Failure("invalid_response")
        if revision is None or item["revision"] is None:
            item["status"] = "current_only"
        elif item["revision"] != revision:
            item["status"] = "changed"
        else:
            item["status"] = "current"
        return item

    status, item = _fetch({key: sources[key]}, tokens, resolve)[key]
    return item or {"status": status}
