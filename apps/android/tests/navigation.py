"""Run against an enrolled, disposable .test emulator with the five-language model.

Uses local-only capture and an injected synthetic sentence. Does not submit a
query or turn on remote processing. Requires a test login with default settings.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from queue import Queue, Empty
import json
import time
import wave
from pathlib import Path

import emulator as ui
from speech import microphone, wait_for


def gesture(state, point=None):
    ui.ws.send(json.dumps({
        "id": 27, "method": "Input.dispatchTouchEvent",
        "params": {"type": state, "touchPoints": [point] if point else []},
    }))
    while True:
        result = json.loads(ui.ws.recv())
        if result.get("id") == 27:
            assert "error" not in result
            return


def dictate(args, note, audio, mic):
    key = "dictate" if note else "voice"
    field = "#body" if note else "#query"
    ui.fill(field, "Draft ")
    point = ui.evaluate(
        "(()=>{const r=$('[data-act=" + key + "]').getBoundingClientRect();"
        "return {x:r.x+r.width/2,y:r.y+r.height/2}})()"
    )
    gesture("touchStart", point)
    if note:
        time.sleep(.08)
        gesture("touchEnd")
    wait_for("!!dictation && dictation.label.textContent.includes('秒')")
    with wave.open(str(args.wav)) as source:
        assert source.getframerate() == 16000 and source.getnchannels() == 1
        assert source.getsampwidth() == 2 and source.getnframes() < 16000 * 25
        pcm = bytes(16000) + source.readframes(source.getnframes()) + bytes(64000)
    audio.put(pcm)
    while audio.unfinished_tasks:
        if mic.done():
            mic.result()
            raise RuntimeError("emulator microphone stopped early")
        time.sleep(.05)
    assert ui.evaluate("!!dictation && !dictation.finishing && !!$('.stopSquare')")
    assert ui.evaluate(f"$('{field}').value") == "Draft "
    if note:
        # A real second tap after a pause must use the same touch target.
        gesture("touchStart", point)
        time.sleep(.08)
        gesture("touchEnd")
    else:
        assert ui.evaluate("dictation?.held")
        gesture("touchEnd")
    wait_for("!dictation")
    assert not ui.evaluate("$('#toast').textContent.includes('请先完成')")
    value = ui.evaluate(f"$('{field}').value")
    assert value.startswith("Draft ") and args.contains in value
    assert ui.evaluate("!$('#studio') && !thread.turns.length")


def exercise(args):
    check, click = ui.evaluate, ui.click
    assert check("!!profile?.libraries && Mobile.modelStatus(false)===100")
    assert not check("currentTask() || profile.speech?.live?.auto || profile.speech?.live?.review")
    for permission in ("RECORD_AUDIO", "POST_NOTIFICATIONS"):
        ui.adb("shell", "pm", "grant", ui.PACKAGE, "android.permission." + permission)
    click("new")
    click("add")
    click("live")
    before = check("$('#selective').checked")
    check("$('#selective').click()")
    click("startLive")
    try:
        wait_for("!!$('#stats') && currentTask().startsWith('live:')")
        task = check("currentTask()")
        click("exitSpeech")
        assert check("!!$('#taskBar .taskLink')")
        click("menu")
        click("settings")
        click("models")
        assert check("document.querySelectorAll('.modelCard').length===2")
        click("modelBack")
        click("dismiss")
        click("current")
        wait_for("!!$('#stats')")
        click("exitSpeech")
        audio = Queue()

        def chunks():
            while True:
                try:
                    data = audio.get_nowait()
                except Empty:
                    yield bytes(1280)
                    continue
                if data is None:
                    break
                yield data
                audio.task_done()

        with ThreadPoolExecutor(max_workers=1) as pool:
            mic = pool.submit(microphone, args.ini, chunks())
            try:
                dictate(args, False, audio, mic)
                question = check("$('#query').value")
                click("add")
                click("note")
                dictate(args, True, audio, mic)
            finally:
                audio.put(None)
                mic.result(timeout=10)
        click("dismiss")
        click("add")
        check("$('#addMenu [data-act=current]').click()")
        wait_for("!!$('#stats')")
        assert check("$('#query').value") == question
        assert check("currentTask()") == task
        click("stopSession")
        wait_for("!currentTask()")
    finally:
        check("Mobile.stopSession()")
    click("exitSpeech")
    click("add")
    click("live")
    assert check("$('#selective').checked") != before
    assert check("!$('#review').checked && !$('#autoCloud').checked")
    click("exitSpeech")
    print("PASS task re-entry, models, hold/tap dictation, drafts and settings")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("ini", type=Path)
    parser.add_argument("wav", type=Path)
    parser.add_argument("--contains", required=True)
    options = parser.parse_args()
    ui.run(lambda: exercise(options))

