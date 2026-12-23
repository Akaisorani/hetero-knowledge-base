"""Exercise ordinary speech, highlight selection and the live meter on a test AVD.

Pass a non-keyword PCM16 WAV and its own expected substring separately.
Use an isolated .test login with the five-language model installed.
"""
import argparse
import array
import json
import random
import wave
from pathlib import Path

import emulator as ui
from speech import microphone, wait_for


def check(args):
    e, click = ui.evaluate, ui.click
    assert e("!!profile.libraries && !currentTask() && Mobile.modelStatus(false)===100")
    with wave.open(str(args.wav)) as src:
        assert (src.getnchannels(), src.getsampwidth(), src.getframerate()) == (1, 2, 16000)
        assert src.getnframes() < 16000 * 20
        audio = src.readframes(src.getnframes())
    for p in ("RECORD_AUDIO", "POST_NOTIFICATIONS"):
        ui.adb("shell", "pm", "grant", ui.PACKAGE, "android.permission." + p)
    click("add")
    click("live")
    if e("$('#review').checked"):
        e("$('#review').click()")
    if e("$('#autoCloud').checked"):
        e("$('#autoCloud').click()")
    if not e("$('#selective').checked"):
        e("$('#selective').click()")
    click("startLive")
    try:
        wait_for("!!$('#stats canvas') && !!currentTask()")
        session = e("currentTask().split(':')[1]")
        get = f"request('sessions',{{session:'{session}'}})"
        rng = random.Random(73)
        noise = array.array("h", (rng.randrange(-280, 280) for _ in range(16000 * 4)))
        microphone(args.ini, bytes(32000) + noise.tobytes() + bytes(64000) + audio + bytes(48000) + audio + bytes(64000))
        wait_for(get + ".then(d=>d.rows.some(r=>r.kind))")
        wait_for(f"$('#utterances').innerText.includes({json.dumps(args.contains)})")
        assert e(get)["rows"][0]["start"] >= 5500
        wait_for(get + ".then(d=>d.sessions[0].input.duplicates>0)")
        wait_for("document.querySelectorAll('.utterance').length>=3")
        full = e("document.querySelectorAll('.utterance').length")
        click("keyText")
        assert args.contains in e("$('#utterances').innerText")
        assert 0 < e("document.querySelectorAll('.utterance').length") < full
        click("fullText")
        before = e(get)
        click("stopSession")
        wait_for("!!$('[data-act=resumeLive]')")
        click("resumeLive")
        wait_for("!!$('#stats canvas') && !!currentTask()")
        assert e("currentTask().split(':')[1]") == session
        click("keepAll")
        wait_for(get + ".then(d=>!d.sessions[0].input.selective)")
        microphone(args.ini, bytes(32000) + audio + bytes(64000))
        wait_for(get + f".then(d=>d.rows.length>{len(before['rows'])})")
        after = e(get)
        assert after["rows"][:len(before["rows"])] == before["rows"]
        assert after["rows"][-1]["start"] >= before["sessions"][0]["elapsed"]
        assert args.contains in "".join(r["text"] for r in e(get)["rows"])
        assert e("currentTask().split(':')[1]") == session
    finally:
        e("Mobile.stopSession()")
    wait_for("!currentTask()")
    state = e(get)["sessions"][0]
    assert state["status"] == "stopped" and not state["saved"]
    assert state["input"]["decoded"] == state["count"] >= 2
    print("PASS quiet, noise, compact highlights, full text, resume, in-place switch and live recognition")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("ini", type=Path)
    parser.add_argument("wav", type=Path)
    parser.add_argument("--contains", required=True)
    options = parser.parse_args()
    ui.run(lambda: check(options))
