"""Feed a synthetic test WAV through the emulator microphone without uploading it."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import wave

import grpc
import emulator as ui


def microphone(ini, samples):
    properties = dict(
        line.split("=", 1) for line in ini.read_text().splitlines() if "=" in line
    )
    assert "emulator-" + properties["port.serial"] == os.environ["ANDROID_SERIAL"]
    port = int(properties["grpc.port"])
    proto = Path(os.environ["ANDROID_HOME"]) / "emulator/lib"
    with tempfile.TemporaryDirectory() as out:
        subprocess.run(
            [
                sys.executable,
                "-m",
                "grpc_tools.protoc",
                "-I",
                proto,
                "--python_out=" + out,
                proto / "emulator_controller.proto",
            ],
            check=True,
        )
        sys.path.insert(0, out)
        try:
            from emulator_controller_pb2 import AudioFormat, AudioPacket
        finally:
            sys.path.pop(0)
    fmt = AudioFormat(
        samplingRate=16000,
        format=AudioFormat.AUD_FMT_S16,
        mode=AudioFormat.MODE_REAL_TIME,
    )

    def packets():
        # A single gRPC stream can span several gestures without resetting
        # the emulator input device between utterances.
        chunks = [samples] if isinstance(samples, bytes) else samples
        for chunk in chunks:
            for i in range(0, len(chunk), 1280):
                yield AudioPacket(
                    format=fmt, audio=chunk[i : i + 1280]
                ).SerializeToString()
                time.sleep(0.04)

    with grpc.insecure_channel(
        "127.0.0.1:" + str(port), options=[("grpc.enable_http_proxy", 0)]
    ) as channel:
        inject = channel.stream_unary(
            "/android.emulation.control.EmulatorController/injectAudio"
        )
        inject(
            packets(),
            metadata=[("authorization", "Bearer " + properties["grpc.token"])],
            timeout=150,
        )


def wait_for(expr, timeout=30):
    until = time.monotonic() + timeout
    while not ui.evaluate(expr):
        if time.monotonic() > until:
            raise TimeoutError(expr)
        time.sleep(0.1)


def live(args, samples):
    assert ui.evaluate("!!$('#server') && !profile?.libraries")
    ui.adb("shell", "pm", "grant", ui.PACKAGE, "android.permission.POST_NOTIFICATIONS")
    ui.click("offline")
    ui.click("setupLive")
    assert ui.evaluate("!$('#autoCloud')")
    if ui.evaluate("$('#selective').checked") != args.selective:
        ui.evaluate("$('#selective').click()")
    ui.click("startLive")
    wait_for("request('sessions').then(d=>!!d.current && !d.auto)")
    session = ui.evaluate("request('sessions').then(d=>d.current)")
    try:
        ui.adb("shell", "input", "keyevent", "KEYCODE_HOME")
        microphone(args.ini, samples)
        time.sleep(2)
    finally:
        ui.adb(
            "shell", "am", "start", "-W", "-n", ui.PACKAGE + "/com.heterokb.mobile.Main"
        )
        ui.evaluate("Mobile.stopSession()")
    wait_for("request('sessions').then(d=>!d.current)")
    result = ui.evaluate("request('sessions',{session:'" + session + "'})")
    s = result["sessions"][0]
    assert s["live"] and s["status"] == "stopped"
    assert not s["saved"] and not s["dropped"] and not result["auto"]
    assert any(args.contains in r["text"] for r in result["rows"])
    if args.selective:
        assert any(r["kind"] for r in result["rows"])
    print("PASS background microphone", s["elapsed"], s["count"], s["checks"])


def check(args):
    with wave.open(str(args.wav)) as source:
        assert (
            source.getframerate(),
            source.getnchannels(),
            source.getsampwidth(),
        ) == (16000, 1, 2)
        assert source.getnframes() < 16000 * 50
        samples = bytes(16000) + source.readframes(source.getnframes()) + bytes(12000)
    ui.adb("shell", "pm", "grant", ui.PACKAGE, "android.permission.RECORD_AUDIO")
    if args.live:
        return live(args, samples)
    offline = ui.evaluate("!!$('#server')")
    if offline:
        ui.click("scratch")
    field = "#body" if offline else "#query"
    ui.fill(field, "Draft ")
    ui.click("dictate" if offline else "voice")
    try:
        wait_for("!!dictation && dictation.label.textContent.includes('秒')")
        microphone(args.ini, samples)
        if ui.evaluate("!!dictation"):
            ui.click("dictate" if offline else "voice")
        wait_for("!dictation")
        result = ui.evaluate(f"$('{field}').value")
        assert result.startswith("Draft ") and args.contains in result
        assert not ui.evaluate("!!$('#studio')")
        print("PASS direct dictation into existing draft")
    finally:
        ui.evaluate("stopDictation(true)")
        if offline:
            ui.click("dismiss")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "ini", type=Path, help="Emulator discovery file for -grpc-use-token"
    )
    parser.add_argument("wav", type=Path, help="Synthetic 16 kHz mono PCM16 fixture")
    parser.add_argument("--contains", required=True)
    parser.add_argument(
        "--live", action="store_true", help="exercise foreground service on API 33+"
    )
    parser.add_argument(
        "--selective",
        action="store_true",
        help="use compact highlights with --live",
    )
    args = parser.parse_args()
    ui.run(lambda: check(args))
