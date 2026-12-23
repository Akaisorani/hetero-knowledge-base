"""Offline English transcription evaluation. Reference files stay on the host.

The input is a JSON array of {start, end, text, terms, turns}. All times
are absolute milliseconds on the imported audio. Each optional turn is an
annotated speech interval [start, end, speaker]. Use independent utterances
or clips with silence between them. Spoken repetitions count. No upload
and no verbatim transcription in the printed diagnostics.
"""

import argparse
from collections import Counter
import json
from pathlib import Path
import re


def normalize(text):
    text = text.lower().replace("’", "'")
    text = re.sub(r"\b(\w+)'re\b", r"\1 are", text)
    text = re.sub(r"([0-9])([a-z])", r"\1 \2", text)
    words = re.sub(r"[^a-z0-9\u3400-\u9fff]+", " ", text.replace("'", "")).split()
    numbers = {"one": "1", "two": "2", "three": "3", "ten": "10"}
    words = [numbers.get(w, w) for w in words if w not in ("uh", "um", "ah", "erm")]
    # Accept letters spelled out as individual tokens, e.g. "A P I".
    return re.sub(
        r"\b[a-z0-9](?: [a-z0-9])+\b",
        lambda m: m.group().replace(" ", ""),
        " ".join(words),
    )


def edit_count(a, b):
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        new = [i]
        for j, y in enumerate(b, 1):
            new.append(min(new[-1] + 1, row[j] + 1, row[j - 1] + (x != y)))
        row = new
    return row[-1]


def dominant(rows, start, end):
    counts = Counter()
    for r in rows:
        overlap = min(r["end"], end) - max(r["start"], start)
        if overlap > 0:
            counts[r["voice"]] += overlap
    return counts.most_common(1)[0][0] if counts else 0


def score(clips, rows):
    errors = words = found = total = changes = detected = stable = same = unassigned = 0
    last_end = 0
    for clip in clips:
        a, b = clip["start"], clip["end"]
        if a < last_end or b <= a:
            raise ValueError("Expected ordered, non-overlapping clips")
        last_end = b
        if clip.get("text"):
            expected = normalize(clip["text"])
            hypothesis = normalize(
                " ".join(
                    r["text"] for r in rows if 2 * a <= r["start"] + r["end"] < 2 * b
                )
            )
            words += len(expected.split())
            errors += edit_count(expected.split(), hypothesis.split())
            for key in clip.get("terms", []):
                term = " " + normalize(key) + " "
                if not term.strip() or term not in " " + expected + " ":
                    raise ValueError("Term missing from reference")
                total += 1
                found += int(term in " " + hypothesis + " ")
        previous = None
        for start, end, who in clip.get("turns", []):
            if not (a <= start < end <= b):
                raise ValueError("Speech interval outside clip")
            voice = dominant(rows, start, end)
            unassigned += int(not voice)
            if previous:
                person, number = previous
                if person != who:
                    changes += 1
                    detected += int(bool(number and voice and number != voice))
                else:
                    same += 1
                    stable += int(bool(number and voice == number))
            previous = (who, voice)
    return dict(
        words=words,
        edits=errors,
        wer=round(errors / words, 4) if words else None,
        terms_found=found,
        terms=total,
        changes_detected=detected,
        changes=changes,
        same_speaker_retained=stable,
        same_speaker_pairs=same,
        unassigned=unassigned,
    )


def load(path):
    return json.loads(Path(path).read_text("utf-8-sig"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("reference")
    parser.add_argument("results", nargs="+", help="JSON files containing a rows array")
    args = parser.parse_args()
    for path in args.results:
        print(Path(path).name, score(load(args.reference), load(path)["rows"]))
