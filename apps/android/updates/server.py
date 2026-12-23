"""Read-only HTTPS distribution, isolated from the knowledge base and its relay."""
import base64
import json
import os
from pathlib import Path
import ssl
import sys

from aiohttp import web

ROOT = Path("/opt/heterokb-updates/releases")
KEY = Path("/var/lib/heterokb-updates/identity")


def manifest():
    path = ROOT / "current.json"
    return json.loads(path.read_bytes()) if path.is_file() else {"code": 0}


async def info(request):
    return web.json_response(manifest(), headers={"Cache-Control": "no-store"})


async def package(request):
    digest = request.match_info["digest"]
    if digest != manifest().get("sha256"):
        raise web.HTTPNotFound()
    return web.FileResponse(ROOT / (digest + ".apk"),
                            headers={"Content-Type": "application/vnd.android.package-archive"})


async def desktop(request):
    path = ROOT / "updates.json"
    if not path.is_file():
        raise web.HTTPNotFound()
    envelope = path.read_bytes()
    headers = {"Cache-Control": "no-store"}
    digest = request.match_info.get("digest")
    if not digest:
        return web.Response(body=envelope, content_type="application/json", headers=headers)
    files = json.loads(base64.b64decode(json.loads(envelope)["data"]))["files"]
    if not any(item["sha256"] == digest for item in files.values()):
        raise web.HTTPNotFound()
    return web.FileResponse(ROOT / digest, headers={"Content-Type": "application/octet-stream"})


def app():
    service = web.Application(client_max_size=1024)
    service.router.add_get("/android/current.json", info)
    service.router.add_get(r"/android/{digest:[a-f0-9]{64}}.apk", package)
    service.router.add_get("/desktop/updates.json", desktop)
    service.router.add_get(r"/desktop/{digest:[a-f0-9]{64}}", desktop)
    return service


if __name__ == "__main__":
    os.umask(0o077)
    if not KEY.exists():
        sys.path.insert(0, "/opt/heterokb-cloud")
        from setup_link import identity
        identity(KEY, "host")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.load_cert_chain(KEY / "identity.pem")
    web.run_app(app(), host="0.0.0.0", port=443, ssl_context=context, access_log=None)
