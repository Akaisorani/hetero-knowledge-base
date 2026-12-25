"""Validate enterprise model sessions and isolated GitHub and direct-download plugin markets."""

import argparse
import hashlib
import http.server
import io
import json
import os
import platform
import subprocess
import tempfile
import threading
import time
import urllib.parse
import uuid
import zipfile
from pathlib import Path


def invoke(kb, env, *args, stdin=None, fail=None):
    result = subprocess.run([kb, *map(str, args)], env=env, text=True, input=stdin,
                            capture_output=True, encoding="utf-8", timeout=40)
    assert "test-market-secret" not in result.stdout + result.stderr
    assert "opaque-identity-session" not in result.stdout + result.stderr
    assert "fixture-refresh-" not in result.stdout + result.stderr
    assert "fixture-access-" not in result.stdout + result.stderr
    if fail is not None:
        assert result.returncode and fail in result.stderr, (args, result.stderr)
        return None
    assert result.returncode == 0, (args, result.stderr)
    return json.loads(result.stdout)


class Mock(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send(self, data, code=200, kind="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def js(self, value, code=200):
        self.send(json.dumps(value).encode(), code)

    def do_GET(self):
        market = getattr(self.server, "market", {})
        auth = self.headers.get("Authorization") or self.headers.get("PRIVATE-TOKEN") or self.headers.get("X-Auth-Token")
        if self.path.startswith("/private/"):
            expected = "test-market-secret" if self.path.endswith("/header") else "Bearer test-market-secret"
            if auth != expected:
                return self.js({}, 403)
        elif auth:
            return self.js({}, 401)
        if self.path == "/login":
            return self.send(b"<html>Login</html>", kind="text/html")
        if isinstance(market.get(self.path), str):
            self.send_response(302)
            self.send_header("Location", market[self.path])
            self.end_headers()
            return
        if self.path not in market:
            return self.js({}, 404)
        value = market[self.path]
        if isinstance(value, bytes):
            return self.send(value, kind="application/octet-stream")
        return self.js(value)

    def do_POST(self):
        state = self.server.auth
        body = self.rfile.read(int(self.headers["Content-Length"]))
        assert self.headers.get("User-Agent") == "example-model-client"
        body = (json.loads(body) if self.headers["Content-Type"] == "application/json"
                else dict(urllib.parse.parse_qsl(body.decode())))
        state["requests"].append(self.path)
        base = f"http://127.0.0.1:{self.server.server_port}"
        if self.path == "/exchange":
            assert body == {"session": "opaque-identity-session", "audience": base + "/v1/chat/completions"}
            return self.issue()
        if self.path == "/device":
            assert body == {"client_id": "test-client", "scope": "inference offline_access"}
            return self.js({"device_code": "fixture-device", "user_code": "DEMO-CODE",
                            "verification_uri": base + "/verify", "expires_in": 20, "interval": 1})
        if self.path == "/oauth/token" and body["grant_type"].endswith(":device_code"):
            assert body["device_code"] == "fixture-device" and body["client_id"] == "test-client"
            if not state["device_pending"]:
                state["device_pending"] = True
                return self.js({"error": "authorization_pending"}, 400)
            return self.issue()
        if self.path in ("/refresh", "/oauth/token"):
            assert body["refresh_token"] == f"fixture-refresh-{state['generation']}"
            if self.path == "/refresh":
                assert body["audience"] == base + "/v1/chat/completions"
            else:
                assert body["grant_type"] == "refresh_token"
            if state["revoked"]:
                return self.js({"error": "invalid_grant"}, 401)
            return self.issue()
        if self.path in ("/revoke", "/oauth/revoke"):
            assert (body.get("refresh_token") or body.get("token")) == f"fixture-refresh-{state['generation']}"
            state["revoked"] = True
            return self.send(b"")
        if self.path == "/v1/chat/completions":
            expected = f"fixture-access-{state['generation']}"
            if state["mode"] == "session_exchange":
                assert self.headers.get("X-Auth-Token") == expected
                assert self.headers.get("Authorization") is None
            else:
                assert self.headers.get("Authorization") == f"Bearer {expected}"
                assert self.headers.get("X-Auth-Token") is None
            assert self.headers.get("Accept") == "text/event-stream"
            assert body["model"] == "enterprise-test" and body["stream"] is True
            if state["reject_next"]:
                state["reject_next"] = False
                return self.js({}, 401)
            fragments = [
                {"choices": [{"index": 0, "delta": {"content": '{"ok":'}, "finish_reason": None}]},
                {"choices": [{"index": 0, "delta": {"content": "true}"}, "finish_reason": None}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            ]
            output = "".join("data: " + json.dumps(event) + "\r\n\r\n" for event in fragments)
            if not state["truncate"]:
                output += "data: [DONE]\r\n\r\n"
            return self.send(output.encode(), kind="text/event-stream")
        return self.js({}, 404)

    def issue(self):
        self.server.auth["generation"] += 1
        number = self.server.auth["generation"]
        return self.js({"access_token": f"fixture-access-{number}",
                        "refresh_token": f"fixture-refresh-{number}", "expires_in": self.server.auth["lifetime"]})


def verify_auth(kb, root, server, url, env):
    path = root / "company-model.json"
    env = dict(env, KB_ENTERPRISE_MODEL_CONFIG=str(path))
    for mode, auth in [
        ("session_exchange", dict(exchange_url=url + "/exchange", refresh_url=url + "/refresh", revoke_url=url + "/revoke")),
        ("oauth_device", dict(client_id="test-client", scope="inference offline_access",
                              device_url=url + "/device", token_url=url + "/oauth/token", revoke_url=url + "/oauth/revoke")),
    ]:
        state = dict(mode=mode, generation=0, requests=[], revoked=False,
                     reject_next=True, device_pending=False, truncate=False, lifetime=60)
        server.auth = state
        config = dict(api_url=url + "/v1", model="enterprise-test", stream=True,
                      user_agent="example-model-client", auth=dict(type=mode, **auth))
        path.write_text(json.dumps(config), encoding="utf-8")
        try:
            assert not invoke(kb, env, "llm-auth", "status")["signed_in"]
            assert invoke(kb, env, "llm-auth", "login",
                          stdin="opaque-identity-session" if mode == "session_exchange" else None)["signed_in"]
            assert invoke(kb, env, "llm-config", "--mode", "test")["connected"]
            assert state["generation"] == 2 and state["requests"].count("/v1/chat/completions") == 2
            state["truncate"] = True
            invoke(kb, env, "llm-config", "--mode", "test", fail="incomplete chat event stream")
            state["truncate"] = False
            path.write_text(json.dumps(dict(config, model="other-model")), encoding="utf-8")
            count = len(state["requests"])
            invoke(kb, env, "llm-config", "--mode", "test", fail="configuration changed")
            assert len(state["requests"]) == count
            path.write_text(json.dumps(config), encoding="utf-8")
            state["lifetime"] = 1
            assert invoke(kb, env, "llm-auth", "refresh")["signed_in"] and state["generation"] == 3
            time.sleep(1.1)
            state["lifetime"] = 60
            assert invoke(kb, env, "llm-config", "--mode", "test")["connected"] and state["generation"] == 4
            state["revoked"], state["reject_next"] = True, True
            invoke(kb, env, "llm-config", "--mode", "test", fail="sign in again")
            assert state["generation"] == 4
            assert invoke(kb, env, "llm-auth", "revoke")["signed_in"] is False and state["revoked"]
            count = len(state["requests"])
            invoke(kb, env, "llm-config", "--mode", "test", fail="llm-auth login")
            assert len(state["requests"]) == count
        finally:
            invoke(kb, env, "llm-auth", "forget")
        print(f"PASS {mode} login, binding, SSE, renewal, and revocation", flush=True)


def package(example, version, snapshot, bad_entry=False):
    entry = example.name
    memory = io.BytesIO()
    manifest = dict(version=1, id="demo.handbook", release=version, source_protocol=1,
                    entry=entry, requires_host=">=0.9.9, <2.0.0", permission="trusted_current_user")
    with zipfile.ZipFile(memory, "w") as archive:
        archive.writestr("plugin.json", json.dumps(manifest))
        archive.writestr("snapshot.json", json.dumps(snapshot))
        archive.write(example, entry)
        if bad_entry:
            archive.writestr("../escape.txt", "synthetic invalid package")
    return memory.getvalue()


def record(id, revision, text):
    return dict(object=dict(id=id, revision=revision, title=id, locator=f"handbook://{id}",
                            media_type="text/markdown"), text=text)


def verify_direct(kb, root, routes, url, env, catalog, assets):
    home = root / "direct-market"
    first, second = [dict(entry, repository="org/team/tools", download_url=url + "/private/" + entry["asset"])
                     for entry in catalog[:2]]
    plugin = first["id"]
    routes["/private/catalog"] = routes["/private/header"] = dict(version=1, releases=[first, second])
    for i, entry in enumerate([first, second]):
        routes["/private/" + entry["asset"]] = "/private/asset" + str(i)
        routes["/private/asset" + str(i)] = assets[i]
    private = url + "/private/catalog"
    invoke(kb, env, "plugin", "search", private, fail="403")
    invoke(kb, env, "plugin", "search", url + "/login", fail="returned HTML")
    auth = dict(env, KB_PLUGIN_MARKET_ORIGIN=url, KB_PLUGIN_MARKET_TOKEN="test-market-secret")
    invoke(kb, dict(auth, KB_PLUGIN_MARKET_ORIGIN=url+"1"), "plugin", "search", private, fail="403")
    for mode in ("private-token", "x-auth-token"):
        assert len(invoke(kb, dict(auth, KB_PLUGIN_MARKET_AUTH=mode), "plugin", "search", url + "/private/header")) == 2
    assert len(invoke(kb, auth, "plugin", "search", private)) == 2
    invoke(kb, auth, "plugin", "install", home, private, plugin, first["release"], first["sha256"])
    routes["/private/asset1"] = b"tampered"
    invoke(kb, auth, "plugin", "install", home, private, plugin, second["release"], fail="digest mismatch")
    routes["/private/asset1"] = assets[1]
    invoke(kb, auth, "plugin", "install", home, private, plugin, second["release"])
    assert invoke(kb, auth, "plugin", "rollback", home, plugin)["active"] == first["release"]
    assert "test-market-secret" not in (home / "registry.json").read_text(encoding="utf-8")
    routes["/private/asset1"] = "http://127.0.0.1:1/file"
    invoke(kb, auth, "plugin", "install", root / "redirect", private, plugin, second["release"], fail="unsafe plugin redirect")
    local = root / "catalog.json"
    relative = "dist/" + first["asset"]
    (root / "dist").mkdir()
    (root / relative).write_bytes(assets[0])
    for link in ("../bad.zip", "/abs.zip", "file:///tmp/bad.zip", "https://example.org/file?token=aaa",
                 "http://example.org/file", "//example.org/file", "https://a:b@example.org/file"):
        local.write_text(json.dumps(dict(version=1, releases=[dict(first, download_url=link)])))
        invoke(kb, env, "plugin", "search", local, fail="plugin")
    offline = dict(version=1, releases=[dict(first, download_url=relative)])
    local.write_text(json.dumps(offline))
    invoke(kb, env, "plugin", "install", root / "offline", local, plugin, first["release"])
    routes["/public/catalog"] = offline
    routes["/public/" + relative] = assets[0]
    invoke(kb, env, "plugin", "install", root / "public", url + "/public/catalog", plugin, first["release"])
    print("PASS direct market, read tokens, redirects, local and remote assets, tampering, upgrade and rollback")


def verify_market(kb, example, root, server, url, env, desktop):
    first = record("decision", "r1", "Orange adapter uses three retries.")
    deleted = record("obsolete", "r1", "Obsolete meeting announcement.")
    second = record("decision", "r2", "Orange adapter uses seven retries.")
    extra = [record(f"page-{i}", "r1", f"Filler record {i}.") for i in range(64)]
    snapshots = [
        dict(snapshot="s1", active=[first, deleted, *extra], history=[]),
        dict(snapshot="s2", active=[second, *extra], history=[first], previous="s1", removed=["obsolete"]),
    ]
    roots = "/repos/demo/handbook"
    catalog = []
    catalog_platform = f"{platform.system().lower()}-{platform.machine().lower().replace('amd64', 'x86_64')}"
    routes = server.market = {}
    for index in range(1, 4):
        version = f"1.0.{index}"
        data = package(example, version, snapshots[min(index - 1, 1)], bad_entry=(index == 3))
        digest = hashlib.sha256(data).hexdigest()
        tag = f"v{version}"
        asset = f"handbook-{version}.zip"
        catalog.append(dict(id="demo.handbook", name="Handbook", release=version, platform=catalog_platform,
                            requires_host=">=0.9.9, <2.0.0",
                            repository="demo/handbook", tag=tag, asset=asset, sha256=digest))
        routes[f"{roots}/releases/tags/{tag}"] = dict(
            tag_name=tag, draft=False, assets=[dict(id=index, name=asset, state="uploaded",
                                                   size=len(data), digest="sha256:" + digest)])
        routes[f"{roots}/releases/assets/{index}"] = data
    routes["/catalog"] = dict(version=1, releases=catalog)
    env = dict(env, KB_PLUGIN_TEST_GITHUB_API=url)
    home, workspace, other = (root / p for p in ("plugins", "workspace", "other"))
    workspace.mkdir()
    other.mkdir()
    id = "demo.handbook"
    search = invoke(kb, env, "plugin", "search", url + "/catalog", "handbook")
    assert len(search) == 3
    assert invoke(kb, env, "plugin", "search", url + "/catalog", "missing") == []
    invoke(kb, env, "plugin", "install", home, url + "/catalog", id, "1.0.1", "0" * 64, fail="changed after selection")
    invoke(kb, env, "plugin", "install", home, url + "/catalog", id, "1.0.1")
    invoke(kb, env, "plugin", "enumerate", home, id, workspace, "handbook", fail="requires trusted-process")
    invoke(kb, env, "plugin", "authorize", home, id, workspace, "--trust-current-user")
    page = invoke(kb, env, "plugin", "enumerate", home, id, workspace, "handbook")
    assert page["snapshot"] == "s1" and len(page["objects"]) == 66
    invoke(kb, env, "plugin", "enumerate", home, id, other, "handbook", fail="requires trusted-process")
    cache = root / "snapshot"
    command = [kb, "plugin", "snapshot", home, id, workspace, "handbook", cache]
    with subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as job:
        deadline = time.monotonic() + 10
        saved = 0
        while job.poll() is None and time.monotonic() < deadline:
            stage = next(root.glob(".kb-source-*.partial/.heterokb-source.json"), None)
            if stage:
                try:
                    saved = len(json.loads(stage.read_bytes())["files"])
                except (FileNotFoundError, PermissionError):
                    pass
                if saved >= 8 and saved < 66:
                    job.kill()
                    break
            time.sleep(0.02)
        if job.poll() is None:
            job.kill()
        job.wait()
    assert 8 <= saved < 66 and not cache.exists(), "fixture did not interrupt a partial snapshot"
    exported = invoke(kb, env, "plugin", "snapshot", home, id, workspace, "handbook", cache)
    assert exported["snapshot"] == "s1" and len(exported["files"]) == 66
    invoke(kb, env, "ingest", "--data-dir", workspace, "--root", cache, "--embedding", "test")
    citations = invoke(kb, env, "search", "Orange adapter", "--data-dir", workspace, "--baseline")
    hit = next(hit for hit in citations["evidence"] if "three retries" in hit["excerpt"])
    proof = invoke(kb, env, "evidence", "--data-dir", workspace, "--object-id", hit["object_id"],
                   "--file-version", hit["source"]["version"])
    assert proof["status"] == "current" and proof["text"] == first["text"]
    bad = dict(catalog[0], release="1.0.4", tag="v1.0.2", asset="handbook-1.0.2.zip")
    routes["/bad-catalog"] = dict(version=1, releases=[bad])
    invoke(kb, env, "plugin", "install", home, url + "/bad-catalog", id, "1.0.4", fail="digest")
    invoke(kb, env, "plugin", "install", home, url + "/catalog", id, "1.0.3", fail="unsafe plugin archive")
    assert invoke(kb, env, "plugin", "list", home)[id]["active"] == "1.0.1"
    invoke(kb, env, "plugin", "install", home, url + "/catalog", id, "1.0.2")
    invoke(kb, env, "plugin", "open", home, id, workspace, "handbook", "decision", "r2", fail="requires trusted-process")
    invoke(kb, env, "plugin", "authorize", home, id, workspace, "--trust-current-user")
    changes = invoke(kb, env, "plugin", "changes", home, id, workspace, "handbook", "s1")
    assert changes["removed"] == ["obsolete"] and changes["upserts"][0]["revision"] == "r2"
    assert invoke(kb, env, "plugin", "changes", home, id, workspace, "handbook", "unknown")["status"] == "snapshot_required"
    assert invoke(kb, env, "plugin", "open", home, id, workspace, "handbook", "decision", "r1")["text"] == first["text"]
    assert invoke(kb, env, "plugin", "open", home, id, workspace, "handbook", "decision", "r2")["text"] == second["text"]
    invoke(kb, env, "plugin", "open", home, id, workspace, "handbook", "decision", "r0", fail="revision is unavailable")
    assert invoke(kb, env, "plugin", "rollback", home, id)["active"] == "1.0.1"
    assert invoke(kb, env, "plugin", "enumerate", home, id, workspace, "handbook")["snapshot"] == "s1"
    invoke(kb, env, "plugin", "revoke", home, id, workspace)
    invoke(kb, env, "plugin", "enumerate", home, id, workspace, "handbook", fail="requires trusted-process")
    print("PASS plugin search, download verification, authorization, versioned source, update, and rollback")
    assets = [routes[f"{roots}/releases/assets/{i}"] for i in (1, 2)]
    verify_direct(kb, root, routes, url, env, catalog, assets)
    if desktop:
        routes["/private/desktop"] = dict(version=1, releases=[
            dict(entry, download_url=url + "/private/gui/" + entry["asset"]) for entry in catalog[:2]
        ])
        for entry, data in zip(catalog, assets):
            routes["/private/gui/" + entry["asset"]] = data
        env = dict(env, KB_DESKTOP_EXE=str(desktop), KB_GUI_MARKET_CATALOG=url + "/private/desktop",
                   KB_PLUGIN_MARKET_ORIGIN=url, KB_PLUGIN_MARKET_TOKEN="test-market-secret")
        subprocess.run(["node", "apps/desktop/tests/first-library.cjs", "--market"], check=True, env=env, timeout=120)


def verify_model_packages(kb, root, env):
    home, workspace = root / "model-plugins", root / "model-workspace"
    workspace.mkdir()
    name = "demo.model"
    binary = "sample.exe"
    archive = root / "sample.zip"
    manifest = dict(version=1, id=name, name="Demo login", release="0.1.0", model_auth_protocol=1,
                    platform=f"{platform.system().lower()}-{platform.machine().lower().replace('amd64', 'x86_64')}",
                    requires_host=">=1.7.1, <2.0.0", permission="trusted_current_user", entry=binary)

    def package_model(**extra):
        with zipfile.ZipFile(archive, "w") as files:
            files.writestr("plugin.json", json.dumps(dict(manifest, **extra)))
            files.writestr(binary, b"inert")
        return hashlib.sha256(archive.read_bytes()).hexdigest()

    def plugin(command, *args, **kwargs):
        return invoke(kb, env, "plugin", command, home, *args, **kwargs)

    package_model(source_protocol=1)
    plugin("install-local", archive, fail="incompatible")
    package_model(platform="other")
    plugin("install-local", archive, fail="incompatible")
    digest = package_model()
    assert plugin("install-local", archive)["authorization_required"]
    assert plugin("list")[name]["versions"]["0.1.0"]["model_auth_protocol"] == 1
    plugin("model-entry", name, workspace, digest, fail="authorization")
    plugin("authorize", name, workspace, "--trust-current-user")
    plugin("model-entry", name, root, digest, fail="authorization")
    plugin("model-entry", name, workspace, "0"*64, fail="version changed")
    plugin("enumerate", name, workspace, "test", fail="expected a source plugin")
    entry = Path(plugin("model-entry", name, workspace, digest)["entry"])
    if os.name == "nt":
        entry.write_bytes(b"changed")
        plugin("model-entry", name, workspace, digest, fail="file changed")
        entry.write_bytes(b"inert")
    new = package_model(release="0.2.0")
    plugin("install-local", archive)
    plugin("model-entry", name, workspace, new, fail="authorization")
    plugin("rollback", name)
    assert Path(plugin("model-entry", name, workspace, digest)["entry"]) == entry
    plugin("revoke", name, workspace)
    plugin("model-entry", name, workspace, digest, fail="authorization")
    plugin("uninstall", name)
    assert not entry.exists() and name not in plugin("list")
    print("PASS local model package, protocol, permissions, digest, upgrade, rollback and uninstall")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--kb", type=Path, required=True)
    parser.add_argument("--example", type=Path, required=True)
    parser.add_argument("--desktop", type=Path)
    opts = parser.parse_args()
    with tempfile.TemporaryDirectory() as work, http.server.ThreadingHTTPServer(("127.0.0.1", 0), Mock) as server:
        root = Path(work)
        url = f"http://127.0.0.1:{server.server_port}"
        env = {name: value for name, value in os.environ.items()
               if not name.startswith(("KB_ENTERPRISE", "KB_PLUGIN_MARKET_")) and name not in ("KB_LLM_API_KEY", "DEEPSEEK_API_KEY",
                                                                        "KB_PLUGIN_GITHUB_TOKEN", "KB_ENGINE_MANIFEST")}
        env.update(LOCALAPPDATA=str(root), KB_LLM_PROFILE="plugin-test-" + uuid.uuid4().hex)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            kb = opts.kb.resolve(strict=True)
            verify_model_packages(kb, root, env)
            verify_auth(kb, root, server, url, env)
            verify_market(kb, opts.example.resolve(strict=True), root, server, url, env,
                          opts.desktop.resolve(strict=True) if opts.desktop else None)
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    main()
