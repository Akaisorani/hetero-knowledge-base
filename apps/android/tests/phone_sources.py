"""Check a seeded, isolated 0.7 test APK. See README for fixture setup.

Read the app's results via its WebView. Only the .test package on an emulator
is accessible to this harness. It never grants permissions or enables uploads.
"""
import time

import emulator as ui


def status():
    return ui.evaluate('phoneCall("status")')


def wait_for_scan():
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        state = status()
        if not state["active"]:
            return state
        time.sleep(0.25)
    raise TimeoutError("phone scan")


def cloud():
    return ui.evaluate(
        'request("notes",{lib:personal()}).then(x=>x.citations.map(a=>a.excerpt))'
    )


def check():
    assert ui.evaluate("!!profile?.libraries")
    expected = {
        "calendar": 2,
        "contacts": 1,
        "images": 2,
        "videos": 1,
        "notes": 2,
        "chat": 1,
        "sms": 1,
    }
    state = wait_for_scan()
    assert state["modes"] == expected and state["ocr"] == 100
    assert state["counts"] == {s: 1 + int(s == "chat") for s in expected}
    assert state["sent"] == {s: int(mode == 2) for s, mode in expected.items()}
    assert state["auto"] and all(state["access"].values())
    assert len(set(state["folders"].values())) == 3
    local = ui.evaluate('phoneCall("search").then(x=>x.items)')
    assert len(local) == 8
    assert all(x["sent"] == (expected[x["source"]] == 2) for x in local)
    media = [x["text"] for x in local if x["source"] in ("images", "videos")]
    assert len(media) == 2
    assert all("年度技术交流会议" in x and "HKB Forecast 2026" in x for x in media)
    full = "\n".join(x["text"] for x in local)
    assert "123456" not in full and "112233" not in full
    assert "Citrine78" not in full and "Citrine79" in full
    remote = cloud()
    assert len(remote) == 4
    assert all(x["text"] in remote for x in local if x["sent"])
    assert not any(x["text"] in remote for x in local if not x["sent"])
    assert ui.evaluate(
        'request("search",{query:"ProjectAmber",scope:[personal()]})'
        '.then(x=>x.hits.some(h=>h.excerpt.includes("ProjectAmber")))'
    )
    ui.evaluate("dismiss()")
    ui.click("phone")
    ui.click("phone:scan")
    scan = wait_for_scan()
    assert "新增或更新 0 · 已上传 0 · 跳过 2" in scan["message"]
    assert scan["counts"] == state["counts"]
    assert cloud() == remote
    ui.click("phone:library")
    ui.fill("#phoneQuery", "技术交流")
    ui.click("phone:search")
    assert ui.evaluate("phoneItems.length===2")
    assert ui.evaluate('$(".sheet").scrollWidth<=$(".sheet").clientWidth')
    ui.click("phone:item:0")
    ui.click("phone:results")
    ui.click("phone")
    ui.click("phone:detail:chat")
    ui.click("phone:mode:chat:2")
    assert status()["modes"]["chat"] == 1
    ui.click("dismiss")
    print("PASS seven sources, local search, OCR, consent, cloud isolation, repeat scan")


if __name__ == "__main__":
    ui.run(check)
