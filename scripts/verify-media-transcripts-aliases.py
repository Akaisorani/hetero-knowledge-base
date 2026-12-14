"""Real Whisper/FFmpeg inference, caption invalidation, evidence and alias replay."""
import argparse
import base64
import json
import os
from pathlib import Path
import subprocess
import tempfile


def verify_media(root, run, ffmpeg):
    source, recordings, workspace = (root / name for name in ("video", "recordings", "workspace"))
    source.mkdir()
    recordings.mkdir()
    audio = recordings / "1042.wav"
    powershell = """
Add-Type -AssemblyName System.Speech
$voice = [System.Speech.Synthesis.SpeechSynthesizer]::new()
$selected = $voice.GetInstalledVoices() | Where-Object {$_.VoiceInfo.Culture.Name -eq 'en-US'} | Select-Object -First 1
$voice.SelectVoice($selected.VoiceInfo.Name)
$voice.SetOutputToWaveFile($env:KB_TEST_RECORDING)
$voice.Speak('The review confirmed the silver cartridge. The next milestone is scheduled for Thursday afternoon.')
$voice.Dispose()
"""
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", powershell],
                   env={**os.environ, "KB_TEST_RECORDING": str(audio)}, check=True, timeout=40)
    tagged, untitled = source / "1130.mp4", source / "1170.mp4"
    base = [str(ffmpeg), "-v", "error", "-f", "lavfi", "-i", "color=c=navy:s=320x180:r=8", "-i", str(audio),
            "-c:v", "mpeg4", "-c:a", "aac", "-shortest"]
    for path in (tagged, untitled):
        subprocess.run([*base, str(path)], check=True, timeout=30)
    srt, vtt = tagged.with_suffix(".srt"), tagged.with_suffix(".vtt")
    srt.write_text("1\n00:00:01,500 --> 00:00:03,150\nZircon route fallback approved.\n", encoding="utf-8-sig")
    vtt.write_text("WEBVTT\n\nNOTE Draft annotations ignored\n\n00:04.500 --> 00:05.500 align:start\nCopper queue enabled.\n", encoding="utf-8")
    # The paired text tracks and the video without subtitles share a directory.
    video_id = run("large-source", "register", workspace, source, "mp4", "test", "--files-per-part", 1)["source_id"]
    run("large-source", "scan", workspace, video_id)
    audio_id = run("ingest", "--root", recordings, "--data-dir", workspace, "--extensions", "wav", "--embedding", "test")["source_id"]

    def search(query, *extra):
        return run("search", query, "--data-dir", workspace, "--retrieval-mode", "lexical",
                   "--top-k", "15", "--hops", "0", *extra)["evidence"]

    def ref(hit):
        return ("--data-dir", workspace, "--object-id", hit["object_id"], "--file-version", hit["source"]["version"])

    first = search("zircon route fallback")[0]
    second = search("copper queue enabled")[0]
    for hit, path, bounds in ((first, srt, (1500, 3150)), (second, vtt, (4500, 5500))):
        locator = hit["source"]["visual"]
        assert locator["type"] == "external_subtitle" and locator["name"] == path.name
        assert (locator["start_ms"], locator["end_ms"]) == bounds
        image = run("visual-evidence", *ref(hit))
        assert image["citation"]["source"]["visual"] == locator
        assert base64.b64decode(image["image_base64"]).startswith(b"\xff\xd8")
    utterances = search("silver cartridge")
    matches = [hit for hit in utterances if "silver cartridge" in hit["excerpt"].lower()]
    assert {Path(hit["source"]["path"]).name for hit in matches} == {audio.name, untitled.name}, matches
    audio_hit = next(hit for hit in matches if hit["source"]["visual"]["audio_only"])
    audio_ref = run("audio-evidence", *ref(audio_hit))
    assert audio_ref["citation"]["source"]["visual"]["model"].startswith("whisper-422f1ae4")
    assert base64.b64decode(audio_ref["audio_base64"]).startswith(b"RIFF")
    assert all(item["source"]["visual"]["audio_only"] for item in search("silver cartridge", "--source-id", audio_id))
    srt.write_text("1\n00:00:02,500 --> 00:00:03,000\nNickel route revision approved.\n", encoding="utf-8")
    assert not search("zircon route fallback")
    assert run("evidence", *ref(first))["status"] == "stale"
    assert run("evidence", *ref(second))["status"] == "current"
    run("large-source", "scan", workspace, video_id, "--refresh")
    new = search("nickel route revision")[0]
    assert new["source"]["version"] == first["source"]["version"] + 1
    assert new["source"]["visual"]["start_ms"] == 2500
    run("source-set", "--data-dir", workspace, "--source-id", audio_id, "--enabled", "no")
    assert run("evidence", *ref(audio_hit))["status"] == "missing"
    assert "missing" in run("audio-evidence", *ref(audio_hit), success=False)
    assert all(not hit["source"]["visual"]["audio_only"] for hit in search("silver cartridge"))
    print("PASS SRT/VTT time and provenance, sidecar-only rescan, real Whisper video and audio, original playback and permissions", flush=True)


def verify_facts(root, run):
    docs, chat, aliases, workspace = (root / key for key in ("docs", "chat", "project names", "cross-facts"))
    for directory in (docs, chat, aliases):
        directory.mkdir()
    old = "从2026-01-01起，北辰项目负责人为周宁。"
    declaration = "北辰项目（代号 Aurora）"
    new = "自2026-04-01起，由林雨接手Aurora项目。"
    (docs / "facts.md").write_text(old + "\nAurora 项目最多重试 3 次。", encoding="utf-8")
    mapping = aliases / "project.md"
    mapping.write_text(declaration, encoding="utf-8")
    (chat/"rollout.json").write_text(json.dumps({"conversations": [{"conv_id":"team","title":"Synthetic rollout",
        "messages":[{"message_id":"handoff-01","role":"user","content":new}]}]}, ensure_ascii=False), encoding="utf-8")
    ids={}
    for directory, extension in ((docs,"md"),(chat,"json"),(aliases,"md")):
        ids[directory]=run("large-source","register",workspace,directory,extension,"test","--files-per-part",1)["source_id"]
        run("large-source","scan",workspace,ids[directory])

    def search(query,*options):
        return run("search",query,"--data-dir",workspace,"--retrieval-mode","prepared","--top-k","4","--hops","1",
                   *options)["context"]["citations"]

    def state(citations):
        return {(value,row["decision"]["state"]) for row in citations if row.get("decision") for value in row["decision"]["values"]}

    current=search("北辰项目现在由谁接手")
    assert state(current)=={("林雨","confirmed")},current
    assert any(row["excerpt"]==declaration for row in current),current
    assert any(row["excerpt"]==new and row["message"]["message_id"]=="handoff-01" for row in current)
    assert state(search("Aurora 的负责人 2026-02-01"))=={("周宁","confirmed")}
    assert state(search("北辰项目最多能重试几次"))=={("3","pending")}
    for row in current:
        evidence=run("evidence","--data-dir",workspace,"--object-id",row["object_id"],"--file-version",row["file_version"])
        assert evidence["status"]=="current" and row["excerpt"] in evidence["text"]

    collision=aliases/"ambiguous.md"
    collision.write_text("南辰项目（代号 Aurora）",encoding="utf-8")
    run("large-source","scan",workspace,ids[aliases],"--refresh")
    ambiguous=state(search("Aurora 由谁接手"))
    assert ("林雨","pending") in ambiguous and all(status=="pending" for _,status in ambiguous), ambiguous
    collision.unlink()
    run("large-source","scan",workspace,ids[aliases],"--refresh")
    run("source-set","--data-dir",workspace,"--source-id",ids[aliases],"--enabled","no")
    assert state(search("北辰项目现在由谁接手"))=={("周宁","confirmed")}
    assert "林雨" not in json.dumps(search("北辰项目现在由谁接手","--source-id",ids[docs]),ensure_ascii=False)
    run("source-set","--data-dir",workspace,"--source-id",ids[aliases],"--enabled","yes")
    mapping.write_text("alias withdrawn outside the index",encoding="utf-8")
    assert state(search("Aurora 的负责人"))=={("林雨","pending")}
    print("PASS alias binding across partitions, natural paraphrase, historical lookup, ambiguity, stale proof and scope",flush=True)


def main():
    parser=argparse.ArgumentParser()
    for arg in ("--kb","--ffmpeg","--whisper","--model"):
        parser.add_argument(arg,type=Path,required=True)
    parser.add_argument("--only",choices=["media","facts"])
    options=parser.parse_args()
    ffmpeg=options.ffmpeg.resolve()
    env={**os.environ,"KB_FFMPEG_PATH":str(ffmpeg),"KB_FFPROBE_PATH":str(ffmpeg.with_name("ffprobe.exe")),
         "KB_WHISPER_CLI":str(options.whisper.resolve()),"KB_WHISPER_MODEL":str(options.model.resolve()),
         "KB_WHISPER_LANGUAGE":"auto"}
    env.pop("KB_OCR_TESSERACT",None)

    def run(*args,success=True):
        r=subprocess.run([str(options.kb.resolve()),*map(str,args)],env=env,encoding="utf-8",errors="replace",
                         capture_output=True,timeout=180)
        if not success:
            assert r.returncode,r.stdout
            return r.stderr
        assert r.returncode==0,(args,r.stderr)
        return json.loads(r.stdout)

    with tempfile.TemporaryDirectory(prefix="kb-transcripts-") as folder:
        root=Path(folder)
        if options.only in (None,"media"):
            (root/"media").mkdir()
            verify_media(root/"media",run,ffmpeg)
        if options.only in (None,"facts"):
            (root/"facts").mkdir()
            verify_facts(root/"facts",run)


if __name__=="__main__":
    main()
