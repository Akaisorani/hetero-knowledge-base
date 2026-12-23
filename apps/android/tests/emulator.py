"""Black-box Android WebView UI smoke test. Requires an isolated, empty test app and test server."""

import json
import os
from pathlib import Path
import subprocess
import time
import urllib.request
import uuid

import websocket

PACKAGE = "com.heterokb.mobile.test"
EXPECTED = json.loads(Path(__file__).with_name("expected.json").read_text("utf-8"))


def adb(*args):
    return subprocess.check_output(["adb", *args]).decode().strip()


def evaluate(expression):
    ws.send(
        json.dumps(
            dict(
                id=1,
                method="Runtime.evaluate",
                params=dict(
                    expression=expression, returnByValue=True, awaitPromise=True
                ),
            )
        )
    )
    while True:
        response = json.loads(ws.recv())
        if response.get("id") == 1:
            result = response["result"]
            assert "exceptionDetails" not in result, "UI script failed"
            return result["result"].get("value")


def fill(selector, value):
    field = "document.querySelector(" + json.dumps(selector) + ")"
    evaluate(field + ".value=" + json.dumps(value) + ";void 0")
    evaluate(field + ".dispatchEvent(new Event('input',{bubbles:true}))")


def click(action):
    selector = json.dumps('[data-act="' + action + '"]')
    evaluate("document.querySelector(" + selector + ").click()")
    deadline = time.monotonic() + 90
    while evaluate("busy"):
        if time.monotonic() > deadline:
            raise TimeoutError(action)
        time.sleep(0.2)
    assert evaluate("document.body.scrollWidth<=innerWidth")


def check():
    assert evaluate("!!$('#server')"), "Use a fresh test package"
    fill("#server", os.environ["HKB_TEST_SERVER"])
    fill("#gateway", os.environ.get("HKB_TEST_GATEWAY", "hkb.akaisora.tech:38763"))
    fill("#code", "INVALID")
    click("find")
    assert evaluate("!!$('#server') && !!$('#toast').textContent")
    fill("#code", os.environ["HKB_TEST_INVITE"])
    click("find")
    assert evaluate("document.querySelectorAll('.option').length===1")
    fill("#user", "mobile-" + uuid.uuid4().hex[:12])
    click("join")
    assert evaluate("profile.hasKey && !ai && !!$('#query')")
    click("dismiss")
    print("PASS invitation and join")
    click("mode")
    click("on")
    fill("#query", "青岚计划要走多远，需要带什么？")
    click("send")
    answer = evaluate("turn(0).answer")
    assert answer and all(word in answer for word in EXPECTED["answer"])
    assert any(word in answer for word in EXPECTED["distance"])
    assert sorted(evaluate("turn(0).hits.map(x=>x.file_name)")) == sorted(
        EXPECTED["documents"]
    )
    assert evaluate("!!$('.cite')")
    click("graph:0")
    click("read:0:0:0")
    for _ in range(150):
        if evaluate("!$('#reading')"):
            break
        time.sleep(.1)
    assert evaluate("$('.original').textContent") == evaluate(
        "turn(0).hits[0].excerpt"
    ).replace("\r\n", "\n")
    click("dismiss")
    print("PASS answer, graph and original")
    click("note")
    fill("#body", EXPECTED["note"])
    click("save")
    assert evaluate("$('#toast').textContent.includes('回读')")
    click("menu")
    click("notes")
    click("detail:0")
    assert evaluate("$('.original').textContent") == EXPECTED["note"]
    click("dismiss")
    click("new")
    click("mode")
    click("off")
    click("scope")
    evaluate("document.querySelectorAll('.option input')[1].click()")
    click("apply")
    fill("#query", "HKB08CYCLE")
    click("send")
    assert evaluate("turn(0).hits.length===1 && turn(0).hits[0].lib===personal()")
    assert evaluate("turn(0).hits[0].excerpt") == EXPECTED["note"]
    print("PASS private save, list, read and scoped recall")


def run(test):
    global ws
    assert os.environ["ANDROID_SERIAL"].startswith("emulator-")
    pid = adb("shell", "pidof", PACKAGE)
    assert pid.isdigit()
    port = adb("forward", "tcp:0", "localabstract:webview_devtools_remote_" + pid)
    try:
        with urllib.request.urlopen(
            "http://127.0.0.1:" + port + "/json", timeout=5
        ) as response:
            pages = json.load(response)
        page = next(p for p in pages if p["url"] == "https://mobile.invalid/index.html")
        ws = websocket.create_connection(
            page["webSocketDebuggerUrl"], suppress_origin=True, timeout=95
        )
        try:
            test()
        finally:
            ws.close()
    finally:
        adb("forward", "--remove", "tcp:" + port)


if __name__ == "__main__":
    run(check)
