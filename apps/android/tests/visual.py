"""Offline image search on the isolated Android test package with the model downloaded."""
import argparse

import emulator as ui
import photos


def check(args):
    assert ui.evaluate("!!$('#server')")
    assert ui.evaluate("phoneCall('status').then(s=>!s.counts.snap)")
    assert ui.evaluate("photoCall('visual').then(s=>s.progress===100)")
    for name, note in ((args.item, "样本一"), (args.other, "样本二")):
        photos.pick(name)
        ui.fill("#body", note)
        ui.click("snap:save")
        photos.wait("!$('#photoEditor')")
        ui.click("dismiss")
    photos.pick(args.query, search=True)
    assert ui.evaluate("$('#imageResults').results.searched===2")
    assert ui.evaluate("$('.imageMatch').innerText.includes('样本一')")
    assert not ui.evaluate("!!$('#photoEditor')")
    assert ui.evaluate("phoneCall('status').then(s=>s.counts.snap===2)")
    ui.click("snap:match:0")
    photos.wait("$('.photoView img').naturalWidth>0")
    assert "样本一" in ui.evaluate("$('.srcText').innerText")
    ui.click("snap:back")
    ui.click("snap:match:0")
    ui.click("snap:delete")
    ui.click("snap:remove")
    ui.click("dismiss")
    photos.pick(args.query, search=True)
    assert ui.evaluate("$('#imageResults').results.searched===1")
    assert not ui.evaluate("$('#imageResults').innerText.includes('样本一')")
    ui.click("dismiss")
    ui.evaluate("phoneCall('clear',{source:'snap'})")
    photos.pick(args.query, search=True)
    assert ui.evaluate("$('#imageResults').results.searched===0")
    ui.click("dismiss")
    # Exercise the normal composer with an empty local profile, no server required.
    ui.evaluate("start({libraries:[]})")
    assert ui.evaluate("""$('#composer [aria-label="以图搜图"]').dataset.act==='snap:find'""")
    ui.click("snap:find")
    photos.wait("""!!$('[data-act="snap:camera:search"]')""")
    ui.click("dismiss")
    ui.click("add")
    assert "添加照片记录" in ui.evaluate("$('#addMenu').innerText")
    ui.click("snap")
    assert ui.evaluate("""!!$('[data-act="snap:camera"]')""")
    ui.evaluate("start({})")
    print("PASS image ranking, original notes, query isolation, deletion and clearing")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--item", required=True)
    parser.add_argument("--other", required=True)
    parser.add_argument("--query", required=True, help="another view of the first item")
    args = parser.parse_args()
    ui.run(lambda: check(args))
