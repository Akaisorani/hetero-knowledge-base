"""Interrupt a real 12-minute Whisper scan, then edit one recording window."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import time
import wave

WINDOW = 180
PHRASES = [
    "The silver cartridge was verified.",
    "The copper wire is ready for testing.",
    "The purple notebook contains the proposal.",
    "The blue tower is planned for Thursday.",
    "The golden compass replaces the previous proposal.",
]


def make_voices(folder):
    for index, phrase in enumerate(PHRASES):
        shell = """
Add-Type -AssemblyName System.Speech
$voice = [System.Speech.Synthesis.SpeechSynthesizer]::new()
$english = $voice.GetInstalledVoices() | Where-Object {$_.VoiceInfo.Culture.Name -eq 'en-US'} | Select-Object -First 1
$voice.SelectVoice($english.VoiceInfo.Name)
$voice.SetOutputToWaveFile($env:KB_TEST_VOICE_PATH)
$voice.Speak($env:KB_TEST_VOICE_TEXT)
$voice.Dispose()
"""
        path = folder / f"{index}.wav"
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", shell],
                       env={**os.environ, "KB_TEST_VOICE_PATH": str(path), "KB_TEST_VOICE_TEXT": phrase},
                       capture_output=True, check=True, timeout=30)
        with wave.open(str(path), "rb") as reader:
            yield reader.getparams(), reader.readframes(reader.getnframes())


def recording(path, voices, indices):
    params = voices[0][0]
    stride = params.sampwidth * params.nchannels
    gap = b"\0" * (params.framerate * stride * 2)
    count = WINDOW * params.framerate * stride
    with wave.open(str(path), "wb") as writer:
        writer.setparams(params)
        for i in indices:
            assert voices[i][0][:3] == params[:3]
            voice = gap + voices[i][1]
            writer.writeframes(voice)
            writer.writeframes(b"\0" * (count - len(voice)))


def main():
    parser = argparse.ArgumentParser()
    for name in ("--kb", "--ffmpeg", "--whisper", "--model"):
        parser.add_argument(name, required=True, type=Path)
    parser.add_argument("--sharded", action="store_true")
    args = parser.parse_args()
    ffmpeg = args.ffmpeg.resolve()
    environment = {
        **os.environ,
        "KB_FFMPEG_PATH": str(ffmpeg),
        "KB_FFPROBE_PATH": str(ffmpeg.with_name("ffprobe.exe")),
        "KB_WHISPER_CLI": str(args.whisper.resolve()),
        "KB_WHISPER_MODEL": str(args.model.resolve()),
        "KB_WHISPER_LANGUAGE": "en",
    }

    def run(*argv):
        result = subprocess.run([str(args.kb.resolve()), *map(str, argv)], capture_output=True,
                                env=environment, timeout=240, encoding="utf-8")
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    with tempfile.TemporaryDirectory(prefix="kb-resume-speech-") as temp:
        root = Path(temp)
        source, workspace = root / "source", root / "workspace"
        source.mkdir()
        audio = source / "0719.wav"
        voices = list(make_voices(root))
        recording(audio, voices, [0, 1, 2, 3])
        if args.sharded:
            source_id = run("large-source", "register", workspace, source, "wav", "test")["source_id"]
            basic = ("large-source", "scan", workspace, source_id)
            refresh = (*basic, "--refresh")
        else:
            basic = ("ingest", "--root", source, "--data-dir", workspace, "--extensions", "wav", "--embedding", "test")
            refresh = basic

        def checkpoints():
            paths = list(workspace.rglob("speech-windows.sqlite3"))
            if not paths:
                return {}
            assert len(paths) == 1, paths
            try:
                with closing(sqlite3.connect(paths[0].resolve().as_uri() + "?mode=ro", uri=True, timeout=.3)) as store:
                    return dict(store.execute("SELECT start_ms,pcm FROM windows"))
            except sqlite3.OperationalError:
                return {}

        worker = subprocess.Popen([str(args.kb.resolve()), *map(str, basic)], env=environment,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        started = time.monotonic()
        try:
            while len(checkpoints()) < 2 and worker.poll() is None and time.monotonic() - started < 150:
                time.sleep(.04)
            assert worker.poll() is None and len(checkpoints()) == 2, checkpoints()
        finally:
            if worker.poll() is None:
                subprocess.run(["taskkill.exe", "/PID", str(worker.pid), "/T", "/F"],
                               capture_output=True, timeout=15, check=True)
            worker.wait(timeout=15)
        interrupted = checkpoints()
        assert set(interrupted) == {0, 180000}, interrupted
        restarted = time.monotonic()
        first = run(*basic)
        resumed_seconds = round(time.monotonic() - restarted, 2)
        report_key = "report" if args.sharded else "scan"
        assert first[report_key]["speech_windows_reused"] == 2 and first[report_key]["speech_windows_inferred"] == 2, first
        original = checkpoints()
        assert len(original) == 4 and all(original[i] == sha for i, sha in interrupted.items())

        def hit(phrase):
            result = run("search", phrase, "--data-dir", workspace, "--retrieval-mode", "lexical",
                         "--baseline", "--top-k", 8)
            return next((row for row in result["evidence"] if phrase in row["excerpt"].lower()), None)

        before = hit("purple notebook")
        assert before and before["source"]["visual"]["start_ms"] >= 360000, before
        recording(audio, voices, [0, 1, 4, 3])
        started = time.monotonic()
        second = run(*refresh)
        changed_seconds = round(time.monotonic() - started, 2)
        assert second[report_key]["speech_windows_reused"] == 3 and second[report_key]["speech_windows_inferred"] == 1, second
        modified = checkpoints()
        assert [i for i in original if original[i] != modified[i]] == [360000], modified
        assert hit("purple notebook") is None
        after = hit("golden compass")
        assert after and after["source"]["version"] == 2 and after["source"]["visual"]["start_ms"] >= 360000
        citation = ("audio-evidence", "--data-dir", workspace, "--object-id", after["object_id"], "--file-version", 2)
        assert run(*citation)["citation"]["status"] == "current"
        unchanged = run(*refresh)
        if args.sharded:
            assert unchanged["phase"] == "idle" and unchanged["remaining"] == 0
        else:
            assert unchanged["reused_generation"]
            source_id = first["source_id"]
        assert not unchanged[report_key]["speech_windows_inferred"]
        run("source-remove", "--data-dir", workspace, "--source-id", source_id)
        assert not checkpoints()
        print(json.dumps({"minutes": 12, "durable_at_stop": 2, "resume_reused": 2, "resume_inferred": 2,
                          "edit_reused": 3, "edit_inferred": 1, "only_changed_window_ms": 360000,
                          "resume_wall_s": resumed_seconds, "edit_wall_s": changed_seconds,
                          "citation_replayed": True, "deleted_cache": True, "sharded": args.sharded}))


if __name__ == "__main__":
    main()
