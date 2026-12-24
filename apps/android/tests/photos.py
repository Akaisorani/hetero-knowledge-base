"""Offline WebView test. Only push input pictures to the isolated emulator's Downloads."""
import argparse
import json
import re
import time
from xml.etree import ElementTree

import emulator as ui


def wait(expression):
    for _ in range(200):
        if ui.evaluate(expression):
            return
        time.sleep(.2)
    raise AssertionError(expression)


def pick(filename, search=False):
    ui.click("snap")
    if search:
        ui.click("snap:find")
        wait("""!!$('[data-act="snap:pick:search"]')""")
    ui.click("snap:pick:search" if search else "snap:pick")
    path = "/sdcard/hkb-photo-test.xml"
    try:
        ui.adb("shell", "uiautomator", "dump", path)
        root = ElementTree.fromstring(ui.adb("shell", "cat", path))
        for node in root.iter("node"):
            if node.get("text") == filename or node.get("content-desc", "").startswith(filename + ","):
                l, t, r, b = map(int, re.findall(r"\d+", node.get("bounds")))
                ui.adb("shell", "input", "tap", str((l+r)//2), str((t+2*b)//3))
                break
        else:
            raise AssertionError("Open Downloads with the input file visible")
    finally:
        ui.adb("shell", "rm", "-f", path)
    if search:
        wait("!!$('#imageResults') || !!$('#toast').textContent")
        assert ui.evaluate("!!$('#imageResults')"), ui.evaluate("$('#toast').textContent")
        return
    wait("!!$('#photoEditor') && $('.photoView img').naturalWidth>0")


def analyzed():
    wait("""$('#photoState').textContent && !$('#photoState').textContent.includes('正在') &&
        $('[data-act="snap:save"]').textContent==='保存到本机'""")


def save_and_find(word):
    ui.click("snap:save")
    wait("!$('#photoEditor') && $('.photoView img').naturalWidth>0")
    assert not ui.evaluate("!!$('[data-act=\"snap:upload\"]')")
    if word == "滤纸":
        assert ui.evaluate("""phoneCall('recall',{query:'碗在哪'}).then(d=>d.items[0]?.excerpt.includes('上层'))""")
    query = json.dumps(word)
    assert ui.evaluate(f"""phoneCall('recall',{{query:{query}}}).then(data=>
        data.items.some(h=>h.source==='snap' && !h.copy && h.excerpt.includes({query})))""")
    ui.click("phone:library:snap")
    ui.fill("#phoneQuery", word)
    ui.click("phone:search")
    ui.click("phone:item:0")
    wait("$('.photoView img').naturalWidth>0")
    assert word in ui.evaluate("$('.srcText').textContent")
    ui.click("snap:delete")
    ui.click("snap:remove")
    assert ui.evaluate("phoneItems.length===0")
    assert ui.evaluate(f"phoneCall('recall',{{query:{query}}}).then(d=>!d.items.length)")
    ui.click("dismiss")


def check(args):
    assert ui.evaluate("!!$('#server')"), "Use a fresh, unjoined test package"
    assert ui.evaluate("phoneCall('status').then(s=>!s.counts.snap && s.ocr!==100)")
    pick(args.objects)
    analyzed()
    assert ui.evaluate("""$('#photoEditor').querySelectorAll('textarea,input').length===1 &&
        !$('#place') && !$('#photoEditor .segment')""")
    note = ui.evaluate("$('#body').value")
    assert args.label in note and args.relation in note and "画面" not in note, note
    save_and_find(args.label)
    pick(args.text)
    manual = "书房白柜，滤纸在蓝盒里，碗放在上层"
    ui.fill("#body", manual)
    analyzed()
    note = ui.evaluate("$('#body').value")
    assert note.startswith(manual) and args.word in note and args.vertical in note, note
    assert "第1格" not in note and "第2格" not in note, note
    ui.fill("#body", manual + "，校对完成")
    save_and_find("滤纸")
    pick(args.text)
    analyzed()
    save_and_find(args.word)
    assert ui.evaluate("phoneCall('status').then(s=>s.ocr!==100)")
    print("PASS one editable note, scene relations, vertical OCR, edits, readback, retrieval and deletion")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for field in ("objects", "label", "text", "word", "vertical", "relation"):
        parser.add_argument("--" + field, required=True)
    args = parser.parse_args()
    ui.run(lambda: check(args))
