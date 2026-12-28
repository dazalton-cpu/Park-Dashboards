"""The reels' AI presenter: an invented woman (nobody real) with a computer-made British voice. YouTube reels only, never
the website (Daz, 28 Dec).

Everything she does is made once and kept in assets/presenter/, so the daily reels need no AI tools, downloads or accounts,
only these files. Voice clips come from tools/presenter_voice.py; the on-camera clips were filmed on a cloud machine with
the scripts in the project folder shorts/presenter/source/.
  open-mon.mp4 ... open-sun.mp4   her opening on camera, one per weekday
  end-1.mp4                       her ending on camera
  voice/place-<n>-<park>.ogg      "Number three, Thorpe Park."  (1 is "And our number one is Thorpe Park.")
  voice/wait-<n>.ogg              "Forecast average, 15 minutes."
  voice/recap.ogg                 the line over the full rundown
"""
import os
import re
import subprocess

import numpy as np

CLIPS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "presenter")
WORDS = {2: "two", 3: "three", 4: "four", 5: "five"}
MAX_WAIT = 90  # minutes; a longer forecast average is shown but not read out
RECAP = "That's the full rundown. Which one will you pick?"
END = "Don't forget to like and share, and have a brilliant day out."


def opening_text(weekday):
    return f"Planning a theme park trip this {weekday}? Here are our top UK parks to visit."


def place_text(rank, park):
    name = re.sub(r"\bLEGOLAND\b", "Legoland", park.replace("&", "and")).replace(" World of Adventures", "")
    return f"And our number one is {name}." if rank == 1 else f"Number {WORDS[rank]}, {name}."


def wait_text(minutes):
    return f"Forecast average, {minutes} minute{'' if minutes == 1 else 's'}."


def video(name):
    return os.path.join(CLIPS, name + ".mp4")


def voice_file(name):
    return os.path.join(CLIPS, "voice", name + ".ogg")


def sound(path, rate, tempo=1.0):
    """A clip's sound as mono floats, optionally spoken faster."""
    pcm = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", path, *(["-af", f"atempo={tempo:.3f}"] if tempo > 1 else []),
                          "-f", "s16le", "-ac", "1", "-ar", str(rate), "-"], capture_output=True, check=True).stdout
    return np.frombuffer(pcm, np.int16).astype(float) / 32768


def park_line(rank, slug, wait, rate, room):
    """The line over one park: its place, then its forecast average queue if there is one. Spoken a little faster if it
    doesn't fit in `room` seconds; if it still doesn't, the queue is left to the screen."""
    place = voice_file(f"place-{rank}-{slug}")
    if wait is not None and 0 < wait <= MAX_WAIT:
        def line(tempo):
            return np.concatenate([sound(place, rate, tempo), np.zeros(int(.1 * rate)), sound(voice_file(f"wait-{wait}"), rate, tempo)])
        v = line(1.0)
        if len(v) > room * rate:
            v = line(min(1.2, len(v) / (room * rate) * 1.02))
        if len(v) <= room * rate:
            return v
    return sound(place, rate)


def missing(weekday, ranked):
    """The files needed for a reel that haven't been made: weekday "tue", ranked = park slugs, best first."""
    need = [video("open-" + weekday), video("end-1"), voice_file("recap")]
    need += [voice_file(f"place-{i + 1}-{s}") for i, s in enumerate(ranked)]
    return [os.path.relpath(p, CLIPS) for p in need if not os.path.exists(p)]
