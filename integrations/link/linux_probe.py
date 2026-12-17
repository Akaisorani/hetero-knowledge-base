"""Synthetic, ephemeral smoke probe for verify.py. No secrets in argv."""
import http.client
import json
import sys


def call(config, name, args):
    conn = http.client.HTTPConnection("127.0.0.1", config["port"], timeout=20)
    request = dict(jsonrpc="2.0", id=1, method="tools/call", params=dict(name=name, arguments=args))
    conn.request("POST", "/mcp", json.dumps(request), {"Content-Type": "application/json",
                 "Authorization": "Bearer "+config["token"]})
    result = json.loads(conn.getresponse().read())["result"]
    conn.close()
    assert not result.get("isError")
    return result["structuredContent"]


def test_remote(probe):
    assert sys.platform == "linux"
    hit = call(probe, "search_knowledge", probe["search"])["citations"][0]
    assert hit["object_id"] == probe["ref"]["object_id"]
    assert "PROJECT505" in call(probe, "get_evidence", probe["ref"])["excerpt"]
    print("PASS Linux stdlib MCP over temporary SSH tunnel")


if __name__ == "__main__":
    test_remote(globals()["config"])
