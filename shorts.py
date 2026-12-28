#!/usr/bin/env python3
"""Make vertical (1080 x 1920) chart videos for YouTube Shorts and Facebook Reels from the queue database.

  python shorts.py ride --park disneyland-park-paris --ride "Peter Pan's Flight" \
      --hook "This queue hit 90 minutes." --sub "The ride lasts about 3." --out shorts/peter-pan.mp4

Each video comes with a .txt file beside it holding a suggested title, caption and hashtags.
It comes with an original, royalty-free music score made in code (use --no-music for a silent video).

The site address shown in the video comes from SHORTS_URL when set.
Needs matplotlib and ffmpeg. Reads data/parks.db (python db.py pull), or the file named by --db or PARKS_DB.
"""
import argparse
import html
import json
import math
import re
import os
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import wave
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import matplotlib
import matplotlib.colors
import matplotlib.transforms

matplotlib.use("Agg")
matplotlib.rcParams["font.family"] = ["Inter", "DejaVu Sans"]  # Inter like the site (apt: fonts-inter)
import matplotlib.patheffects as pe  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from matplotlib.collections import PolyCollection  # noqa: E402
from matplotlib.patches import Arc, Circle, Ellipse, FancyBboxPatch, Polygon, Rectangle  # noqa: E402

import presenter  # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))
CHANNEL = "THEME PARK CLOCK"
# No site link in videos for now (Daz, 20 Dec): set SHORTS_URL (e.g. tinyurl.com/ParkDashboards) to show one again
SITE = os.environ.get("SHORTS_URL", "")
CTA = "Like, share and follow for more"
W, H, FPS = 1080, 1920, 30

# The site's dark theme and queue colours (build.py)
# The site's brand (assets/icon.svg, og-image): navy to blue to teal, white text, teal accents
BG, CARD, INK, MUTE, LINE = "#0b1f3a", "#14345c", "#ffffff", "#a9bdd4", "#1f4470"
ACCENT, WARM, PINK = "#5eead4", "#5eead4", "#0e9aa7"
NAVY, BLUE, TEAL = "#0b1f3a", "#14467d", "#0e9aa7"
QUIET, MODERATE, BUSY, VBUSY, OFF = "#18b07b", "#e7b416", "#f2762e", "#e5384f", "#3b5878"


def band(wait, worst):
    """Daz's rule: red is the ride's worst queue, working back in quarters (green is under a quarter of it)."""
    x = wait / worst if worst else 0
    return QUIET if x <= .25 else MODERATE if x <= .5 else BUSY if x <= .75 else VBUSY


def ease(t):
    t = min(max(t, 0.0), 1.0)
    return 1 - (1 - t) ** 3


def load_config():
    with open(os.path.join(ROOT, "config.json")) as f:
        cfg = json.load(f)
    parks = cfg["parks"] if isinstance(cfg, dict) else cfg
    return {p["slug"]: p for p in parks}


def load_photo(path):
    """Crop a photo to fill the 9:16 frame (centred) and return it as an array."""
    img = plt.imread(path)
    h, w = img.shape[:2]
    want = W / H
    if w / h > want:
        nw = int(h * want)
        x0 = (w - nw) // 2
        img = img[:, x0:x0 + nw]
    else:
        nh = int(w / want)
        y0 = (h - nh) // 3
        img = img[y0:y0 + nh]
    step = max(1, img.shape[0] // 960)
    return img[::step, ::step]


PHOTO_DIR = os.path.join(ROOT, "assets", "park-photos")


def park_photo(slug, aspect):
    """A freely licensed photo of the park (assets/park-photos/<slug>.jpg, credited in credits.json),
    cropped a little wider than `aspect` (width/height) so it can pan. Returns (image, credit) or (None, None)."""
    f = os.path.join(PHOTO_DIR, slug + ".jpg")
    try:
        with open(os.path.join(PHOTO_DIR, "credits.json")) as fh:
            c = json.load(fh).get(slug)
    except OSError:
        c = None
    if not c or not os.path.exists(f):
        return None, None
    img = plt.imread(f)
    h, w = img.shape[:2]
    want = aspect * 1.12
    if w / h > want:
        nw = int(h * want)
        img = img[:, (w - nw) // 2:(w - nw) // 2 + nw]
    else:
        nh = int(w / want)
        img = img[(h - nh) // 3:(h - nh) // 3 + nh]
    return img, f"Photo: {c['author']}, {c['licence']} (Wikimedia Commons)"


NO_REEL_EVENINGS = {(12, 25)}  # Daz: no videos on the evening of 25 December (26 December is fine when a park is open the next day)


def open_days(country, cfg):
    """ISO dates on which at least one of the country's parks is advertised open with published hours."""
    opens = set()
    for slug, p in cfg.items():
        if (p.get("country") or "United Kingdom") != country:  # UK parks carry no country
            continue
        try:
            with open(os.path.join(ROOT, "docs", "rides", slug + ".json")) as fh:
                week = json.load(fh).get("week") or []
        except (OSError, ValueError):
            continue
        opens.update(w["d"] for w in week if w.get("s") == "open" and w.get("oc"))  # with published hours
    return opens


def park_closed_on(slug, day):
    """True if the park's published schedule says it is closed on `day` (unknown counts as not closed)."""
    try:
        with open(os.path.join(ROOT, "docs", "rides", slug + ".json")) as fh:
            week = json.load(fh).get("week") or []
    except (OSError, ValueError):
        return False
    return any(w.get("d") == day.isoformat() and w.get("s") == "closed" for w in week)


def reel_day_ok(country, day, cfg):
    """(True, "") if there should be a reel about `day` (made the evening before), else (False, why).
    Daz, 22 and 26 Dec: no videos on 25 December, nor when the parks are closed the following day."""
    eve = day - timedelta(days=1)
    if (eve.month, eve.day) in NO_REEL_EVENINGS:
        return False, f"no reels on the evening of {eve:%-d %B}"
    if day.isoformat() not in open_days(country, cfg):
        return False, f"no {country} park is advertised open on {day:%A %-d %B}"
    return True, ""


def next_forecast_day(country, day, cfg):
    """The next date after `day` that gets a reel: a park in the country is advertised open and its eve isn't one of
    the no-video evenings (so 26 December is skipped). Falls back to the day after `day`."""
    later = sorted(d for d in open_days(country, cfg) if d > day.isoformat()
                   and reel_day_ok(country, date.fromisoformat(d), cfg)[0])
    return date.fromisoformat(later[0]) if later else day + timedelta(days=1)


# Countdown look (Daz, 22 Dec: "colourful and bright and eye catching"). Change these to restyle the reels.
POP = ["#FFD23F", "#FF4F81", "#14E0C6", "#3DA5FF", "#FF8C42"]  # one bright colour per rank (#1 first)
POP_BG = ("#2a0a7a", "#7b2ff7", "#ff4f81")  # vivid violet-to-pink backdrop, used when a park has no photos
PHOTO_SIZE = (640, 1138)  # photos are kept at this size (a little bigger than 9:16) and slowly panned


def _cover(img, size):
    """Crop and scale a PIL image to fill `size` (w, h), keeping the middle (a little above centre)."""
    from PIL import Image
    w, h = img.size
    tw, th = size
    sc = max(tw / w, th / h)
    img = img.resize((max(tw, round(w * sc)), max(th, round(h * sc))), Image.LANCZOS)
    w, h = img.size
    x0, y0 = (w - tw) // 2, max(0, (h - th) // 3)
    return np.asarray(img.crop((x0, y0, x0 + tw, y0 + th)).convert("RGB"))


def park_photos(slug, rides=(), k=3):
    """Freely licensed photos of a park, credited: the site's ride photos (docs/photos/photos.json, from Wikimedia
    Commons under CC licences that allow commercial use with credit) with the rides named on screen first, then
    assets/park-photos. Returns [(image as uint8 array, credit text)]."""
    from PIL import Image
    picks = []
    try:
        with open(os.path.join(ROOT, "docs", "photos", "photos.json"), encoding="utf-8") as fh:
            meta = json.load(fh).get("parks", {}).get(slug) or {}
    except (OSError, ValueError):
        meta = {}
    want = [r.lower() for r in rides]
    # hand-checked ride photos first (ride_photos.json "ok" entries, files and credits in docs/photos/picked.json)
    try:
        with open(os.path.join(ROOT, "ride_photos.json"), encoding="utf-8") as fh:
            checked = json.load(fh).get(slug) or {}
        with open(os.path.join(ROOT, "docs", "photos", "picked.json"), encoding="utf-8") as fh:
            files = json.load(fh).get(slug) or {}
    except (OSError, ValueError):
        checked, files = {}, {}
    hand = [dict(files[v["img"]], names=[ride]) for ride, v in checked.items()
            if v and v.get("ok") and v.get("img") in files and files[v["img"]].get("f") and files[v["img"]].get("lic")]
    seen = {e["f"] for e in hand}
    entries = hand + [e for e in meta.get("rides", []) if e.get("f") and e.get("lic") and e["f"] not in seen]
    entries.sort(key=lambda e: 0 if any(n.lower() in want or any(n.lower() in w or w in n.lower() for w in want)
                                          for n in e.get("names", [])) else 1)
    running = running_rides(slug)
    if running is not None:  # only photos of rides that are running now (no winter-closed rides)
        entries = [e for e in entries if any(_ride_match(n, r) for n in e.get("names", []) for r in running)]
    for e in entries:
        by = re.sub(r"[^\w .,'&()-]", "", e.get("by") or "", flags=re.A).strip() or "Wikimedia Commons"  # fonts lack emoji/CJK
        picks.append((os.path.join(ROOT, "docs", "photos", e["f"]), f"Photo: {by}, {e['lic']}"))
    try:
        with open(os.path.join(PHOTO_DIR, "credits.json")) as fh:
            c = json.load(fh).get(slug)
        if c and os.path.exists(os.path.join(PHOTO_DIR, slug + ".jpg")):
            picks.append((os.path.join(PHOTO_DIR, slug + ".jpg"), f"Photo: {c['author']}, {c['licence']}"))
    except (OSError, ValueError):
        pass
    out = []
    for f, credit in picks:
        try:
            out.append((_cover(Image.open(f), PHOTO_SIZE), credit))
        except Exception as e:  # a broken download shouldn't stop the video
            print(f"Skipping photo {f}: {e}", file=sys.stderr)
        if len(out) == k:
            break
    return out


def _vgrad(cols, n=96):
    y = np.linspace(0, 1, n)[:, None, None]
    c = [np.array(matplotlib.colors.to_rgb(x)) for x in cols]
    seg = (len(c) - 1) * y
    i = np.clip(seg.astype(int), 0, len(c) - 2)
    f = seg - i
    return np.take(np.stack(c), i[..., 0], axis=0) * (1 - f) + np.take(np.stack(c), i[..., 0] + 1, axis=0) * f


_SHADE = None


def shade(fig, z=2):
    """Dark fades at the top and bottom of a photo so white text stays readable on a phone."""
    global _SHADE
    if _SHADE is None:
        y = np.linspace(0, 1, 240)
        a = np.clip(np.maximum((.34 - y) / .34 * .7, (y - .55) / .45 * .8), 0, 1)
        _SHADE = np.zeros((240, 4, 4))
        _SHADE[..., 3] = a[:, None]
        _SHADE[..., :3] = matplotlib.colors.to_rgb("#0a0a23")
    ax = fig.add_axes([0, 0, 1, 1], zorder=z)
    ax.imshow(_SHADE, aspect="auto", interpolation="bilinear")
    ax.axis("off")


def show_photo(fig, img, u, alpha=1.0, z=1):
    """Full-screen photo, panned across by u (0..1), with a slight zoom."""
    ih, iw = img.shape[:2]
    vw, vh = int(iw / 1.08), int(ih / 1.08)
    x0 = int((iw - vw) * u)
    y0 = int((ih - vh) * (.5 + .3 * (u - .5)))
    ax = fig.add_axes([0, 0, 1, 1], zorder=z)
    ax.imshow(img[y0:y0 + vh, x0:x0 + vw], aspect="auto", alpha=alpha, interpolation="bilinear")
    ax.axis("off")


def best_window(db, park, day, daytime):
    """Minutes-of-day window for the 'plan your day' tip, based on the park's advertised hours that day:
    from 30 minutes after opening to an hour before closing. Parks that open in the morning stop at 19:00,
    so a day park isn't told to queue at night, while an evening park (say 17:00-23:00) is judged on its own hours.
    --daytime HH:MM-HH:MM overrides it."""
    if daytime and daytime != "auto":
        return [int(x[:2]) * 60 + int(x[3:5]) for x in daytime.split("-")]
    row = sqlite3.connect(db).execute("SELECT open, close FROM hours WHERE park=? AND date=?", (park, day)).fetchone()
    if not row or not row[0] or not row[1]:
        return 10 * 60, 18 * 60
    o = int(row[0][11:13]) * 60 + int(row[0][14:16])
    c = int(row[1][11:13]) * 60 + int(row[1][14:16])
    if c <= o:  # closes after midnight
        c += 24 * 60
    lo, hi = o + 30, c - 60
    if o < 12 * 60:
        hi = min(hi, 19 * 60)
    return lo, max(hi, lo + 60)


def ride_day(db, park, ride, day):
    con = sqlite3.connect(db)
    if not day:
        day = con.execute("SELECT max(day) FROM queue_readings WHERE park=? AND ride=?", (park, ride)).fetchone()[0]
    rows = con.execute(
        "SELECT local_time, is_open, wait_minutes FROM queue_readings WHERE park=? AND ride=? AND day=? ORDER BY ts_utc",
        (park, ride, day)).fetchall()
    if not rows:
        sys.exit(f"No readings for {ride!r} at {park} on {day}")
    # One reading per clock minute, and skip leading/trailing closed readings (before opening, after closing)
    seen, out = set(), []
    for t, is_open, wait in rows:
        if t in seen:
            continue
        seen.add(t)
        out.append((t, bool(is_open), int(wait or 0)))
    while out and not out[0][1]:
        out.pop(0)
    while out and not out[-1][1]:
        out.pop()
    return day, out


SR = 44100


def _lowpass(x, cutoff):
    """Brick-wall low-pass through the FFT (numpy only)."""
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1 / SR)
    X[f > cutoff] *= np.exp(-((f[f > cutoff] - cutoff) / (cutoff * .5)) ** 2)
    return np.fft.irfft(X, len(x))


def _hz(note):
    names = {"C": -9, "C#": -8, "D": -7, "Eb": -6, "E": -5, "F": -4, "F#": -3, "G": -2, "Ab": -1, "A": 0, "Bb": 1, "A#": 1,
             "B": 2}
    return 440 * 2 ** ((names[note[:-1]] + 12 * (int(note[-1]) - 4)) / 12)


def score(total, hits, tick_from, tick_to, pulse_from, lift_at, with_drums=True):
    """An original, royalty-free dramatic cue, timed to the video's scene changes.
    Minor-key strings and a pulsing bass build to the peak, boom hits land on each reveal,
    a clock ticks while the question is asked, and it lifts to a major key for the 'plan your day' answer."""
    n = int(total * SR)
    t = np.arange(n) / SR
    beat = .6  # 100 bpm
    pad = np.zeros(n)
    bass = np.zeros(n)
    minor = [("D3", "F3", "A3", "D2"), ("Bb2", "D3", "F3", "Bb1"), ("F3", "A3", "C4", "F2"), ("A2", "C#3", "E3", "A1")]
    major = [("D3", "F#3", "A3", "D2"), ("G2", "B2", "D3", "G1"), ("A2", "C#3", "E3", "A1"), ("D3", "F#3", "A3", "D2")]
    bar = 4 * beat
    k, k_lift = 0, None
    start = 0.0
    while start < total:
        lifted = start >= lift_at
        if lifted and k_lift is None:
            k_lift = k
        prog = major if lifted else minor
        chord = prog[(k - (k_lift or 0)) % 4]
        if start < lift_at < start + bar:
            end = lift_at  # cut the bar short so the key change lands on the reveal
        elif lifted and (k - k_lift) % 4 == 3:
            end = total
        else:
            end = min(start + bar, total)
        a, b = int(start * SR), int(end * SR)
        seg = t[a:b] - start
        env = np.minimum(1, seg / .35) * np.minimum(1, (end - start - seg) / .4 + .05)
        for note in chord[:3]:
            f = _hz(note)
            for det in (-.004, 0, .005):
                pad[a:b] += env * (2 * ((f * (1 + det) * seg) % 1) - 1) * .06
        # bass ostinato: eighth notes on the root, only once the story starts
        root = _hz(chord[3])
        e = 0.0
        while start + e < end:
            if start + e >= pulse_from:
                ea = int((start + e) * SR)
                eb = min(n, ea + int(.28 * SR))
                ss = (np.arange(eb - ea)) / SR
                bass[ea:eb] += np.exp(-ss * 9) * (np.sin(2 * np.pi * root * ss) + .4 * np.sin(4 * np.pi * root * ss))
            e += beat / 2
        k += 1
        start = end
    pad = _lowpass(pad, 1600)
    # bass builds from the question up to the final reveal
    build = np.clip((t - pulse_from) / max(lift_at - pulse_from, 1), 0, 1)
    bass *= .25 + .45 * build
    mix = pad * (.55 + .45 * build) + bass

    # clock ticks while the question is asked
    tt = tick_from
    while tt < tick_to:
        a = int(tt * SR)
        b = min(n, a + int(.05 * SR))
        ss = np.arange(b - a) / SR
        mix[a:b] += np.sin(2 * np.pi * (2400 if int((tt - tick_from) / beat) % 2 else 1800) * ss) * np.exp(-ss * 160) * .35
        tt += beat

    # riser into the peak
    rng = np.random.default_rng(7)
    peak = hits[-2] if len(hits) > 1 else hits[-1]
    a, b = int(max(0, peak - 2.2) * SR), int(peak * SR)
    noise = _lowpass(rng.standard_normal(b - a), 5000)
    mix[a:b] += noise * np.linspace(0, 1, b - a) ** 3 * .25

    # boom hits
    for h in hits:
        a = int(h * SR)
        b = min(n, a + int(1.8 * SR))
        ss = np.arange(b - a) / SR
        freq = 45 + 75 * np.exp(-ss * 14)
        phase = 2 * np.pi * np.cumsum(freq) / SR
        boom = np.sin(phase) * np.exp(-ss * 2.6)
        crack = _lowpass(rng.standard_normal(b - a), 1200) * np.exp(-ss * 18) * .8
        mix[a:b] += (boom + crack) * .9

    if with_drums:
        dr = drums(total, beat, 4, pulse_from, lift_at, peak, "dramatic")
        mix = mix / (np.abs(mix).max() + 1e-9) * .7 + dr / (np.abs(dr).max() + 1e-9) * .6
    mix = np.tanh(mix * 1.3)
    fade_in = np.minimum(1, t / .3)
    fade_out = np.minimum(1, (total - t) / 1.8)
    mix *= fade_in * fade_out
    mix /= np.abs(mix).max() + 1e-9
    return (mix * .89 * 32767).astype(np.int16)


# Music style per park: fairy-tale parks get the magical waltz, the rest the dramatic score.
MAGICAL_PARKS = ("disney", "magic-kingdom", "epcot", "hollywood-studios", "animal-kingdom", "efteling", "legoland",
                 "toverland", "plopsaland", "puy-du-fou")


def music_style(slug, choice):
    if choice and choice != "auto":
        return choice
    return "magical" if any(k in slug for k in MAGICAL_PARKS) else "dramatic"


def _bell(f, dur, decay=3.0):
    ss = np.arange(int(dur * SR)) / SR
    return (np.sin(2 * np.pi * f * ss) + .35 * np.sin(2 * np.pi * f * 4.01 * ss) * np.exp(-ss * 6)
            + .15 * np.sin(2 * np.pi * f * 2.76 * ss)) * np.exp(-ss * decay)


def _add(buf, at, x, gain=1.0):
    a = int(at * SR)
    if a >= len(buf):
        return
    b = min(len(buf), a + len(x))
    buf[a:b] += x[:b - a] * gain


def score_magical(total, hits, tick_from, tick_to, pulse_from, lift_at, with_drums=True):
    """An original fairy-tale waltz (3/4): celesta arpeggios, harp sweeps, soft strings and a ticking clock.
    It turns wistful in a minor key while the queue builds, then lifts back to the major key for the answer."""
    n = int(total * SR)
    t = np.arange(n) / SR
    beat = .42  # 3/4 at about 143 bpm, one bar = 1.26 s
    bar = 3 * beat
    pad = np.zeros(n)
    low = np.zeros(n)
    bells = np.zeros(n)
    intro = [("D4", "F#4", "A4", "D3"), ("B3", "D4", "F#4", "B2"), ("G3", "B3", "D4", "G2"), ("A3", "C#4", "E4", "A2")]
    tense = [("B3", "D4", "F#4", "B2"), ("G3", "B3", "D4", "G2"), ("E3", "G3", "B3", "E2"), ("F#3", "A#3", "C#4", "F#2")]
    lift = [("D4", "F#4", "A4", "D3"), ("G3", "B3", "D4", "G2"), ("A3", "C#4", "E4", "A2"), ("D4", "F#4", "A4", "D3")]
    k, start = 0, 0.0
    while start < total:
        if start < lift_at <= start + bar:
            end = lift_at
        else:
            end = min(start + bar, total)
        prog = lift if start >= lift_at else tense if start >= pulse_from else intro
        chord = prog[(k // 2) % 4]  # two bars per chord
        last = start >= lift_at and (k // 2) % 4 == 3
        if last:
            end = total
        a, b = int(start * SR), int(end * SR)
        seg = t[a:b] - start
        env = np.minimum(1, seg / .25) * np.minimum(1, (end - start - seg) / .3 + .1)
        for note in chord[:3]:
            f = _hz(note)
            pad[a:b] += env * (np.sin(2 * np.pi * f * seg) + .3 * np.sin(2 * np.pi * 2 * f * seg)
                               + .2 * np.sin(2 * np.pi * 3.003 * f * seg)) * .05
        # oom-pah-pah: bass on 1, light chord on 2 and 3
        for j in range(3):
            at = start + j * beat
            if at >= end:
                break
            if j == 0:
                _add(low, at, _bell(_hz(chord[3]), .9, 4.5), .5)
            elif start >= pulse_from * .6:
                for note in chord[:3]:
                    _add(low, at, _bell(_hz(note), .3, 12), .12)
        # celesta: arpeggio two octaves up, eighth notes
        tones = [2 * _hz(x) for x in chord[:3]] + [4 * _hz(chord[0])]
        pattern = [0, 1, 2, 3, 2, 1] if (k % 2 == 0) else [3, 2, 1, 2, 3, 1]
        for j, idx in enumerate(pattern):
            at = start + j * beat / 2
            if at >= end:
                break
            _add(bells, at, _bell(tones[idx], 1.2, 3.5), .16 if start >= pulse_from else .11)
        k += 1
        start = end
    pad = _lowpass(pad, 3000)
    mix = pad + low + _lowpass(bells, 9000)

    # ticking clock (a crocodile might be near...) while the question is asked
    tt = tick_from
    while tt < tick_to:
        _add(mix, tt, _bell(2600 if int((tt - tick_from) / beat) % 2 else 2000, .06, 120), .3)
        tt += beat

    # harp sweeps and twinkles on each reveal
    harp = [_hz(x) for x in ("D3", "F#3", "A3", "D4", "F#4", "A4", "D5", "F#5", "A5", "D6")]
    for i, h in enumerate(hits):
        for j, f in enumerate(harp):
            _add(mix, h - .35 + j * .035, _bell(f, 1.6, 2.2), .11)
        ss = np.arange(int(1.2 * SR)) / SR  # soft timpani under the sweep
        freq = 70 + 40 * np.exp(-ss * 10)
        _add(mix, h, np.sin(2 * np.pi * np.cumsum(freq) / SR) * np.exp(-ss * 3.5), .5 if i else .3)
    # sparkle rising into the peak
    peak = hits[-2] if len(hits) > 1 else hits[-1]
    for j in range(16):
        _add(mix, peak - 1.6 + j * .1, _bell(_hz("D5") * 2 ** (j / 12), .5, 6), .05 + .01 * j)

    if with_drums:
        dr = drums(total, beat, 3, pulse_from, lift_at, peak, "magical")
        mix = mix / (np.abs(mix).max() + 1e-9) * .7 + dr / (np.abs(dr).max() + 1e-9) * .6
    mix = np.tanh(mix * 1.2)
    mix *= np.minimum(1, t / .3) * np.minimum(1, (total - t) / 1.8)
    mix /= np.abs(mix).max() + 1e-9
    return (mix * .89 * 32767).astype(np.int16)


_RNG = np.random.default_rng(11)


def _kick():
    """Punchy kick that still reads on phone speakers: a falling body plus a beater click and some drive."""
    ss = np.arange(int(.3 * SR)) / SR
    body = np.sin(2 * np.pi * np.cumsum(60 + 160 * np.exp(-ss * 35)) / SR) * np.exp(-ss * 11)
    click = _RNG.standard_normal(len(ss)) * np.exp(-ss * 400) * .5
    return np.tanh(2.5 * body) * .8 + click



def _snare():
    ss = np.arange(int(.25 * SR)) / SR
    noise = _RNG.standard_normal(len(ss))
    body = _lowpass(noise, 7000) - _lowpass(noise, 900)
    return (body * .9 + .5 * np.sin(2 * np.pi * 190 * ss)) * np.exp(-ss * 16)


def _hat(open_=False):
    ss = np.arange(int(.12 * SR)) / SR
    noise = _RNG.standard_normal(len(ss))
    return (noise - _lowpass(noise, 7000)) * np.exp(-ss * (25 if open_ else 70))


def drums(total, beat, meter, start, lift_at, peak, style):
    """A drum beat that comes in with the story and builds to the peak: kick, snare and hi-hats,
    with a tom fill into the peak. Waltz time (3/4) for the magical score, 4/4 for the dramatic one."""
    n = int(total * SR)
    out = np.zeros(n)
    kick, snare, hat, hat_o = _kick(), _snare(), _hat(), _hat(True)
    # Lock to the music's bar grid: bars run from 0, and restart at the key change (lift_at)
    steps = []
    for seg0, seg1 in ((0.0, lift_at), (lift_at, total)):
        i = 0
        while seg0 + i * beat / 2 < seg1:
            steps.append((seg0 + i * beat / 2, i % (meter * 2)))
            i += 1
    for at, pos in steps:
        if at < start - 1e-6 or at >= total - 1.0:
            continue
        level = .6 + .4 * min(1, max(0, (at - start) / max(peak - start, 1)))
        if peak - 1.2 <= at < peak:  # tom fill into the peak, falling in pitch
            ss = np.arange(int(.3 * SR)) / SR
            f = 170 - 80 * (at - (peak - 1.2)) / 1.2
            _add(out, at, np.sin(2 * np.pi * np.cumsum(f * (1 + .5 * np.exp(-ss * 25))) / SR) * np.exp(-ss * 10), .9)
            continue
        if meter == 3:  # waltz: strong kick on 1, snare on 3, hats on every off-beat
            if pos == 0:
                _add(out, at, kick, 1.0 * level)
            if pos == 4:
                _add(out, at, snare, .55 * level)
            if pos == 2:
                _add(out, at, kick, .45 * level)
            if pos % 2 == 1:
                _add(out, at, hat, .35 * level)
        else:  # 4/4: kick on 1 and 3 (plus the "and" of 3 after the lift), snare on 2 and 4, eighth hats
            if pos in (0, 4) or (at >= lift_at and pos == 5):
                _add(out, at, kick, level)
            if pos in (2, 6):
                _add(out, at, snare, .7 * level)
            _add(out, at, hat_o if pos == 7 else hat, (.35 if pos % 2 else .25) * level)
    return out


def _band(x, lo, hi):
    return _lowpass(x, hi) - _lowpass(x, lo)


def _clack():
    """One chain-lift 'clack': a short metallic knock."""
    ss = np.arange(int(.06 * SR)) / SR
    n = _RNG.standard_normal(len(ss))
    ring = sum(np.sin(2 * np.pi * f * ss) * a for f, a in ((1650, .5), (2450, .35), (3900, .2)))
    return (_band(n, 1200, 6000) * .6 + ring) * np.exp(-ss * 90)


def _passby(dur=1.5):
    """A coaster train screaming past: a sharp swell of wheel roar and wind that peaks fast and drops away,
    pitched down as it passes (Doppler). Kept in the 500 Hz-6 kHz range so it carries on phone speakers.
    Returns (samples, pan) where pan runs -1 (left) to +1 (right) as the train goes by."""
    k = int(dur * SR)
    tt = np.arange(k) / SR
    c = dur * .4
    env = np.where(tt < c, np.exp(-((tt - c) / (c * .45)) ** 2), np.exp(-((tt - c) / (dur * .22)) ** 2))
    after = .5 + .5 * np.tanh((tt - c) * 14)  # 0 approaching, 1 going away
    wind = _band(_RNG.standard_normal(k), 700, 6000)
    roar = _band(_RNG.standard_normal(k), 350, 1800)
    f0 = 520 - 230 * after  # wheel whine dropping in pitch
    whine = sum(np.sin(2 * np.pi * np.cumsum(f0 * m) / SR) / m for m in (1, 2, 3)) * .35
    clatter = (np.sin(2 * np.pi * 34 * tt) > .7) * _band(_RNG.standard_normal(k), 800, 4000) * .7
    x = wind * (1 - .5 * after) + roar * .8 + whine + clatter
    x = np.tanh(2.2 * x * env / (np.abs(x * env).max() + 1e-9))
    return x, np.tanh((tt - c) * 5)


def _scream(dur=1.6, voices=6):
    """A group 'aaah!' as the train drops: several high voices gliding up then down with vibrato, shaped by
    an 'ah' vowel (formants ~850 Hz, 1250 Hz, 2800 Hz)."""
    k = int(dur * SR)
    tt = np.arange(k) / SR
    out = np.zeros(k)
    for _ in range(voices):
        f = _RNG.uniform(520, 900)
        d0 = _RNG.uniform(0, .15)
        glide = f * (1 + .25 * np.sin(np.pi * np.clip((tt - d0) / (dur * .8), 0, 1)))
        vib = 1 + .03 * np.sin(2 * np.pi * _RNG.uniform(5, 7) * tt)
        ph = 2 * np.pi * np.cumsum(glide * vib) / SR
        src = sum(np.sin(m * ph) / m ** .8 for m in range(1, 9)) + .3 * _RNG.standard_normal(k)
        e = np.clip((tt - d0) / .08, 0, 1) * np.clip((dur - tt) / .5, 0, 1)
        out += src * e * _RNG.uniform(.6, 1)
    v = sum(_band(out, f * .85, f * 1.15) * g for f, g in ((850, 1), (1250, .8), (2800, .45)))
    return v / (np.abs(v).max() + 1e-9)


def _crowd(total):
    """A distant theme park hubbub: many voices' worth of band-limited noise with slow, uneven swells."""
    n = int(total * SR)
    x = _band(_RNG.standard_normal(n), 250, 2600)
    mod = np.zeros(n)
    for _ in range(12):  # a dozen 'voices' drifting in and out
        f, ph = _RNG.uniform(.6, 3.2), _RNG.uniform(0, 6.3)
        mod += np.maximum(0, np.sin(2 * np.pi * f * np.arange(n) / SR + ph)) ** 2
    return x * (.4 + mod / mod.max()) / (np.abs(x).max() + 1e-9)


SYNTH_SCREAMS = False  # Daz wants happy on-ride screams; the code-made ones sounded more frightened, so they're off


def ride_roar(slug, rides):
    """A free recording of one of the #1 park's featured rides, if we have one (Daz: 'a roar from the ride at
    number one if it's a rollercoaster'): assets/sounds/rides/<park slug>/<ride name, lower case, a-z0-9 and ->.wav,
    credited in assets/sounds/credits.json under "rides/<slug>/<file>". None when there isn't one."""
    for name in rides:
        f = os.path.join(ROOT, "assets", "sounds", "rides", slug, re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") + ".wav")
        if os.path.exists(f):
            with wave.open(f) as w:
                a = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(float)
                if w.getnchannels() == 2:
                    a = a.reshape(-1, 2).mean(1)
            return a / (np.abs(a).max() + 1e-9)
    return None


def park_sfx_stereo(total, lift_from, drop_at, passes, final_roar=None):
    """Theme park sound effects, made in code so there's nothing to license (Daz, 22 Dec: coasters, screams,
    laughing). A chain lift clacking up to the first drop, then on the drop and each reveal a coaster rushing past
    from left to right with riders screaming, over a soft crowd bed. Recorded clips in assets/sounds/ (freely licensed,
    credited in assets/sounds/credits.json) are mixed in on top. Returns an (n, 2) float array."""
    n = int(total * SR)
    mono = _crowd(total) * .1
    clack = _clack()
    t, gap = lift_from, .2
    while t < drop_at - .25:  # the lift slows as it nears the top
        _add(mono, t, clack, .5)
        t += gap
        gap = min(.32, gap * 1.035)
    for at, clip in recordings(total, drop_at, passes):
        _add(mono, at, clip, 1.0)
    L, R = mono.copy(), mono.copy()
    for i, at in enumerate([drop_at] + list(passes)):
        x, pan = _passby()
        clips = sound_clips()
        rides = clips.get("ride")
        if (final_roar is not None or clips.get("roar")) and i == len(passes):
            # #1: a longer real coaster roar that builds into the reveal (Daz): the #1 park's own ride when we have it
            r = final_roar if final_roar is not None else clips["roar"][0]
            lead = 3.0
            x = r * np.minimum(1, np.arange(len(r)) / (lead * SR)) ** 1.5  # swells up to the reveal
            pan = np.tanh((np.arange(len(r)) / SR - lead) * 1.2)
            if i % 2:
                pan = -pan
            _add(L, at - lead, x * np.sqrt((1 - pan) / 2), 1.15)
            _add(R, at - lead, x * np.sqrt((1 + pan) / 2), 1.15)
            continue
        if rides:  # a real on-ride recording of the train at speed, panned the same way
            r = rides[i % len(rides)][:len(x)]
            x = np.zeros(len(x)); x[:len(r)] = r
        if i % 2:
            pan = -pan  # alternate direction
        _add(L, at - .55, x * np.sqrt((1 - pan) / 2), .75)
        _add(R, at - .55, x * np.sqrt((1 + pan) / 2), .75)
        if not SYNTH_SCREAMS:
            continue
        sc = _scream()
        _add(L, at - .35, sc * np.sqrt((1 - pan[:len(sc)]) / 2) if len(pan) >= len(sc) else sc * .7, .55)
        _add(R, at - .35, sc * np.sqrt((1 + pan[:len(sc)]) / 2) if len(pan) >= len(sc) else sc * .7, .55)
    return np.stack([L[:n], R[:n]], 1)


def park_sfx(total, lift_from, drop_at, passes):
    """Mono version of park_sfx_stereo (kept for callers that mix in mono)."""
    return park_sfx_stereo(total, lift_from, drop_at, passes).mean(1)


def sfx_moments(total, at_list, width=1.4):
    """0..1 curve that is 1 around each coaster pass-by, used to duck the music so the ride cuts through."""
    tt = np.arange(int(total * SR)) / SR
    d = np.zeros_like(tt)
    for at in at_list:
        d = np.maximum(d, np.exp(-((tt - at + .2) / (width / 2)) ** 2))
    return d


def sound_clips():
    """Recorded clips in assets/sounds, by kind ('ride', 'scream', 'laugh'), each normalised to peak 1."""
    d = os.path.join(ROOT, "assets", "sounds")
    clips = {}
    if os.path.isdir(d):
        for f in sorted(os.listdir(d)):
            if f.endswith(".wav"):
                with wave.open(os.path.join(d, f)) as w:
                    a = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(float)
                    if w.getnchannels() == 2:
                        a = a.reshape(-1, 2).mean(1)
                clips.setdefault(re.sub(r"\d*\.wav$", "", f), []).append(a / (np.abs(a).max() + 1e-9))
    return clips


def sound_credits():
    """'Sounds: by (licence), ...' for the caption, from assets/sounds/credits.json (CC BY needs a credit)."""
    f = os.path.join(ROOT, "assets", "sounds", "credits.json")
    if not os.path.exists(f):
        return ""
    seen = []
    for c in json.load(open(f, encoding="utf-8")).values():
        x = f"{c['by']} ({c['lic']})"
        if x not in seen:
            seen.append(x)
    return "Sounds from Wikimedia Commons: " + ", ".join(seen)


def recordings(total, drop_at, passes):
    """(time, samples) for recorded happy screams on the drop and pass-bys, and laughter after every other one."""
    clips = sound_clips()
    out, times = [], [drop_at] + list(passes)
    fade = lambda c: c * np.minimum(1, (len(c) - np.arange(len(c))) / (.3 * SR))
    for i, at in enumerate(times):
        if clips.get("scream"):
            c = clips["scream"][i % len(clips["scream"])][:int(3.5 * SR)]
            c = c + 2.0 * _band(c, 900, 4000)  # lift the voices out of the ride noise so they carry on phones
            out.append((at - .4, fade(c / (np.abs(c).max() + 1e-9)) * 1.5))
        if clips.get("laugh") and i % 2 == 1:
            c = clips["laugh"][i // 2 % len(clips["laugh"])][:int(1.8 * SR)]
            out.append((at + 1.8, fade(c) * .6))
    return out


def write_wav(path, pcm):
    with wave.open(path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((pcm if pcm.ndim == 2 else np.repeat(pcm[:, None], 2, axis=1)).astype(np.int16).tobytes())


class Video:
    """Pipes matplotlib frames straight into ffmpeg."""

    def __init__(self, path):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.p = subprocess.Popen(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{W}x{H}",
             "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18",
             "-preset", "medium", "-movflags", "+faststart", path], stdin=subprocess.PIPE)
        self.fig = plt.figure(figsize=(W / 100, H / 100), dpi=100, facecolor=BG)

    def frame(self, draw, t):
        self.fig.clf()
        draw(self.fig, t)
        self.fig.canvas.draw()
        self.p.stdin.write(self.fig.canvas.buffer_rgba().tobytes())

    def close(self):
        self.p.stdin.close()
        self.p.wait()
        plt.close(self.fig)


# Short disclaimer for video descriptions (Daz, 20 Dec: shortened from the site's disclaimer and availability note)
DISCLAIMER = ("ℹ️ Independent and not affiliated with any park. Data is collected automatically and may contain "
              "errors, and forecasts are a guide only, so check official sources before you travel. Parks work hard "
              "to keep every ride running, and rides pause for reasons like weather or safety checks. Ride "
              "availability isn't a criticism: it's here to help you get the most from your day.")
CREDITS = "Data: Queue-Times.com and ThemeParks.wiki"


# Daz's wording (22 Dec)
FOLLOW = "Like, share and follow. Visit themeparkclock.co.uk for more information"
COVERAGE = ("📊 We only include parks and attractions where data is published. Any without published data are not included in our "
            "figures or forecasting models.")


def describe(question, does, photo_credits, hashtags, sounds=True):
    """The YouTube description for every kind of reel, in Daz's wording (22 Dec): an opening question, then "We use publicly
    available data to <does>" (only say "forecast" where it is one), then the follow line, what's included, disclaimer and credits.
    It mustn't give away what's in the video: no rankings, winners, rides, queues, times or percentages. So photo credits
    are one A to Z list with no park names, because a list by park would show the ranking, and park hashtags are only for
    reels that name the park in the title.
    photo_credits = "photographer, licence" strings; several can be joined with "; "."""
    people = sorted({c.strip() for x in photo_credits if x for c in x.split(";") if c.strip()}, key=str.casefold)
    heard = sound_credits() if sounds else ""
    text = (f"{question}\n\n🎢 We use publicly available data to {does}\n\n🔔 {FOLLOW}\n\n{COVERAGE}\n\n{DISCLAIMER}\n\n{CREDITS}\n"
            + (f"Photos: {'; '.join(people)} (Wikimedia Commons)\n" if people else "")
            + (heard + "\n" if heard else "") + f"\n{hashtags}")
    text = re.sub("[<>]", "", text)
    if len(text.encode()) > 5000:
        sys.exit("The description is too long for YouTube")  # never drop photo credits quietly
    return text

TAGLINE = "Ride performance and forecasting for theme parks\nacross UK, Europe and North America"


_IMG = {}


def _img(name):
    """Brand images from assets/, loaded once."""
    if name not in _IMG:
        f = os.path.join(ROOT, "assets", name)
        img = plt.imread(f) if os.path.exists(f) else None
        if img is not None and name.startswith("channel-logo"):  # rounded-square app-icon corners
            h, w = img.shape[:2]
            if img.shape[2] == 3:
                img = np.dstack([img, np.ones((h, w))])
            img = img.copy()
            r = .18 * w
            yy, xx = np.mgrid[0:h, 0:w]
            cx = np.clip(xx, r, w - 1 - r)
            cy = np.clip(yy, r, h - 1 - r)
            img[..., 3] *= ((xx - cx) ** 2 + (yy - cy) ** 2 <= r * r)
        _IMG[name] = img
    return _IMG[name]


_GRAD = None


def backdrop(fig):
    """The site's navy-to-blue-to-teal gradient, top to bottom (as in the logo and og-image)."""
    global _GRAD
    if _GRAD is None:
        y = np.linspace(0, 1, 96)[:, None, None]
        c = [np.array(matplotlib.colors.to_rgb(x)) for x in (NAVY, BLUE, TEAL)]
        g = np.where(y < .6, c[0] + (c[1] - c[0]) * (y / .6), c[1] + (c[2] - c[1]) * ((y - .6) / .4))
        x = np.linspace(0, 1, 54)[None, :, None]
        _GRAD = np.clip(g * (1 - .18 * x) * .82, 0, 1)  # a little darker so white text and charts pop
    ax = fig.add_axes([0, 0, 1, 1], zorder=-5)
    ax.imshow(_GRAD, aspect="auto", interpolation="bilinear")
    ax.axis("off")


def header(fig, date_txt=None, alpha=1.0):
    # No channel name line at the top: YouTube's own icons and the phone's status bar sit there and it showed the
    # channel anyway (Daz, 22 Dec). Only the date pill, low enough to clear the icons.
    if date_txt:
        fig.patches.append(FancyBboxPatch((.27, .845), .46, .03, boxstyle="round,pad=0,rounding_size=.015",
                                          transform=fig.transFigure, color=ACCENT, alpha=alpha, zorder=5))
        fig.text(.5, .86, date_txt.upper(), ha="center", va="center", color=NAVY, fontsize=21,
                 fontweight="bold", alpha=alpha, zorder=6)


def ease_back(t, k=1.7):
    """Ease-out with a little overshoot, for things that pop into place."""
    t = min(max(t, 0.0), 1.0) - 1
    return 1 + (k + 1) * t ** 3 + k * t ** 2


def _bez(p0, p1, p2, p3, n=60):
    u = np.linspace(0, 1, n)[:, None]
    return (1 - u) ** 3 * p0 + 3 * (1 - u) ** 2 * u * p1 + 3 * (1 - u) * u ** 2 * p2 + u ** 3 * p3


# The channel logo's coaster track (assets/channel-logo.svg, 800 x 800, y down), as a polyline
_TRACK = np.vstack([_bez(*map(np.array, seg)) for seg in (
    ((110, 560), (190, 560), (210, 300), (320, 300)),
    ((320, 300), (420, 300), (400, 500), (500, 500)),
    ((500, 500), (580, 500), (600, 400), (700, 400)))])
_TRACK_S = np.concatenate([[0], np.cumsum(np.hypot(*np.diff(_TRACK, axis=0).T))])


def _track_upto(f):
    """Points of the logo's track from its start to fraction f of its length."""
    L = _TRACK_S[-1] * min(max(f, 0), 1)
    k = int(np.searchsorted(_TRACK_S, L))
    pts = _TRACK[:max(k, 1)]
    if 0 < k < len(_TRACK):
        a = (L - _TRACK_S[k - 1]) / (_TRACK_S[k] - _TRACK_S[k - 1] + 1e-9)
        pts = np.vstack([pts, _TRACK[k - 1] + a * (_TRACK[k] - _TRACK[k - 1])])
    return pts


def animated_logo(fig, rect, te):
    """The channel logo drawn live from its SVG shapes so it can move: the tile pops in, the coaster track
    draws itself, the clock hands spin round and settle on the logo's time, then a train rides the track."""
    pop = ease_back(te / .55)
    if pop <= 0:
        return
    x, y, w, h = rect
    cx, cy = x + w / 2, y + h / 2
    w2, h2 = w * pop, h * pop
    ax = fig.add_axes([cx - w2 / 2, cy - h2 / 2, w2, h2], zorder=3)
    ax.set_xlim(0, 800); ax.set_ylim(800, 0); ax.axis("off")
    tile = FancyBboxPatch((0, 0), 800, 800, boxstyle="round,pad=0,rounding_size=144", lw=0, fc="none")
    ax.add_patch(tile)
    yy, xx = np.mgrid[0:1:64j, 0:1:64j]
    g = (xx + yy) / 2
    c0, c1, c2 = (np.array(matplotlib.colors.to_rgb(c)) for c in ("#0b1f3a", "#14467d", "#0e9aa7"))
    grad = np.where((g < .55)[..., None], c0 + (c1 - c0) * (g / .55)[..., None],
                    c1 + (c2 - c1) * ((g - .55) / .45)[..., None])
    im = ax.imshow(grad, extent=(0, 800, 800, 0), interpolation="bilinear", zorder=0)
    im.set_clip_path(tile)
    for x0, y0 in ((190, 470), (290, 330), (390, 390), (490, 500), (590, 455)):  # support towers rise up
        top = 640 - (640 - y0) * ease((te - .15) / .45)
        ax.plot([x0, x0], [640, top], color="white", alpha=.5, lw=16 * w2 * 1080 / 800 / 1.0 * .72,
                solid_capstyle="round", zorder=1)
    lw = 46 * w2 * 1080 / 800 * .72  # svg units -> points at 1080 px wide, 72 pt per inch at dpi 100
    pts = _track_upto(ease((te - .25) / .7))
    if len(pts) > 1:
        for k, al in ((2.2, .12), (1.6, .2)):  # glow
            ax.plot(pts[:, 0], pts[:, 1], color="#5eead4", lw=lw * k, alpha=al, solid_capstyle="round", zorder=2)
        ax.plot(pts[:, 0], pts[:, 1], color="#5eead4", lw=lw, solid_capstyle="round", zorder=3)
    if te > 1.0:  # a little train rides the track, again and again
        for j in range(3):
            f = ((te - 1.0) / 1.7 - j * .035) % 1
            L = _TRACK_S[-1] * f
            k = min(int(np.searchsorted(_TRACK_S, L)), len(_TRACK) - 1)
            px, py = _TRACK[k]
            ax.add_patch(Circle((px, py - 4), 30, color=POP[j % len(POP)], zorder=4, lw=3, ec="white"))
    ck = ease_back((te - .1) / .5)
    if ck > 0:
        ax.add_patch(Circle((560, 230), 118 * ck, color="white", zorder=5))
        ax.add_patch(Circle((560, 230), 118 * ck, fill=False, ec="#5eead4", lw=10 * w2 * 1080 / 800 * .72, zorder=6))
        for a0 in range(4):
            v = np.array([np.sin(a0 * np.pi / 2), -np.cos(a0 * np.pi / 2)])
            p0, p1 = np.array((560, 230)) + v * 84 * ck, np.array((560, 230)) + v * 102 * ck
            ax.plot(*zip(p0, p1), color="#0b1f3a", alpha=.35, lw=8 * w2 * 1080 / 800 * .72, solid_capstyle="round", zorder=6)
        spin = (1 - ease((te - .2) / 1.3)) * 4 * np.pi  # hands whizz round, then settle
        hl = 22 * w2 * 1080 / 800 * .72
        for ang0, ln in ((0.0, 68), (np.arctan2(50, -30) + np.pi / 2, 58)):  # minute hand up, hour hand to ~4 o'clock
            ang = ang0 + spin * (1 if ln == 68 else 1 / 3)
            ax.plot([560, 560 + ln * ck * np.sin(ang)], [230, 230 - ln * ck * np.cos(ang)], color="#0b1f3a", lw=hl,
                    solid_capstyle="round", zorder=7)
        ax.add_patch(Circle((560, 230), 12 * ck, color="#0b1f3a", zorder=8))


def _icon_axes(fig, x, y, size, rot):
    ax = fig.add_axes([x - size / 2, y - size * W / H / 2, size, size * W / H], zorder=8)
    ax.set_xlim(0, 1); ax.set_ylim(0, 1); ax.axis("off")
    tr = matplotlib.transforms.Affine2D().rotate_deg_around(.5, .5, rot) + ax.transData
    return ax, tr


def _thumb_icon(fig, x, y, size, rot=0, col=NAVY, line=ACCENT):
    """A thumbs-up drawn from shapes (no emoji font needed)."""
    ax, tr = _icon_axes(fig, x, y, size, rot)
    for patch in (FancyBboxPatch((.08, .1), .2, .48, boxstyle="round,pad=0,rounding_size=.05"),  # cuff
                  FancyBboxPatch((.34, .1), .56, .5, boxstyle="round,pad=0,rounding_size=.12"),  # fist
                  Polygon([(.36, .55), (.5, .93), (.62, .95), (.66, .84), (.6, .58)])):  # thumb
        patch.set(color=col, transform=tr)
        ax.add_patch(patch)
    for yy in (.24, .36, .48):  # finger lines
        ax.plot([.62, .9], [yy, yy], color=line, lw=size * 60, transform=tr, solid_capstyle="round")


def _share_icon(fig, x, y, size, rot=0, col=NAVY, line=None):
    """A curved 'share' arrow drawn from shapes."""
    ax, tr = _icon_axes(fig, x, y, size, rot)
    u = np.linspace(0, 1, 30)
    ax.plot(.12 + .4 * (1 - np.cos(u * np.pi / 2)), .1 + .5 * np.sin(u * np.pi / 2), color=col, lw=size * 170,
            solid_capstyle="round", transform=tr)  # rises, then bends to the right...
    ax.add_patch(Polygon([(.5, .36), (.95, .6), (.5, .84)], color=col, transform=tr))  # ...into the arrow head


def _stamp(fig, x, y, size, te, t0, word, icon, col, rot):
    """A rubber stamp that slams onto the card at t0 (Daz, 23 Dec: like and share "stamped on the page"):
    it drops in big, thuds down with a little bounce, throws out an ink ring and a few splats, then sits tilted."""
    p = (te - t0) / .22
    if p <= 0:
        return
    hit = min(1, p)
    sc = 1 + 1.4 * (1 - ease(hit)) ** 2  # falls from 2.4x down onto the page
    if p > 1:  # small bounce after the thud
        sc *= 1 + .06 * np.sin((p - 1) * 2.2) * np.exp(-(p - 1) * 1.6)
    al = min(1, hit * 1.6)
    w = size * sc
    ax = fig.add_axes([x - w / 2, y - w * W / H / 2, w, w * W / H], zorder=8)
    ax.set_xlim(0, 1); ax.set_ylim(0, 1); ax.axis("off")
    tr = matplotlib.transforms.Affine2D().rotate_deg_around(.5, .5, rot) + ax.transData
    ax.add_patch(Circle((.5, .5), .48, color=col, alpha=.22 * al, lw=0, transform=tr))
    ax.add_patch(Circle((.5, .5), .47, fill=False, ec=col, lw=9 * w / .3, alpha=al, transform=tr))
    ax.add_patch(Circle((.5, .5), .40, fill=False, ec=col, lw=3.5 * w / .3, alpha=al, transform=tr))
    fx = .5 + .14 * np.sin(np.radians(rot))
    ax.text(fx, .5 - .22 * np.cos(np.radians(rot)), word, ha="center", va="center", color=col, fontsize=44 * w / .3,
            fontweight="bold", rotation=rot, alpha=al, transform=ax.transData)
    icon(fig, x - .045 * w * np.sin(np.radians(rot)), y + .018 * w / .21, w * .36, rot, col=col, line=NAVY)
    if p > 1:  # ink ring and splats spreading from the impact
        q = min(1, (p - 1) / 2.2)
        if q < 1:
            ring = w * (1 + .7 * ease(q))
            rx = fig.add_axes([x - ring / 2, y - ring * W / H / 2, ring, ring * W / H], zorder=7)
            rx.set_xlim(0, 1); rx.set_ylim(0, 1); rx.axis("off")
            rx.add_patch(Circle((.5, .5), .48, fill=False, ec=col, lw=6 * (1 - q), alpha=.7 * (1 - q)))
        rng = np.random.default_rng(len(word))
        for k in range(7):
            ang = rng.uniform(0, 6.28)
            d = size * (.62 + .1 * ease(min(1, (p - 1) / .8)) + rng.uniform(0, .08))
            fig.text(x + d * np.cos(ang), y + d * np.sin(ang) * W / H, "●", ha="center", va="center",
                     color=col, fontsize=rng.uniform(7, 15), alpha=.8 * min(1, (p - 1) * 3), zorder=7)


class PresenterClip:
    """One of the AI presenter's clips (assets/presenter/<name>.mp4): its frames for drawing full screen, and its voice."""
    RATE = 25

    def __init__(self, name):
        path = presenter.video(name)
        raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", path, "-vf", f"fps={self.RATE},scale=720:1280", "-f", "rawvideo",
                              "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
        self.frames = np.frombuffer(raw, np.uint8).reshape(-1, 1280, 720, 3)
        self.voice = presenter.sound(path, SR)
        self.length = len(self.frames) / self.RATE

    def show(self, fig, t):
        ax = fig.add_axes([0, 0, 1, 1], zorder=1)
        ax.imshow(self.frames[min(max(int(t * self.RATE), 0), len(self.frames) - 1)], aspect="auto", interpolation="bilinear")
        ax.axis("off")
        fig.text(.5, .255, "AI-generated presenter and voice", ha="center", va="center", color="white", fontsize=22, zorder=6,
                 path_effects=[pe.withStroke(linewidth=3, foreground="#0a0a23")])


def add_voice(mix, lines):
    """Lay the presenter's lines [(start in seconds, mono floats at SR)] over a stereo mix, which dips while she speaks."""
    voice = np.zeros(len(mix))
    for start, v in lines:
        i = int(start * SR)
        v = v[:max(len(mix) - i, 0)]
        voice[i:i + len(v)] += v
    step = SR // 20
    talking = np.array([np.abs(voice[i:i + step]).max(initial=0) > .02 for i in range(0, len(voice), step)], float)
    talking = np.convolve(talking, np.ones(9), "same") > 0  # no pumping between words
    talking = np.convolve(np.pad(talking.astype(float), 2, "edge"), np.ones(5) / 5, "valid")
    dip = 1 - .8 * np.interp(np.arange(len(mix)), np.arange(len(talking)) * step, talking)
    return mix * dip[:, None] + voice[:, None]


def end_card(fig, a, date_txt, follow="Follow for more ride stories", te=None):
    """The closing card. te = seconds since it began (defaults from a); everything lands one after another:
    logo pops and comes alive, title rises, bullets slide in, the Like & follow button bounces and pulses."""
    te = a * 1.2 if te is None else te
    backdrop(fig)
    rise = ease((te - .3) / .9)
    hero = _img("hero-art.png")
    if hero is not None:
        hx = fig.add_axes([0, .02 - .08 * (1 - rise), 1, .19], zorder=1)
        hx.imshow(hero, alpha=.8 * rise)
        hx.axis("off")
    rng = np.random.default_rng(3)
    for i in range(26):  # twinkling sparkles in the brand pop colours
        sx, sy, ph = rng.uniform(.05, .95), rng.uniform(.25, .95), rng.uniform(0, 6.3)
        tw = max(0, np.sin(te * 3.2 + ph)) ** 3 * ease((te - .4) / .6)
        if tw > .05:
            fig.text(sx, sy, "✦", color=POP[i % len(POP)], fontsize=14 + 16 * tw, alpha=.85 * tw,
                     ha="center", va="center", zorder=1)
    animated_logo(fig, [.37, .68, .26, .146], te)
    tt = ease((te - .35) / .5)
    fig.text(.5, .635 - .03 * (1 - tt), CHANNEL, ha="center", va="center", color=INK, fontsize=62,
             fontweight="bold", alpha=tt)
    for i, (line, col) in enumerate([("Plan your visit", QUIET), ("Track ride performance", MODERATE),
                                     ("Forecast ride availability", BUSY), ("Maximise your day", VBUSY)]):
        b = ease((te - .6 - i * .14) / .4)
        dx = -.25 * (1 - b)
        fig.text(.2 + dx, .575 - i * .04, "●", ha="center", va="center", color=col, fontsize=30, alpha=b)
        fig.text(.24 + dx, .575 - i * .04, line, ha="left", va="center", color=INK, fontsize=34,
                 fontweight="bold", alpha=b)
    # Like and share stamped onto the card one after the other (kept inside x .19-.81, above y .24)
    _stamp(fig, .32, .365, .21, te, 1.25, "LIKE", _thumb_icon, POP[1], -12)
    _stamp(fig, .68, .365, .21, te, 1.6, "SHARE", _share_icon, POP[2], 9)
    fa = ease((te - 2.0) / .5)
    two = "\n" in follow
    fig.text(.5, .28 if two else .285, follow, ha="center", va="center", color=ACCENT, fontsize=27,
             fontweight="bold", alpha=fa, linespacing=1.25)
    fig.text(.5, .245 if two else .255, f"Data: {date_txt}", ha="center", va="center", color=MUTE, fontsize=21, alpha=fa)


class Globe:
    """Orthographic globe drawn from assets/globe.json (lon/lat country outlines), as on the site's home page."""

    def __init__(self):
        with open(os.path.join(ROOT, "assets", "globe.json")) as f:
            g = json.load(f)
        self.rings = [np.radians(np.array(ring, dtype=float)) for mp in g.values() for poly in mp
                      for ring in poly[:1] if len(ring) > 2]

    def draw(self, ax, lon0, lat0, cx, cy, r):
        lon0, lat0 = math.radians(lon0), math.radians(lat0)
        sl0, cl0 = math.sin(lat0), math.cos(lat0)
        ax.add_patch(Circle((cx, cy), r * 1.06, color=ACCENT, alpha=.12, lw=0))
        ax.add_patch(Circle((cx, cy), r * 1.02, color=ACCENT, alpha=.18, lw=0))
        ax.add_patch(Circle((cx, cy), r, color="#0a2547", lw=0))
        polys = []
        for ring in self.rings:
            lon, lat = ring[:, 0] - lon0, ring[:, 1]
            cosc = sl0 * np.sin(lat) + cl0 * np.cos(lat) * np.cos(lon)
            if (cosc <= 0).all():
                continue
            x = np.cos(lat) * np.sin(lon)
            y = cl0 * np.sin(lat) - sl0 * np.cos(lat) * np.cos(lon)
            hidden = cosc <= 0
            if hidden.any():  # push hidden points onto the horizon
                n = np.hypot(x[hidden], y[hidden])
                n[n == 0] = 1
                x[hidden] /= n
                y[hidden] /= n
            px, py = cx + r * x, cy + r * y
            if px.max() < -200 or px.min() > W + 200 or py.max() < -200 or py.min() > H + 200:
                continue
            polys.append(np.column_stack([px, py]))
        ax.add_collection(PolyCollection(polys, facecolor="#1c4c7c", edgecolor="#5eead4", linewidths=1.0, alpha=.95))


def park_location(slug, cfg, latlon):
    if latlon:
        return [float(v) for v in latlon.split(",")]
    p = cfg.get(slug, {})
    for key in ("entrance", "latlon", "location"):
        if p.get(key):
            return p[key][:2]
    try:  # the collector's resolved park list (Queue-Times / ThemeParks.wiki coordinates)
        with open(os.path.join(ROOT, "data", "cache", "parks_resolved.json"), encoding="utf-8") as fh:
            q = next((x for x in json.load(fh).get("parks", []) if x.get("slug") == slug), None)
        if q and q.get("lat") is not None and q.get("lon") is not None:
            return [float(q["lat"]), float(q["lon"])]
    except (OSError, ValueError):
        pass
    f = os.path.join(ROOT, "docs", "rides", f"{slug}.json")
    if os.path.exists(f):  # centre of the park's rides
        try:
            pts = []

            def walk(o):
                if isinstance(o, dict):
                    if isinstance(o.get("lat"), (int, float)) and isinstance(o.get("lon"), (int, float)):
                        pts.append((o["lat"], o["lon"]))
                    for v in o.values():
                        walk(v)
                elif isinstance(o, list):
                    for v in o:
                        walk(v)
            walk(json.load(open(f)))
            if pts:
                return [sum(a for a, _ in pts) / len(pts), sum(b for _, b in pts) / len(pts)]
        except Exception:
            pass
    return None


def ride_video(args):
    db = args.db or os.environ.get("PARKS_DB") or os.path.join(ROOT, "data", "parks.db")
    day, rows = ride_day(db, args.park, args.ride, args.day)
    cfg = load_config()
    park = cfg.get(args.park, {}).get("label", args.park)
    loc = park_location(args.park, cfg, args.latlon)
    waits = [w if o else 0 for _, o, w in rows]
    worst = max(waits)
    peak_i = waits.index(worst)
    peak_t = rows[peak_i][0]
    # Best time to ride: daytime only (default 10:00-18:00), never in the last hour of the ride's day
    last_open = max(i for i, (_, o, _) in enumerate(rows) if o)
    last_min = int(rows[last_open][0][:2]) * 60 + int(rows[last_open][0][3:5]) - 60
    lo, hi = best_window(db, args.park, day, args.daytime)

    def daytime(tm):
        m = int(tm[:2]) * 60 + int(tm[3:5])
        return lo <= m <= hi and m <= last_min
    open_w = [(w, i) for i, (tm, o, w) in enumerate(rows) if o and daytime(tm)] or \
        [(w, i) for i, (_, o, w) in enumerate(rows) if o]
    best, best_i = min(open_w)
    best_t = rows[best_i][0]
    n = len(rows)
    d = date.fromisoformat(day)
    date_txt = d.strftime("%A %-d %B %Y")
    ride_min = args.ride_minutes
    hook = args.hook or f"Would you wait {worst} minutes"
    sub = args.sub if args.sub is not None else (f"for a {ride_min:g}-minute ride?" if ride_min else "")
    plan = args.plan or f"Maybe I can help you plan your day\nso you only queue for {best} minutes."
    answer = args.answer or f"Those who were in the queue\nat {peak_t} did."
    ride_txt = "\n".join(textwrap.wrap(args.ride, 24))
    photo = load_photo(args.photo) if args.photo else None
    globe = Globe() if loc else None

    # Timeline (seconds): globe -> queue vs ride clocks -> the day's queue -> peak -> end card
    T_GLOBE = 6.0 if globe else 0
    T_CLOCK = 5.0 if ride_min else 0
    T_GROW, T_PEAK, T_BEST, T_END = 6.0, 3.0, 4.0, 4.5  # 28.5 s: Shorts are kept under 30 s
    s_clock = T_GLOBE
    s_grow = s_clock + T_CLOCK
    s_peak = s_grow + T_GROW
    s_best = s_peak + T_PEAK
    s_end = s_best + T_BEST
    total = s_end + T_END

    def title(fig, t, y0):
        fig.text(.5, y0, hook, ha="center", va="center", color=INK, fontweight="bold", zorder=6,
                 fontsize=56 if len(hook) <= 22 else 50, alpha=ease(t / .5),
                 path_effects=[pe.withStroke(linewidth=8, foreground=BG)])
        if sub:
            fig.text(.5, y0 - .045, sub, ha="center", va="center", color=WARM, fontsize=48, fontweight="bold",
                     alpha=ease((t - .6) / .5), zorder=6, path_effects=[pe.withStroke(linewidth=8, foreground=BG)])

    def scene_globe(fig, t):
        u = min(max((t - .4) / 3.1, 0), 1)
        u = u * u * (3 - 2 * u)  # spin the whole globe first, then glide in
        lat, lon = loc
        lon0 = -60 + (lon + 60) * u - 25 * (1 - u)
        lat0 = 15 + (lat - 15) * u
        r = 430 * (1 + 7 * u ** 2.5)
        cx, cy = W / 2, H * .45
        ax = fig.add_axes([0, 0, 1, 1], zorder=1)
        ax.set_xlim(0, W)
        ax.set_ylim(0, H)
        ax.axis("off")
        globe.draw(ax, lon0, lat0, cx, cy, r)
        pin_t = t - 3.5
        if pin_t > 0:
            drop = ease(pin_t / .35)
            py = cy + 40 + (1 - drop) * 300
            for k in range(2):  # pulse rings
                ph = ((pin_t + k * .45) % .9) / .9
                ax.add_patch(Circle((cx, cy), 20 + 90 * ph, fill=False, ec=WARM, lw=4, alpha=(1 - ph) * drop))
            ax.add_patch(Circle((cx, cy), 12, color=WARM, alpha=drop))
            ax.add_patch(Polygon([[cx - 26, py + 10], [cx + 26, py + 10], [cx, py - 40]], color=VBUSY, alpha=drop))
            ax.add_patch(Circle((cx, py + 22), 30, color=VBUSY, alpha=drop))
            ax.add_patch(Circle((cx, py + 22), 12, color="white", alpha=drop))
            stroke = [pe.withStroke(linewidth=10, foreground=BG)]
            fig.text(.5, .80, park, ha="center", va="center", color=INK, fontsize=58, fontweight="bold",
                     alpha=ease((pin_t - .3) / .4), zorder=6, path_effects=stroke)
            fig.text(.5, .75, date_txt, ha="center", va="center", color=INK, fontsize=36,
                     alpha=ease((pin_t - .7) / .4), zorder=6, path_effects=stroke)
            fig.text(.5, .31, ride_txt, ha="center", va="center", color=WARM, fontsize=56, fontweight="bold",
                     alpha=ease((pin_t - 1.1) / .4), zorder=6, path_effects=stroke, linespacing=1.1)
        header(fig)

    def ring(ax, cx, cy, r, frac, col, label, value):
        ax.add_patch(Circle((cx, cy), r, fill=False, ec=LINE, lw=26))
        if frac > 0:
            ax.add_patch(Arc((cx, cy), 2 * r, 2 * r, theta1=90 - 360 * min(frac, 1), theta2=90, ec=col, lw=26))
        ax.text(cx, cy + 15, value, ha="center", va="center", color=col, fontsize=64, fontweight="bold")
        ax.text(cx, cy - 55, "min", ha="center", va="center", color=MUTE, fontsize=26)
        ax.text(cx, cy - r - 70, label, ha="center", va="center", color=INK, fontsize=32, fontweight="bold")

    def scene_clock(fig, t):
        header(fig, date_txt)
        title(fig, t, .85)
        ax = fig.add_axes([0, 0, 1, 1], zorder=1)
        ax.set_xlim(0, W)
        ax.set_ylim(0, H)
        ax.axis("off")
        ax.patch.set_alpha(0)
        u = ease((t - .5) / 2.2)
        q = worst * u
        ring(ax, W * .27, H * .56, 175, q / worst, VBUSY, "QUEUING", f"{q:.0f}")
        rr = min(ride_min, ride_min * ease((t - 2.8) / .6)) if t > 2.8 else 0
        ring(ax, W * .73, H * .56, 175, rr / worst, QUIET, "RIDING", f"{rr:.0f}" if t > 2.8 else "0")
        if t > 3.3:
            x = worst / ride_min
            fig.text(.5, .335, f"{x:.0f}× longer in the queue\nthan on the ride", ha="center", va="center",
                     color=INK, fontsize=46, fontweight="bold", alpha=ease((t - 3.3) / .5), linespacing=1.2)

    def scene_chart(fig, t):
        header(fig, date_txt)
        in_best = t >= s_best
        if in_best:
            fig.text(.5, .845, plan, ha="center", va="center", color=INK, fontsize=40, fontweight="bold",
                     linespacing=1.2, alpha=ease((t - s_best) / .5))
        else:
            fig.text(.5, .845, answer, ha="center", va="center", color=INK, fontsize=46, fontweight="bold",
                     linespacing=1.2, alpha=ease((t - s_grow) / .5))
        fig.text(.5, .78, f"{args.ride}  ·  {park}", ha="center", va="center", color=MUTE, fontsize=26)
        g = (t - s_grow) / T_GROW
        shown = n * min(g, 1) if g > 0 else 0
        k = min(int(shown), n - 1) if shown > 0 else -1
        in_peak = t >= s_peak
        if k >= 0:
            i_show = best_i if in_best else peak_i if in_peak else k
            tm, op, w = rows[i_show]
            col = QUIET if in_best else band(w, worst) if op else OFF
            t_pop = s_best if in_best else s_peak
            pop = 1 + .12 * math.sin(min((t - t_pop) / .5, 1) * math.pi) if in_peak else 1
            fig.text(.5, .69, f"{w}" if op else "—", ha="center", va="center", color=col,
                     fontsize=170 * pop, fontweight="bold")
            fig.text(.5, .615, ("minute queue at " if op else "temporary delay at ") + tm, ha="center",
                     va="center", color=MUTE, fontsize=34)
        ax = fig.add_axes([.09, .3, .82, .27], zorder=2)
        ax.patch.set_alpha(0)
        top = max(worst * 1.2, 10)
        ax.set_xlim(-.7, n - .3)
        ax.set_ylim(0, top)
        for sp in ax.spines.values():
            sp.set_visible(False)
        ax.tick_params(colors=MUTE, labelsize=20, length=0)
        ax.yaxis.grid(True, color=LINE, lw=1.5)
        ax.set_axisbelow(True)
        step = 30 if top > 90 else 15 if top > 40 else 5
        ax.set_yticks(range(0, int(top) + 1, step))
        ticks, hrs = [], set()
        for i, r in enumerate(rows):
            hr = int(r[0][:2])
            if hr % 2 == 0 and hr not in hrs:
                hrs.add(hr)
                ticks.append(i)
        ax.set_xticks(ticks)
        ax.set_xticklabels([f"{rows[i][0][:2]}:00" for i in ticks])
        for i in range(k + 1):
            _, op, w = rows[i]
            frac = min(max(shown - i, 0), 1) if not in_peak else 1
            if op:
                hi = best_i if in_best else peak_i
                c = "#2f5480" if in_peak and i != hi else QUIET if in_best else band(w, worst)
                ax.bar(i, w * ease(frac), width=.8, color=c)
            else:
                ax.bar(i, top * .04, width=.8, color=OFF)
        if in_best:
            p = ease((t - s_best) / .5)
            ax.annotate(f"Only {best} min at {best_t}\n{worst - best} min less than the peak", xy=(best_i, best), xytext=(best_i, best + top * .45),
                        ha="right" if best_i > n * .6 else "left" if best_i < n * .4 else "center",
                        va="bottom", color=QUIET, fontsize=32, fontweight="bold", alpha=p, zorder=5,
                        path_effects=[pe.withStroke(linewidth=8, foreground=BG)],
                        arrowprops=dict(arrowstyle="-", color=QUIET, lw=2, alpha=p))
        elif in_peak:
            p = ease((t - s_peak) / .5)
            ax.annotate(f"Peak {worst} min at {peak_t}", xy=(peak_i, worst), xytext=(peak_i, worst + top * .03),
                        ha="center", va="bottom", color=INK, fontsize=30, fontweight="bold", alpha=p)
        fig.text(.5, .255, "Posted wait, every 15 minutes through the day", ha="center", va="center",
                 color=MUTE, fontsize=22)

    def draw(fig, t):
        if t >= s_end:
            end_card(fig, min((t - s_end) / 1.2, 1), date_txt, te=t - s_end)
            return
        backdrop(fig)
        if photo is not None:
            bg = fig.add_axes([0, 0, 1, 1], zorder=-1)
            bg.imshow(photo, aspect="auto", interpolation="bilinear")
            bg.axis("off")
            fig.patches.append(Rectangle((0, 0), 1, 1, transform=fig.transFigure, color=BG,
                                         alpha=.55 if t < s_grow else .85, zorder=.5))
        if t < s_clock:
            scene_globe(fig, t)
        elif t < s_grow:
            scene_clock(fig, t - s_clock)
        else:
            scene_chart(fig, t)

    if args.stills:  # quick look: a few PNG frames instead of the video
        fig = plt.figure(figsize=(W / 100, H / 100), dpi=100, facecolor=BG)
        for ts in args.stills.split(","):
            fig.clf()
            fig.patch.set_facecolor(BG)
            draw(fig, float(ts))
            fig.savefig(os.path.splitext(args.out)[0] + f"-{ts}s.png", dpi=50, facecolor=BG)
        print(f"Total {total:.1f}s")
        return

    style = music_style(args.park, args.music)
    silent = args.out if args.no_music else os.path.splitext(args.out)[0] + ".silent.mp4"
    v = Video(silent)
    for f in range(int(total * FPS)):
        v.frame(draw, f / FPS)
    v.close()
    if not args.no_music:
        hits = [h for h in (3.5 if globe else None, s_clock + 2.8 if ride_min else None, s_grow, s_peak,
                            s_best) if h is not None]
        with tempfile.TemporaryDirectory() as tmp:
            wav = os.path.join(tmp, "score.wav")
            maker = score_magical if style == "magical" else score
            write_wav(wav, maker(total, hits, s_clock, s_clock + T_CLOCK, s_clock, s_best,
                                     not args.no_drums))
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", silent, "-i", wav, "-c:v", "copy",
                            "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", args.out],
                           check=True)
        os.remove(silent)

    tags = args.tags or "#ThemePark #QueueTimes #Shorts"
    with open(os.path.splitext(args.out)[0] + ".txt", "w") as f:
        f.write(f"TITLE\n{hook} {sub}".strip() + f" | {args.ride}\n\n"
                f"CAPTION\n{args.ride} at {park} hit a {worst}-minute posted wait at {peak_t} on {date_txt}. "
                f"Would you wait that long?\n"
                + (f"Plan your visit, track ride performance and forecast ride availability: {SITE}\n" if SITE else "")
                + f"👍 {CTA}!\n\n"
                f"{DISCLAIMER}\n{CREDITS}\n\n"
                f"HASHTAGS\n{tags}\n")
    print(f"Wrote {args.out} ({total:.0f}s, {'silent' if args.no_music else style + ' music'}, peak {worst} min at {peak_t}, {n} readings)")


# Approximate park locations for the map pin, where config.json has no entrance point
PARK_LATLON = {
    "alton-towers": (52.9874, -1.8865), "chessington": (51.3477, -0.3189), "legoland-windsor": (51.4632, -0.6497),
    "paultons-park": (50.9486, -1.5525), "flamingo-land": (54.2094, -0.8086), "thorpe-park": (51.4045, -0.5135),
    "drayton-manor": (52.6136, -1.7128), "blackpool-pleasure-beach": (53.7915, -3.0555),
    "europa-park": (48.2660, 7.7220), "efteling": (51.6496, 5.0437), "phantasialand": (50.7990, 6.8790),
    "parc-asterix": (49.1340, 2.5710), "gardaland": (45.4550, 10.7140), "liseberg": (57.6950, 11.9920),
    "toverland": (51.3970, 5.9840), "plopsaland-belgium": (51.0800, 2.5980), "legoland-billund": (55.7360, 9.1260),
    "legoland-deutschland": (48.4240, 10.2990), "portaventura-park": (41.0870, 1.1570),
}

COUNTRY_VIEW = {  # globe centre (lat, lon) and zoom radius in pixels for the countdown map
    "United Kingdom": (53.6, -2.6, 5600), "Germany": (51.0, 10.0, 4200), "France": (46.6, 2.4, 3600),
    "Netherlands": (52.2, 5.4, 9000), "Belgium": (50.7, 4.5, 10000), "Spain": (40.2, -3.6, 3800),
    "Italy": (42.5, 12.5, 3400), "United States": (38.5, -96.0, 1900),
}


def running_rides(slug):
    """Rides expected to run: those that actually ran on at least one of the park's last two recorded days
    (docs/rides/<slug>.json). Rides on a planned closure, such as winter closures, are left out (Daz, 22 Dec: only
    show rides that are planned to be open). None if there's no ride data, so callers can tell 'unknown' apart."""
    f = os.path.join(ROOT, "docs", "rides", f"{slug}.json")
    if not os.path.exists(f):
        return None
    out = set()
    for name, r in json.load(open(f, encoding="utf-8")).get("rides", {}).items():
        days = r.get("days") or {}
        recent = [days[d] for d in sorted(days)[-2:]]
        if any(len(x) > 5 and x[5] == "ran" for x in recent):
            out.add(name)
    return out


def _ride_match(a, b):
    a, b = a.lower(), b.lower()
    return a == b or (min(len(a), len(b)) >= 5 and (a in b or b in a))


def popular_rides(slug, k=3):
    """A park's k most popular rides (the site's popularity rank) with their average posted queue over the
    days recorded, from the ride drill-down data in docs/rides/<slug>.json."""
    f = os.path.join(ROOT, "docs", "rides", f"{slug}.json")
    if not os.path.exists(f):
        return []
    rides = json.load(open(f, encoding="utf-8")).get("rides", {})
    running = running_rides(slug) or set()
    out = []
    for name, r in sorted(((n, r) for n, r in rides.items() if r.get("pop")), key=lambda x: x[1]["pop"][1]):
        avgs = [d[0] for d in r.get("days", {}).values() if d and d[0] and len(d) > 5 and d[5] == "ran"]
        if name in running and avgs and not re.search(r"meet|greet|character", name, re.I):
            out.append((name, round(sum(avgs) / len(avgs))))
        if len(out) == k:
            break
    return out


def frozen_parks(slugs, cfg):
    """Parks whose live feed has stopped: advertised open yesterday, or open for an hour already today, but with no
    readings that day in the database. They're left out of the countdown (their numbers would be stale)."""
    path = os.environ.get("PARKS_DB", os.path.join(ROOT, "data", "parks.db"))
    if not os.path.exists(path):
        return set()
    out = set()
    with sqlite3.connect(path) as c:
        for sl in slugs:
            now = datetime.now(ZoneInfo(cfg.get(sl, {}).get("tz") or "Europe/London"))
            for d in (now.date() - timedelta(days=1), now.date()):
                row = c.execute("SELECT open FROM hours WHERE park = ? AND date = ?", (sl, d.isoformat())).fetchone()
                if not row or not row[0]:
                    continue
                if d == now.date() and now < datetime.fromisoformat(row[0]) + timedelta(hours=1):
                    continue
                if not c.execute("SELECT 1 FROM samples WHERE park = ? AND day = ? LIMIT 1", (sl, d.isoformat())).fetchone():
                    out.add(sl)
    return out


def tomorrow_ranking(country, n=5, day=None):
    """The site's 'Best attractions to visit ...' list for one country and day, read from the built home page
    (docs/index.html), so the video always matches the site. Before the parks open the site lists today,
    afterwards tomorrow, so the list is only used when it is for `day` (default: tomorrow, park-local)."""
    cfg = load_config()
    in_country = {sl for sl, p in cfg.items() if (p.get("country") or "United Kingdom") == country}
    tz = ZoneInfo(next((cfg[sl].get("tz") for sl in sorted(in_country) if cfg[sl].get("tz")), "Europe/London"))
    local_today = datetime.now(tz).date()
    day = day or local_today + timedelta(days=1)
    want = {0: "today", 1: "tomorrow"}.get((day - local_today).days)
    if not want:
        sys.exit(f"The site only ranks today and tomorrow; {day} is neither in {country}")
    page = open(os.path.join(ROOT, "docs", "index.html"), encoding="utf-8").read()
    for blk in re.findall(rf"Best attractions to visit {want}</h4><ul class=\"poplist\">(.*?)</ul>", page, re.S):
        items = []
        for li in re.findall(r"<li>(.*?)</li>", blk, re.S):
            slug = re.search(r'href="parks/([^".]+)\.html"', li).group(1)
            sub = html.unescape(re.sub("<.*?>", "", re.search(r"class=sub>(.*?)</div>", li, re.S).group(1)))
            wait = re.search(r'chip[^>]*>(\d+) min', li)
            hours = re.search(r"open (\d\d:\d\d–\d\d:\d\d)", sub)
            rating = re.search(r"rating (\w)", sub)
            items.append({"slug": slug, "label": cfg.get(slug, {}).get("label", slug),
                          "wait": int(wait.group(1)) if wait else None,
                          "hours": hours.group(1) if hours else "Hours to be confirmed",
                          "rating": rating.group(1) if rating else "", "holiday": "School holidays" in sub})
        if items and all(i["slug"] in in_country for i in items):
            frozen = frozen_parks([i["slug"] for i in items], cfg)
            if len(frozen) * 2 > len(items):
                sys.exit("Most parks have no recent readings: the collector may have stalled, so no video was made")
            thin = {i["slug"] for i in items if i["slug"] not in frozen and len(running_rides(i["slug"]) or ()) < 3}
            if thin:  # e.g. a park closed for winter whose feed still lists one attraction
                print("Leaving out (fewer than 3 rides running recently): " + ", ".join(sorted(thin)))
                items = [i for i in items if i["slug"] not in thin]
            shut = {i["slug"] for i in items if park_closed_on(i["slug"], day)}
            if shut:  # Daz, 22 Dec: no closed parks, and no video at all when every park is closed
                print(f"Leaving out (closed on {day}): " + ", ".join(sorted(shut)))
                items = [i for i in items if i["slug"] not in shut]
                if not items:
                    sys.exit(f"Every {country} park in the ranking is closed on {day}, so no video was made")
            if frozen:
                print("Leaving out (live data has stopped): " + ", ".join(sorted(frozen)))
                items = [i for i in items if i["slug"] not in frozen]
            for it in items[:n]:
                it["top_rides"] = popular_rides(it["slug"])
            return items[:n]
    other = "today" if want == "tomorrow" else "tomorrow"
    sys.exit(f"docs/index.html has no '{want}' ranking for {country} yet (it may still show '{other}': the site "
             f"switches to tomorrow once the parks open; rebuild the site or try after opening time)")


def countdown_video(args):
    """Top-N countdown of the best attractions to visit tomorrow in one country, hopping a pin around the map."""
    cfg = load_config()
    items = tomorrow_ranking(args.country, args.top, date.fromisoformat(args.day) if args.day else None)
    n = len(items)
    tz = ZoneInfo(cfg[items[0]["slug"]].get("tz", "Europe/London"))
    day = date.fromisoformat(args.day) if args.day else (datetime.now(tz) + timedelta(days=1)).date()
    date_txt = day.strftime("%A %-d %B %Y")
    when = f"on {day.strftime('%A %-d %B')}" if args.say_date else "tomorrow"
    hook = args.hook or f"Looking for something to do\nwith your family {when}?"
    country_short = {"United Kingdom": "UK", "United States": "USA"}.get(args.country, args.country)
    nxt = next_forecast_day(args.country, day, cfg)  # next video covers this day, posted the day before
    check_back = f"Check back {(nxt - timedelta(days=1)).strftime('%A %-d %b')}\nfor {nxt.strftime('%A %-d %b')}'s top {n}"
    title = f"Top {n} {country_short} theme parks\nto visit on {day.strftime('%a %-d %B')}"
    for it in items:
        it["loc"] = PARK_LATLON.get(it["slug"]) or park_location(it["slug"], cfg, None)
        it["photos"] = [] if args.no_photos else park_photos(it["slug"], [r for r, _ in it.get("top_rides") or []])
        it["credit"] = "; ".join(sorted({c[7:] for _, c in it["photos"]})) or None
        print(f"{it['label']}: {len(it['photos'])} photo(s)")
    montage = [it["photos"][0][0] for it in reversed(items) if it["photos"]]
    missing = [it["label"] for it in items if not it["loc"]]
    if missing:
        sys.exit("No map position for " + ", ".join(missing) + " (pull the database first, or add 'latlon' in config)")
    lat_c, lon_c, r_map = COUNTRY_VIEW.get(args.country) or (items[0]["loc"][0], items[0]["loc"][1], 4000)
    globe = Globe()
    cx, cy = W / 2, H * .5
    R_PARK = 16000  # zoom on each park (about 150 km across the screen)

    T_INTRO, T_EACH, T_RECAP, T_END = (4.0, 4.0, 4.2, 4.5) if n <= 4 else (3.3, 4.0, 3.7, 2.9)  # always under 30 s
    opening = ending = None
    if args.presenter:
        gone = presenter.missing(day.strftime("%a").lower(), [it["slug"] for it in items])
        if gone:  # e.g. a new park: the reel goes out without her rather than not at all
            print("::warning::Made without the presenter, these clips are missing: " + ", ".join(gone))
            args.presenter = False
    if args.presenter:  # she opens and closes the reel, and talks over the rest
        opening, ending = PresenterClip("open-" + day.strftime("%a").lower()), PresenterClip("end-1")
        T_INTRO, T_END = opening.length, ending.length
        T_EACH, T_RECAP = (4.0, 4.0) if n <= 4 else (3.55, 3.3)  # 5 parks: 29.9 s
    s_count = T_INTRO
    s_recap = s_count + n * T_EACH  # the full table, before the end card (Daz, 22 Dec)
    s_end = s_recap + T_RECAP
    total = s_end + T_END  # 28.7 s with 4 parks, 29.9 s with 5

    def project(lat, lon, lat0, lon0, r):
        la, lo, la0, lo0 = map(math.radians, (lat, lon, lat0, lon0))
        x = math.cos(la) * math.sin(lo - lo0)
        y = math.cos(la0) * math.sin(la) - math.sin(la0) * math.cos(la) * math.cos(lo - lo0)
        return cx + r * x, cy + r * y

    def map_axes(fig):
        ax = fig.add_axes([0, 0, 1, 1], zorder=1)
        ax.set_xlim(0, W)
        ax.set_ylim(0, H)
        ax.axis("off")
        ax.patch.set_alpha(0)
        return ax

    def pin(ax, x, y, a, big=False, label=None):
        s = 1.4 if big else 1.0
        ax.add_patch(Circle((x, y), 11 * s, color=ACCENT, alpha=a, zorder=4))
        ax.add_patch(Polygon([[x - 24 * s, y + 38 * s], [x + 24 * s, y + 38 * s], [x, y - 2]], color=VBUSY,
                             alpha=a, zorder=5))
        ax.add_patch(Circle((x, y + 52 * s), 28 * s, color=VBUSY, alpha=a, zorder=5))
        if label:
            ax.text(x, y + 52 * s, label, ha="center", va="center", color="white", fontsize=26 * s,
                    fontweight="bold", alpha=a, zorder=6)

    def stroke(w=8):
        return [pe.withStroke(linewidth=w, foreground=NAVY)]

    def say(fig, x, y, txt, size, fg=INK, bg=None, a=1.0, z=8, **kw):
        """Bold text, either with a dark outline or on a bright rounded label."""
        box = dict(boxstyle="round,pad=0.32,rounding_size=0.5", fc=bg, ec="none", alpha=a) if bg else None
        fig.text(x, y, txt, ha="center", va="center", color=fg, fontsize=size, fontweight="bold", alpha=a,
                 zorder=z, bbox=box, linespacing=1.15,
                 path_effects=None if bg else [pe.withStroke(linewidth=size / 5, foreground="#0a0a23")], **kw)

    def vivid(fig):
        ax = fig.add_axes([0, 0, 1, 1], zorder=-5)
        ax.imshow(_vgrad(POP_BG), aspect="auto", interpolation="bilinear")
        ax.axis("off")

    def recap(fig, tt):
        """The whole ranking in one table: rank, attraction, opening hours and forecast average queue."""
        vivid(fig)
        header(fig)
        a = ease(tt / .35)
        say(fig, .5, .78, "The full rundown", 56, fg="#0a0a23", bg=POP[2], a=a)
        say(fig, .5, .725, date_txt, 34, fg=INK, a=a)
        top, rh = .675, .075  # inside the area YouTube leaves clear (Daz, 22 Dec)
        fig.patches.append(FancyBboxPatch((.17, top - rh * n - .07), .66, rh * n + .1,
                                          boxstyle="round,pad=0,rounding_size=.03", transform=fig.transFigure,
                                          color="white", alpha=.95 * a, zorder=3))
        for x, txt, ha in ((.27, "ATTRACTION", "left"), (.6, "OPEN", "center"), (.815, "FORECASTED\nAVERAGE QUEUE*", "right")):
            fig.text(x, top - .005, txt, ha=ha, va="center", color="#5b6475", fontsize=15, fontweight="bold", linespacing=1.1,
                     alpha=a, zorder=4)
        for r in range(n):
            it = items[r]
            b = ease((tt - .25 - r * .12) / .3)
            if b <= 0:
                continue
            y = top - .05 - r * rh
            dx = .3 * (1 - b)
            col = POP[r % len(POP)]
            fig.patches.append(Ellipse((.22 + dx, y), .065, .065 * W / H, transform=fig.transFigure, color=col,
                                       alpha=b, zorder=4))
            fig.text(.22 + dx, y, f"#{r + 1}", ha="center", va="center", color="#0a0a23", fontsize=22,
                     fontweight="bold", alpha=b, zorder=5)
            name = it["label"].replace(" World of Adventures", "")
            fig.text(.27 + dx, y, name if len(name) <= 14 else name[:13].rstrip() + "…", ha="left", va="center",
                     color=NAVY, fontsize=21, fontweight="bold", alpha=b, zorder=5)
            hrs = it["hours"] if not it["hours"].startswith("Hours") else "TBC"
            fig.text(.615 + dx, y, hrs.replace("–", "-"), ha="center", va="center", color=NAVY, fontsize=17,
                     alpha=b, zorder=5)
            if it.get("wait") is not None:
                fig.patches.append(FancyBboxPatch((.755 - .05 + dx, y - .014), .10, .028,
                                                  boxstyle="round,pad=0,rounding_size=.016", transform=fig.transFigure,
                                                  color=col, alpha=b, zorder=4))
                fig.text(.755 + dx, y, f"{it['wait']} min", ha="center", va="center", color="#0a0a23",
                         fontsize=19, fontweight="bold", alpha=b, zorder=5)
        fig.text(.5, top - rh * n - .045, "*across all of the attraction's rides", ha="center",
                 va="center", color="#5b6475", fontsize=19, alpha=a, zorder=5)

    def draw(fig, t):
        if t >= s_end and ending:
            te = t - s_end
            ending.show(fig, te)
            say(fig, .5, .40, "Don't forget to\nlike & share", 46, fg="#0a0a23", bg=POP[2], a=ease(te / .3))
            say(fig, .5, .315, check_back, 32, fg="#0a0a23", bg=POP[1], a=ease((te - .5) / .3))
            return
        if t >= s_end:
            end_card(fig, min((t - s_end) / 1.2, 1), date_txt, follow=check_back, te=t - s_end)
            return
        if t >= s_recap:
            recap(fig, t - s_recap)
            return
        if t < s_count and opening:
            opening.show(fig, t)
            for i, ln in enumerate(title.split("\n")):
                say(fig, .5, .405 - i * .067, ln, 46 if i == 0 else 40, fg="#0a0a23", bg=POP[2 - i], a=ease((t - .5 - i * .15) / .3))
            return
        if t < s_count:  # fast colourful photo montage with the hook (the first seconds decide if people stay)
            if montage:
                k = int(t / .5) % len(montage)
                show_photo(fig, montage[k], (t % .5) / .5)
                shade(fig)
            else:
                vivid(fig)
                ax = map_axes(fig)
                u = ease((t - .3) / 3.0)
                globe.draw(ax, -70 + (lon_c + 70) * u, 20 + (lat_c - 20) * u, cx, cy, 420 + (r_map - 420) * u ** 2.6)
            header(fig)
            pop = 1 + .08 * math.sin(min(t / .35, 1) * math.pi)
            lines = hook.split("\n")
            for i, ln in enumerate(lines):
                say(fig, .5, .77 - i * .062, ln, 44 * pop, fg="#0a0a23", bg=POP[i % 2], a=ease((t - i * .15) / .3))
            b = ease((t - 1.5) / .35)
            if b:
                for i, ln in enumerate(title.split("\n")):
                    say(fig, .5, .58 - i * .062, ln, 52 if i == 0 else 46, fg=INK if i else "#0a0a23",
                        bg=None if i else POP[2], a=b)
            return
        k = min(int((t - s_count) / T_EACH), n - 1)  # 0 shows #n, the last shows #1
        tt = t - s_count - k * T_EACH
        rank = n - k
        it = items[rank - 1]
        col = POP[(rank - 1) % len(POP)]
        photos = it["photos"]
        t_ph = 1.05 if photos else 99  # the map shows while the pin drops (Daz: half a second longer), then photos
        if tt < t_ph + .3:
            vivid(fig)
            ax = map_axes(fig)
            la0, lo0, r0 = (lat_c, lon_c, r_map) if k == 0 else (*items[rank]["loc"], R_PARK)
            la1, lo1 = it["loc"]
            u = ease(tt / .7)
            cam_lat, cam_lon = la0 + (la1 - la0) * u, lo0 + (lo1 - lo0) * u
            cam_r = (r0 + (R_PARK - r0) * u) * (1 - .4 * math.sin(math.pi * u) * (k > 0))
            globe.draw(ax, cam_lon, cam_lat, cx, cy, cam_r)
            x, y = project(*it["loc"], cam_lat, cam_lon, cam_r)
            drop = ease((tt - .55) / .3)
            pin(ax, x, y + (1 - drop) * 260, drop, big=rank == 1, label=str(rank))
        if photos and tt >= t_ph:
            seg = (T_EACH - t_ph) / len(photos)
            q = min(int((tt - t_ph) / seg), len(photos) - 1)
            show_photo(fig, photos[q][0], (tt - t_ph - q * seg) / seg, alpha=ease((tt - t_ph) / .3) if q == 0 else 1)
            if q > 0 and tt - t_ph - q * seg < .25:  # quick crossfade from the previous photo
                show_photo(fig, photos[q - 1][0], 1, alpha=1 - (tt - t_ph - q * seg) / .25, z=1.5)
            shade(fig)
            fig.text(.5, .555, photos[q][1], ha="center", va="center", color="white", fontsize=15, alpha=.9, zorder=6,
                     path_effects=[pe.withStroke(linewidth=3, foreground="black")])
        header(fig, date_txt)
        # rank badge and park name
        a = ease(tt / .3)
        big = 1 + .22 * math.sin(min(tt / .45, 1) * math.pi)
        dw, dh = .19 * big, .19 * big * W / H  # a true circle in figure coordinates
        fig.patches.append(Ellipse((.5, .755), dw, dh, transform=fig.transFigure, color=col, alpha=a, zorder=7))
        fig.patches.append(Ellipse((.5, .755), dw, dh, transform=fig.transFigure, fill=False, ec="white", lw=6,
                                   alpha=a, zorder=7))
        fig.text(.5, .755, f"#{rank}", ha="center", va="center", color="#0a0a23", fontsize=92 * big,
                 fontweight="bold", alpha=a, zorder=8, transform=fig.transFigure)
        name = "\n".join(textwrap.wrap(it["label"], 20))
        say(fig, .5, .645 if "\n" not in name else .63, name, 58 if "\n" not in name else 50, a=ease((tt - .2) / .3))
        # card: the most popular rides and their average queues, plus opening hours
        b = ease((tt - .7) / .35)
        top = it.get("top_rides") or []
        h_card = .095 + .05 * max(len(top), 1)
        y0 = .29  # clear of YouTube's channel name/caption (bottom) and buttons (right), Daz 22 Dec
        fig.patches.append(FancyBboxPatch((.17, y0), .66, h_card, boxstyle="round,pad=0,rounding_size=.03",
                                          transform=fig.transFigure, color="white", alpha=.96 * b, zorder=7))
        fig.patches.append(FancyBboxPatch((.17, y0 + h_card - .06), .66, .06, boxstyle="round,pad=0,rounding_size=.02",
                                          transform=fig.transFigure, color=col, alpha=b, zorder=7))
        ytop = y0 + h_card - .03
        fig.text(.2, ytop, "MOST POPULAR\nRIDES", ha="left", va="center", color="#0a0a23", fontsize=16,
                 fontweight="bold", alpha=b, zorder=8, linespacing=1.1)
        # Daz, 26 Dec: the queues must be labelled as forecasted average queues
        fig.text(.80, ytop, "FORECASTED\nAVERAGE QUEUE", ha="right", va="center", color="#0a0a23", fontsize=16,
                 fontweight="bold", alpha=b, zorder=8, linespacing=1.1, multialignment="right")
        for i, (ride, avg) in enumerate(top):
            yy = ytop - .05 * (i + 1) - .012
            a2 = ease((tt - .9 - i * .18) / .3)
            nm = ride if len(ride) <= 19 else ride[:18].rstrip() + "…"  # leaves room for "NN min avg"
            fig.text(.2, yy, nm, ha="left", va="center", color="#0a0a23", fontsize=23, fontweight="bold",
                     alpha=a2, zorder=8)
            fig.text(.80, yy, f"{avg} min avg", ha="right", va="center", color="white", fontsize=23,
                     fontweight="bold", alpha=a2, zorder=9,
                     bbox=dict(boxstyle="round,pad=0.3,rounding_size=0.6", fc=band(avg, 60), ec="none", alpha=a2))
        if not top:
            fig.text(.5, ytop - .05, "Not enough ride data yet", ha="center", va="center", color="#555",
                     fontsize=28, alpha=b, zorder=8)
        hours = it["hours"]
        say(fig, .5, y0 - .035, f"Open {hours}" if not hours.startswith("Hours") else "Opening hours not yet published",
            30, fg="#0a0a23", bg=col, a=b)
        if rank == 1 and tt > .9:  # confetti for number one
            for q in range(26):
                ang = q / 26 * 2 * math.pi + q
                d = (.05 + .38 * ease((tt - .9) / 1.1)) * (0.6 + .4 * ((q * 7) % 5) / 4)
                fig.patches.append(Ellipse((.5 + d * math.cos(ang) * .9, .755 + d * math.sin(ang) * .5), .024,
                                           .024 * W / H, transform=fig.transFigure, color=POP[q % len(POP)],
                                          alpha=max(0, 1 - (tt - .9) / 2.2), zorder=9))

    def voice_over():
        """What the presenter says and when: her two clips, and a line over each park and over the full rundown."""
        out = [(0, opening.voice), (s_end, ending.voice), (s_recap + .1, presenter.sound(presenter.voice_file("recap"), SR))]
        for k in range(n):
            it = items[n - 1 - k]
            v = presenter.park_line(n - k, it["slug"], it.get("wait"), SR, T_EACH - .15)
            out.append((s_count + k * T_EACH + .1, v))
        return out

    if args.stills:
        fig = plt.figure(figsize=(W / 100, H / 100), dpi=100, facecolor=BG)
        for ts in args.stills.split(","):
            fig.clf()
            draw(fig, float(ts))
            fig.savefig(os.path.splitext(args.out)[0] + f"-{ts}s.png", dpi=50, facecolor=BG)
        print(f"Total {total:.1f}s")
        return

    silent = args.out if args.no_music else os.path.splitext(args.out)[0] + ".silent.mp4"
    v = Video(silent)
    for f in range(int(total * FPS)):
        v.frame(draw, f / FPS)
    v.close()
    if not args.no_music:
        reveals = [s_count + i * T_EACH for i in range(n)]
        hits = [1.6] + reveals + [s_end]
        with tempfile.TemporaryDirectory() as tmp:
            wav = os.path.join(tmp, "score.wav")
            # hits[-2] is #1's reveal: the riser, drum fill and key change all land there
            music = score(total, hits, 0, 0, s_count - 1.2, reveals[-1], not args.no_drums).astype(float) / 32767
            passes = [s_count - .1] + reveals[1:]
            top = items[0]
            fx = park_sfx_stereo(total, .3, passes[0], passes[1:],
                                 ride_roar(top["slug"], [r for r, _ in top.get("top_rides") or []]))[:len(music)]
            fx = fx / (np.abs(fx).max() + 1e-9)
            duck = 1 - .55 * np.maximum(sfx_moments(total, passes), sfx_moments(total, [passes[-1] - 1.2], 3.0))[:len(music)]  # the music dips as each train rushes past
            mix = np.tanh((music[:, None] * (.8 * duck)[:, None] + fx * .75) * 1.1)
            mix *= np.minimum(1, (total - np.arange(len(mix)) / SR) / 1.8)[:, None]
            if args.presenter:
                mix = add_voice(mix / (np.abs(mix).max() + 1e-9) * .6, voice_over())
            write_wav(wav, (mix / (np.abs(mix).max() + 1e-9) * .89 * 32767).astype(np.int16))
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", silent, "-i", wav, "-c:v", "copy",
                            "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", args.out],
                           check=True)
        os.remove(silent)

    lines = "\n".join(
        f"#{n - i} {it['label']} ("
        + ("hours to be confirmed" if it["hours"].startswith("Hours") else f"open {it['hours']}") + ")"
        + ("" if not it.get("top_rides") else " – average queues: "
           + ", ".join(f"{r} {a} min" for r, a in it["top_rides"]))
        for i, it in ((i, items[n - 1 - i]) for i in range(n)))
    park_tags = sorted(re.sub(r"[^A-Za-z0-9]", "", it["label"].replace("World of Adventures", "")
                              .replace("LEGOLAND", "Legoland").title()) for it in items[:4])  # A to Z: not the ranking
    yt_title = f"Top {n} {country_short} theme parks to visit on {day.strftime('%A %-d %B %Y')}"  # always with the year (Daz, 22 Dec)
    hashtags = f"{args.tags or f'#ThemePark #{country_short}ThemeParks #FamilyDayOut'} #Shorts"
    description = describe(
        f"Planning a day out at a {country_short} theme park on {date_txt}?",
        "forecast which parks are the best to visit that day.",
        [it.get("credit") for it in items], hashtags, sounds=not args.no_music)
    base = os.path.splitext(args.out)[0]
    with open(base + ".txt", "w") as f:
        f.write(f"TITLE\n{yt_title}\n\nDESCRIPTION\n{description}\n\n"
                f"(For your notes, not the description) The countdown with average queues on each park's most "
                f"popular rides:\n{lines}\n")
    # for the YouTube upload job: title <= 100 chars, description <= 5000 bytes, no angle brackets
    clean = lambda x: x.replace("<", "").replace(">", "")
    with open(base + ".json", "w") as f:
        json.dump({"title": clean(yt_title)[:100], "description": description,
                   "tags": [h.lstrip("#") for h in hashtags.split() if h.startswith("#")] + park_tags,
                   "date": day.isoformat(), "country": args.country,
                   "ai": args.presenter,  # she looks real, so YouTube must be told (youtube_upload.py)
                   "parks": [it["label"] for it in items]}, f, ensure_ascii=False, indent=1)
    print(f"Wrote {args.out} ({total:.1f}s): " + ", ".join(f"#{i + 1} {it['label']}" for i, it in enumerate(items)))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="kind", required=True)
    r = sub.add_parser("ride", help="one ride's queue through a day, building to its peak")
    r.add_argument("--park", required=True, help="park slug from config.json")
    r.add_argument("--ride", required=True, help="ride name as in the database")
    r.add_argument("--day", help="park's local date (default: latest day with readings)")
    r.add_argument("--hook", help="big opening line (default: 'This queue hit N minutes.')")
    r.add_argument("--answer", help="line over the day's chart (default: 'Those who were in the queue at HH:MM did.')")
    r.add_argument("--daytime", default="auto",
                   help="HH:MM-HH:MM window for the 'plan your day' shortest queue (default: from the park's hours)")
    r.add_argument("--plan", help="line over the shortest queue (default: 'Maybe I can help you plan your day...')")
    r.add_argument("--sub", help="second line under the hook")
    r.add_argument("--tags", help="hashtags for the caption file")
    r.add_argument("--ride-minutes", type=float, help="how long the ride lasts; adds a queue-vs-ride clock scene")
    r.add_argument("--latlon", help="park location 'lat,lon' for the opening globe (default: config entrance)")
    r.add_argument("--photo", help="your own photo of the ride (JPG/PNG), shown full screen behind the video")
    r.add_argument("--music", default="auto", choices=["auto", "magical", "dramatic"],
                   help="score style (auto: magical for fairy-tale parks such as Disney and Efteling, else dramatic)")
    r.add_argument("--no-drums", action="store_true", help="music without the drum beat")
    r.add_argument("--no-music", action="store_true", help="leave the video silent (default: add an original score)")
    r.add_argument("--stills", help="comma-separated times in seconds: save PNG frames instead of a video")
    r.add_argument("--db", help="path to parks.db")
    r.add_argument("--out", required=True, help="output .mp4 path")
    c = sub.add_parser("countdown", help="top 5 attractions to visit tomorrow in one country, from the site's ranking")
    c.add_argument("--country", default="United Kingdom")
    c.add_argument("--top", type=int, default=5)
    c.add_argument("--day", help="date shown (default: tomorrow in the parks' time zone)")
    c.add_argument("--no-photos", action="store_true", help="leave out the park photos")
    c.add_argument("--say-date", action="store_true", help="hook says 'on Monday 21 December' instead of 'tomorrow'")
    c.add_argument("--hook", help="opening line (default: 'Looking for something to do with your family tomorrow?')")
    c.add_argument("--tags", help="hashtags for the caption file")
    c.add_argument("--no-drums", action="store_true")
    c.add_argument("--no-music", action="store_true")
    c.add_argument("--presenter", action="store_true", help="the AI presenter opens and closes the reel and talks over it (presenter.py)")
    c.add_argument("--stills", help="comma-separated times in seconds: save PNG frames instead of a video")
    c.add_argument("--out", required=True)
    args = ap.parse_args()
    countdown_video(args) if args.kind == "countdown" else ride_video(args)


if __name__ == "__main__":
    main()
