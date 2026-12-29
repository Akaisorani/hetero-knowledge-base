"""One-shot transports for explicitly authorized, read-only online sources."""

import html
import http.client
import json
import os
import re
import time
from urllib.parse import quote, urlencode, urlsplit


class Failure(Exception):
    """Only fixed status codes may cross the online source boundary."""


VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
MAX_RESPONSE = 2 * 1024 * 1024


def _sse(data):
    # Streamable HTTP permits notifications before the response. Never dispatch
    # server requests, elicit input, sample, or fetch any advertised resources.
    event = []
    for line in data:
        if line.startswith(b"data:"):
            event.append(line[5:].lstrip(b" "))
        elif not line and event:
            message = json.loads(b"\n".join(event))
            event.clear()
            if "id" in message and "method" not in message:
                return message
    raise Failure("invalid_response")


def _chunks(response, deadline):
    remaining = MAX_RESPONSE
    while True:
        chunk = response.read1(min(16384, remaining + 1))
        if time.monotonic() > deadline:
            raise Failure("timeout")
        if not chunk:
            if response.length:
                raise Failure("invalid_response")
            return
        remaining -= len(chunk)
        if remaining < 0:
            raise Failure("oversized")
        yield chunk


def _lines(chunks):
    line = bytearray()
    for chunk in chunks:
        parts = chunk.split(b"\n")
        for part in parts[:-1]:
            line.extend(part)
            yield bytes(line).rstrip(b"\r")
            line.clear()
        line.extend(parts[-1])


class Client:
    def __init__(self, config, deadline, token=None, *, allow_env=False):
        self.config = config
        self.endpoint = urlsplit(config["endpoint"])
        self.deadline = deadline
        self.headers = {
            "Accept": "application/json",
            "User-Agent": "HeteroKB/1.0 (read-only wiki connector)",
            "Cache-Control": "no-store",
        }
        if "token_env" in config:
            if allow_env:
                token = os.environ.get(config["token_env"])
            if not token:
                raise Failure("denied")
        if token is not None:
            if not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,8192}", token):
                raise Failure("denied")
            self.headers["Authorization"] = "Bearer " + token

    def request(self, path="", params=None, body=None):
        budget = self.deadline - time.monotonic()
        if budget <= 0:
            raise Failure("timeout")
        # No cookies, automatic redirects, proxy credentials, retries, or use of
        # locators received in response bodies. The origin is fixed by config.
        factory = (http.client.HTTPSConnection if self.endpoint.scheme == "https"
                   else http.client.HTTPConnection)
        conn = factory(self.endpoint.hostname, self.endpoint.port, timeout=budget)
        target = self.endpoint.path.rstrip("/") + path if path else self.endpoint.path or "/"
        if params:
            target += "?" + urlencode(params)
        payload = None if body is None else json.dumps(body).encode()
        try:
            conn.request("GET" if body is None else "POST", target, payload, self.headers)
            with conn.getresponse() as response:
                if response.status in (401, 403):
                    raise Failure("denied")
                if response.status == 404:
                    raise Failure("missing")
                if response.status == 429:
                    raise Failure("rate_limited")
                if 300 <= response.status < 400:
                    raise Failure("redirect")
                if response.status not in (200, 202, 204):
                    raise Failure("unavailable")
                if body and body["method"] == "notifications/initialized":
                    return
                if body and body["method"] == "initialize":
                    session = response.getheader("Mcp-Session-Id")
                    if session is not None:
                        if not re.fullmatch(r"[!-~]{1,1024}", session):
                            raise Failure("invalid_response")
                        self.headers["Mcp-Session-Id"] = session
                chunks = _chunks(response, self.deadline)
                mime = response.headers.get_content_type()
                if body and mime == "text/event-stream":
                    return _sse(_lines(chunks))
                if mime != "application/json" and not mime.endswith("+json"):
                    raise Failure("invalid_response")
                return json.loads(b"".join(chunks))
        finally:
            conn.close()

    def _rpc(self, index, method, params):
        message = dict(jsonrpc="2.0", method=method, params=params)
        if index is not None:
            message["id"] = index
        result = self.request(body=message)
        if index is None:
            return
        if result.get("jsonrpc") != "2.0" or result.get("id") != index:
            raise Failure("invalid_response")
        if "error" in result:
            raise Failure("rpc_error")
        return result["result"]

    def mcp(self, query, limit, ref):
        self.headers.update({"Content-Type": "application/json",
                             "Accept": "application/json, text/event-stream"})
        init = self._rpc(1, "initialize", dict(protocolVersion=VERSIONS[0], capabilities={},
                                               clientInfo=dict(name="HeteroKB", version="1")))
        if init["protocolVersion"] not in VERSIONS or "tools" not in init["capabilities"]:
            raise Failure("unsupported")
        self.headers["MCP-Protocol-Version"] = init["protocolVersion"]
        self._rpc(None, "notifications/initialized", {})
        name = self.config["read_tool" if ref else "search_tool"]
        # Only approved tool pairs can run. The server cannot select other names.
        if name == "search_knowledge":
            args = dict(query=query, limit=min(limit, 30), retrieval_mode="lexical", graph=False)
        elif name == "get_evidence":
            args = dict(object_id=ref["object_id"], file_version=int(ref["revision"]))
        else:
            args = (dict(id=ref["object_id"]) if ref else dict(query=query, limit=limit))
            if "scope" in self.config:
                args["scope"] = self.config["scope"]
        result = self._rpc(2, "tools/call", dict(name=name, arguments=args))
        if result.get("isError"):
            raise Failure("tool_error")
        if "structuredContent" in result:
            return result["structuredContent"]
        parts = result["content"]
        if len(parts) != 1 or parts[0].get("type") != "text":
            raise Failure("invalid_response")
        return json.loads(parts[0]["text"])

    def mediawiki(self, query, limit, ref):
        def api(**params):
            msg = self.request(params=dict(action="query", format="json", formatversion=2, **params))
            if "error" in msg:
                raise Failure("api_error")
            return msg["query"]

        namespace = self.config.get("scope", "0")
        if ref:
            ids = ref["object_id"]
            if not re.fullmatch("[0-9]+", ids):
                raise Failure("invalid_reference")
            options = dict(rvprop="ids|content", rvslots="main")
        else:
            # pageids is limited to 50 for ordinary MediaWiki accounts.
            limit = min(limit, 50)
            hits = api(list="search", srsearch=query, srnamespace=namespace,
                       srlimit=limit, srprop="snippet|timestamp")["search"]
            if not hits:
                return []
            ids = "|".join(str(int(hit["pageid"])) for hit in hits[:limit])
            options = dict(rvprop="ids|timestamp")
        pages = api(pageids=ids, prop="info|revisions", inprop="url", **options)["pages"]
        data = {page["pageid"]: page for page in pages if not page.get("missing")}

        def document(page, hit=None):
            if str(page["ns"]) != namespace:
                raise Failure("denied")
            version = page["revisions"][0]
            doc = dict(id=page["pageid"], title=page["title"], locator=page["fullurl"],
                       scope=namespace, revision=version["revid"])
            if hit is None:
                doc["text"] = version["slots"]["main"]["content"]
            else:
                doc["excerpt"] = html.unescape(re.sub(r"<[^>]*>", "", hit["snippet"]))
                # A hit in a stale search index cannot attest to a newer revision.
                if hit.get("timestamp") != version["timestamp"]:
                    doc["revision"] = None
            return doc

        if ref:
            if int(ids) not in data:
                raise Failure("missing")
            return document(data[int(ids)])
        return [document(data[h["pageid"]], h) for h in hits[:limit] if h["pageid"] in data]

    def fetch(self, query=None, limit=None, ref=None):
        if self.config["template"] == "wiki.mcp":
            return self.mcp(query, limit, ref)
        if self.config["template"] == "wiki.mediawiki":
            return self.mediawiki(query, limit, ref)
        params = {}
        if "scope" in self.config:
            params["scope"] = self.config["scope"]
        if ref:
            return self.request("/pages/" + quote(ref["object_id"], safe=""), params)
        return self.request("/search", dict(params, q=query, limit=limit))
