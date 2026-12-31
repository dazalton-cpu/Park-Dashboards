#!/usr/bin/env python3
"""Makes the AI presenter's voice clips (see presenter.py). Run by hand when a UK park or ride is added or the wording changes:
  pip install kokoro-onnx soundfile && python tools/presenter_voice.py KOKORO_FOLDER [--who him] [--new] [--openings FOLDER]
KOKORO_FOLDER holds kokoro-v1.0.onnx and voices-v1.0.bin (Apache 2.0) from
https://github.com/thewh1teagle/kokoro-onnx/releases/tag/model-files-v1.0. --openings also writes the sound for her
on-camera clips there, for the lip-sync step. --who him makes the man's clips: only the ones Saturday's reel needs. --new makes only the clips that don't exist yet."""
import argparse
import json
import os
import subprocess
import sys
from datetime import date

import numpy as np
import soundfile as sf
from kokoro_onnx import Kokoro

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import presenter  # noqa: E402

RATE, LIFT = 24000, 1.02  # LIFT raises the voice a touch
# "Voice C" (Daz, 28 Dec: a softer tone): a blend of three voices, spoken calmly, with the sharp top end turned down
BLEND = {"bf_lily": .6, "bf_isabella": .25, "af_nicole": .15}
SOFT = ("equalizer=f=220:t=q:w=1:g=1.5,equalizer=f=3200:t=q:w=1:g=-2.5,highshelf=f=6500:g=-3,"
        "acompressor=threshold=0.12:ratio=2:attack=15:release=180")
HIS_BLEND = {"bm_george": .6, "bm_daniel": .4}
HIS_SOFT = ("equalizer=f=3200:t=q:w=1:g=-1.5,highshelf=f=6500:g=-2,"
            "acompressor=threshold=0.12:ratio=2:attack=15:release=180")
# espeak's British sounds in the symbols Kokoro was trained on (kokoro-onnx passes them on raw, which hurts the accent)
SOUNDS = (("aɪ", "I"), ("aʊ", "W"), ("eɪ", "A"), ("əʊ", "Q"), ("ɔɪ", "Y"), ("dʒ", "ʤ"), ("tʃ", "ʧ"), ("eə", "ɛː"), ("iə", "ɪə"),
          ("ɐ", "ə"), ("r", "ɹ"), ("ˈaltən", "ˈɔːltən"), ("pˈɒltənz", "pˈɔːltənz"))  # the last two: Alton, Paultons


def speak(k, text, speed, who="her"):
    sounds = k.tokenizer.phonemize(text, "en-gb")
    for a, b in SOUNDS:
        sounds = sounds.replace(a, b)
    blend, soft, lift = (HIS_BLEND, HIS_SOFT, 1) if who == "him" else (BLEND, SOFT, LIFT)
    voice = sum(w * k.get_voice_style(v) for v, w in blend.items()).astype(np.float32)
    a, _ = k.create(sounds, voice=voice, speed=speed, is_phonemes=True)
    a = np.interp(np.arange(0, len(a), lift), np.arange(len(a)), a)
    loud = np.where(np.abs(a) > .01)[0]
    a = a[max(loud[0] - 240, 0):loud[-1] + 1200]
    raw = (a / np.abs(a).max() * .85).astype(np.float32).tobytes()
    fmt = ["-f", "f32le", "-ar", str(RATE), "-ac", "1"]
    out = subprocess.run(["ffmpeg", "-loglevel", "error", *fmt, "-i", "-", "-af", soft, *fmt, "-"], input=raw, capture_output=True, check=True)
    a = np.frombuffer(out.stdout, np.float32)
    return a / np.abs(a).max() * .85


def rides(slug):
    """The park's rides the site can put in a plan (build.py's rule: no shows, meets, shuttles or play areas)."""
    path = os.path.join(ROOT, "docs", "rides", slug + ".json")
    if not os.path.exists(path):
        return []
    import build
    with open(path, encoding="utf-8") as f:
        found = json.load(f)["rides"]
    return [r for r, x in found.items() if x.get("kind") != "show" and not build.NO_PICK.search(r)]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("kokoro")
    ap.add_argument("--openings")
    ap.add_argument("--new", action="store_true")
    ap.add_argument("--who", choices=["her", "him"], default="her")
    a = ap.parse_args()
    k = Kokoro(os.path.join(a.kokoro, "kokoro-v1.0.onnx"), os.path.join(a.kokoro, "voices-v1.0.bin"))
    with open(os.path.join(ROOT, "config.json"), encoding="utf-8") as f:
        parks = [p for p in json.load(f)["parks"] if (p.get("country") or "United Kingdom") == "United Kingdom"]
    lines = {f"place-{r}-{p['slug']}": presenter.place_text(r, p["label"]) for p in parks for r in range(1, 6)}
    lines.update({f"wait-{m}": presenter.wait_text(m) for m in range(1, presenter.MAX_WAIT + 1)})
    lines["recap"], lines["plan"] = presenter.RECAP, presenter.PLAN
    lines.update({f"pct-{n}": presenter.pct_text(n) for n in range(500, 1001)})
    lines.update({f"time-{m // 60:02d}{m % 60:02d}": presenter.time_text(m) for m in presenter.DAY})
    for p in parks:  # every ride the day plan can pick
        for ride in rides(p["slug"]):
            for order, words in presenter.ORDER.items():
                name = os.path.splitext(os.path.basename(presenter.ride_file(order, ride)))[0]
                lines[name] = words.format(presenter.ride_name(ride))
    if a.who == "him":
        lines = {k_: v for k_, v in lines.items() if k_ == "recap" or k_.startswith(("place-", "pct-"))}
    if a.new:
        lines = {k_: v for k_, v in lines.items() if not os.path.exists(presenter.voice_file(k_, a.who))}
    os.makedirs(os.path.dirname(presenter.voice_file("x", a.who)), exist_ok=True)
    longest = {}
    for name, text in lines.items():
        v = speak(k, text, 1.0, a.who)
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "f32le", "-ar", str(RATE), "-ac", "1", "-i", "-",
                        "-c:a", "libopus", "-b:a", "40k", presenter.voice_file(name, a.who)], input=v.astype(np.float32).tobytes(), check=True)
        kind = name.split("-")[0]
        longest[kind] = max(longest.get(kind, (0, "")), (round(len(v) / RATE, 2), text))
    print(len(lines), "voice clips; longest:", longest)
    if a.openings:
        days = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
        clips = {f"open-{d[:3].lower()}": presenter.opening_text(d) for d in days}
        clips.update({f"day-{p['slug']}": presenter.day_text(p["label"]) for p in parks})
        clips.update({"week": presenter.WEEK, "end-1": presenter.END})
        if a.who == "him":
            clips = {k_: clips[k_] for k_ in ("week", "end-1")}
        for name, text in clips.items():
            if a.new and all(os.path.exists(presenter.video(name, date(2027, m, 1), a.who)) for m in (1, 4, 7, 10)):
                continue
            v = np.concatenate([np.zeros(int(.12 * RATE)), speak(k, text, 1.02 if a.who == "him" else .95, a.who), np.zeros(int(.35 * RATE))])
            sf.write(os.path.join(a.openings, name + ".wav"), v, RATE)


if __name__ == "__main__":
    main()
