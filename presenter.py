"""The reels' AI presenter: an invented woman (nobody real) with a computer-made British voice. YouTube reels only, never
the website (Daz, 28 Dec).

Everything she does is made once and kept in assets/presenter/, so the daily reels need no AI tools, downloads or accounts,
only these files. Voice clips come from tools/presenter_voice.py; the on-camera clips were filmed on a cloud machine with
the scripts in the project folder shorts/presenter/source/. She dresses for the time of year (Daz, 29 Dec), so each
on-camera clip is there four times, in winter/, spring/, summer/ and autumn/. Openings show her walking through the park,
full length (Daz, 30 Dec: winter first); the ending is a closer shot:
  <season>/open-mon.mp4 ... open-sun.mp4   her opening, one per weekday
  <season>/day-<park>.mp4                  her opening for the park's 7am day plan reel (timeline_reel.py)
  <season>/week.mp4                        her opening for Saturday's availability reel (availability_reel.py)
  <season>/end-1.mp4                       her ending, for every reel
  voice/place-<n>-<park>.ogg      "Number three, Thorpe Park."  (1 is "And our number one is Thorpe Park.")
  voice/wait-<n>.ogg              "Forecast average, 15 minutes."
  voice/recap.ogg                 the line over the full rundown
  voice/pct-<tenths>.ogg          "96.6 percent." (pct-966)
  voice/ride-<first|then|last>-<ride>.ogg   "First, Vampire."
  voice/time-<hhmm>.ogg           "Best time, ten past eleven."
  voice/plan.ogg                  the line over the day plan
The man (who="him", Daz, 30 Dec: her for the daily reels, him for the weekly one) is an invented person too. His clips are in
him/, laid out the same way, with only what Saturday's reel needs: week.mp4, end-1.mp4 and the place, pct and recap voices.
"""
import os
import re
import subprocess
import unicodedata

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


PLAN = "And that's your forecast plan for the day. Save it for later, and check each ride's status before you join the queue."
WEEK = "Which UK parks had the best ride availability this week? Let's count them down."
ORDER = {"first": "First, {}.", "then": "Then, {}.", "last": "And finish with {}."}
HOURS = ("twelve", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven")
PAST = {5: "five", 10: "ten", 15: "quarter", 20: "twenty", 25: "twenty-five", 30: "half"}
DAY = range(9 * 60, 22 * 60 + 1, 5)  # the times she can say, in minutes from midnight


def day_text(park):
    name = place_text(2, park)[len("Number two, "):-1]
    return f"Heading to {name}? Here's which ride to do first."


def pct_text(tenths):
    return f"{tenths / 10:g} percent."  # short, so it always fits; the card says availability


def time_text(minutes):
    h, m = divmod(minutes, 60)
    if m == 0:
        return f"Best time, {HOURS[h % 12]} o'clock."
    return f"Best time, {PAST[m]} past {HOURS[h % 12]}." if m <= 30 else f"Best time, {PAST[60 - m]} to {HOURS[(h + 1) % 12]}."


def ride_name(ride):
    """A ride's name as she says it: no trademark signs, shouted capitals or subtitles."""
    name = re.split(r": | - |!", re.sub(r"[™®©]", "", ride).replace("’", "'"))[0].replace("&", "and").strip()
    name = re.sub(r"^The Gruffalo River Ride Adventure$", "The Gruffalo River Ride", name.replace("TH13TEEN", "Thirteen").replace("SEA LIFE", "Sea Life"))
    return re.sub(r"\b[A-Z]{4,}\b", lambda m: m[0].title(), name)


def ride_file(order, ride):
    plain = unicodedata.normalize("NFKD", ride_name(ride)).encode("ascii", "ignore").decode().lower().replace("'", "")
    return voice_file(f"ride-{order}-" + re.sub(r"[^a-z0-9]+", "-", plain).strip("-"))


def season(day):
    """Winter is December to February, spring March to May, summer June to August and autumn September to November."""
    return ("winter", "spring", "summer", "autumn")[day.month % 12 // 3]


def folder(who):
    return os.path.join(CLIPS, "him") if who == "him" else CLIPS


def video(name, day, who="her"):
    """An on-camera clip in the clothes for `day`, the day the reel is about."""
    return os.path.join(folder(who), season(day), name + ".mp4")


def voice_file(name, who="her"):
    return os.path.join(folder(who), "voice", name + ".ogg")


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


def ride_lines(order, ride, minutes, rate, room, hit):
    """[(start, sound)] over one ride of the day plan: its name, then its best time as it lights up at `hit` seconds. All
    within `room` seconds, a little faster if need be. A ride with no recording (a new one) gets only its time."""
    name, when = ride_file(order, ride), voice_file(f"time-{minutes // 60:02d}{minutes % 60:02d}")
    clips = [p for p in (name, when) if os.path.exists(p)]
    tempo = min(1.2, max(1.0, 1.02 * sum(len(sound(p, rate)) / rate for p in clips) / (room - .2)))
    out, end = [], .1
    for p in clips:
        v = sound(p, rate, tempo)
        start = max(end, min(hit - .1, room - len(v) / rate)) if p == when else end
        if start + len(v) / rate > room + .15:  # still too long: leave the time to the screen
            break
        out.append((start, v))
        end = start + len(v) / rate + .1
    return out


def pct_line(rank, slug, pct, rate, room, who="her"):
    """The line over one park of the availability reel: its place, then its figure, or the place alone if both don't fit."""
    place, figure = voice_file(f"place-{rank}-{slug}", who), voice_file(f"pct-{f'{pct:.1f}'.replace('.', '')}", who)  # exactly the screen's figure (Daz, 28 Dec)
    v = sound(place, rate)
    if not os.path.exists(figure):
        return v
    for tempo in (1.0, 1.1, 1.2, 1.25, 1.3):
        both = np.concatenate([sound(place, rate, tempo), np.zeros(int(.1 * rate)), sound(figure, rate, tempo)])
        if len(both) <= room * rate:
            return both
    return v


def absent(day, videos, voices, who="her"):
    """Which of these clips haven't been made (the videos in the clothes for `day`)."""
    return [os.path.relpath(p, CLIPS) for p in [*(video(v, day, who) for v in videos), *(voice_file(v, who) for v in voices)] if not os.path.exists(p)]


def missing(day, ranked):
    """The files needed for a reel that haven't been made: day = the date it is about, ranked = park slugs, best first."""
    return absent(day, ["open-" + f"{day:%a}".lower(), "end-1"], ["recap"] + [f"place-{i + 1}-{s}" for i, s in enumerate(ranked)])
