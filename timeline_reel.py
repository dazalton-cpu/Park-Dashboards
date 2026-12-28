#!/usr/bin/env python3
"""Daily "timeline" reel for one park (Daz, 22 Dec): for each of the 5 most popular rides, its photo and its own heat map
scrolling through the day (forecast queue and chance of running) until its best time lights up, starting with the ride to
go to first. A roller coaster train follows the day along the bottom, and a day plan closes it.

  python timeline_reel.py --park chessington --day 2026-12-23 --out reels/uk-timeline-chessington-2026-12-23.mp4

Everything comes from the built site, so the video always agrees with it: queues from docs/day/<slug>.json, best times
from the site's own route (assets/dayplan.js, run with node) and chance of running from docs/rides/<slug>.json.
The pages must have been built for that day (reels.build_pages_for). The track's height is the average forecast queue
and the sky follows the real sunrise and sunset. Music, sounds and the end card come from shorts.py.
Writes .mp4, .txt and .json (the handover file youtube.yml reads). Needs pillow, numpy, matplotlib, node and ffmpeg.
"""
import argparse
import json
import math
import multiprocessing
import os
import random
import subprocess
import sys
import tempfile
from datetime import date, datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

import numpy as np
from matplotlib import font_manager
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

import presenter
import shorts

ROOT = os.path.dirname(os.path.abspath(__file__))
W, H, FPS = 1080, 1920, 30
INK, WHITE, GOLD, HOT = "#160a3a", "#ffffff", "#FFD23F", "#FF2E63"
STOP_COLS = ["#FFD23F", "#14E0C6", "#FF8C42", "#5CC8FF", "#FF7AB6"]
X0, X1 = 80, 1000  # the whole day runs along the track between these
TRACK_LOW, TRACK_HIGH = 1650, 1465
T_HOOK, T_FIRST, T_STOP, T_LIST, T_END = 2.5, 4.6, 4.05, 7.0, 3.5  # 33.8 s with 5 rides (Daz: more time to read the summary)
# YouTube covers part of a Short while it plays (measured on Daz's iPhone, 22 Dec): icons above y=250, the channel name
# and title below y=1500, the like and share buttons right of x=900 from y=1010 down, and about 40 px cropped off each side.
# All text stays clear of those; only scenery goes under them.
MID, MID_W = W // 2, 730  # centre and width of anything below y=1010: in the middle (Daz) and still clear of the buttons
T_HIT = 1.3  # how long a ride's best time stays lit before the next ride


# ---------------------------------------------------------------- data

PLAN_JS = """
const fs=require('fs'),P=require(process.argv[1]),D=JSON.parse(fs.readFileSync(0,'utf8'));
console.log(JSON.stringify(P.route(D,{},'day').all.map(x=>({n:x.r.n,at:x.at,wait:x.wait,walk:x.walk}))));"""


def r5(x):
    return int(math.floor(x / 5 + .5 + 1e-7) * 5)  # the site's rounding: queues show in 5-minute steps


def hm(t):
    return f"{int(t) // 60 % 24:02d}:{int(t) % 60:02d}"


def load(slug, day):
    """The park's plan for the day, or None when there's nothing worth a video."""
    def read(kind):
        with open(os.path.join(ROOT, "docs", kind, slug + ".json"), encoding="utf-8") as f:
            return json.load(f)
    D, R = read("day").get("dp") or {}, read("rides").get("rides", {})
    if D.get("msg") or D.get("day") != day.isoformat():
        print(f"No plan for {slug} on {day}: {D.get('msg') or 'the pages show ' + str(D.get('day'))}")
        return None
    r = subprocess.run(["node", "-e", PLAN_JS, os.path.join(ROOT, "assets", "dayplan.js")], input=json.dumps(D),
                       capture_output=True, text=True, check=True)
    # The site's one route gives every ride its own time. Take the 5 most popular that are open at the moment (Daz: only
    # open rides, so a ride shut for the last two days is passed over); their times are still exactly the site's.
    slots, running = {p["n"]: p for p in json.loads(r.stdout)}, shorts.running_rides(slug)
    names = [x["n"] for x in D["rides"] if x["n"] in slots and not x.get("u") and (running is None or x["n"] in running)][:5]
    print("Rides:", ", ".join(names), "| passed over:", ", ".join(
        x["n"] for x in D["rides"][:5] if x["n"] not in names) or "none")
    plan = sorted((slots[n] for n in names), key=lambda p: p["at"])
    if len(plan) < 3:
        print(f"No video for {slug} on {day}: only {len(plan)} popular ride(s) fit the day")
        return None
    top = {x["n"]: x for x in D["rides"]}
    tomorrow = (datetime.now(ZoneInfo(D["tz"])).date() + timedelta(days=1)).isoformat()
    for p in plan:
        x, ride = top[p["n"]], R.get(p["n"], {})
        shut = set(x.get("x") or [])
        p["h"] = {int(h): v for h, v in x["h"].items()}
        p["shut"] = {int(h) for h in shut}  # more likely shut than running
        p["ra"] = x.get("ra") or 0
        if day.isoformat() == tomorrow:  # the ride data's availability forecast is for tomorrow
            p["avs"] = {h: ride["afh"][f"{h % 24:02d}"] for h in range(D["o"] // 60, (D["c"] - 1) // 60 + 1)
                        if f"{h % 24:02d}" in (ride.get("afh") or {})}
        else:
            p["avs"] = {}
        p["avh"] = p["avs"].get(p["at"] // 60)
        ph = ride.get("photo")
        f = ph and os.path.join(ROOT, "docs", "photos", ph["f"])
        p["photo"] = (f, f"{ph['by']}, {ph['lic']}") if f and os.path.exists(f) and ph.get("lic") else None
    return {"slug": slug, "D": D, "o": D["o"], "c": D["c"], "plan": plan}


def sun_times(lat, lon, day, tz):
    """Sunrise and sunset in local minutes from midnight (good to a few minutes)."""
    n = day.timetuple().tm_yday
    dec = math.radians(-23.44) * math.cos(2 * math.pi * (n + 10) / 365)
    b = 2 * math.pi * (n - 81) / 364
    eot = 9.87 * math.sin(2 * b) - 7.53 * math.cos(b) - 1.5 * math.sin(b)
    x = -math.tan(math.radians(lat)) * math.tan(dec)
    half = math.degrees(math.acos(min(max(x, -1), 1))) * 4
    off = datetime(day.year, day.month, day.day, 12, tzinfo=ZoneInfo(tz)).utcoffset().total_seconds() / 60
    noon = 720 - 4 * lon - eot + off
    return noon - half, noon + half


# ---------------------------------------------------------------- drawing helpers

@lru_cache(None)
def font(size, weight=900):
    path = font_manager.findfont(font_manager.FontProperties(family=["Inter", "DejaVu Sans"], weight=weight))
    return ImageFont.truetype(path, size)


@lru_cache(None)
def text(txt, size, fill=WHITE, stroke=0, weight=900, max_w=0, edge=INK):
    """A line (or lines) of text as a sprite, shrunk to fit max_w."""
    while True:
        f = font(size, weight)
        box = ImageDraw.Draw(Image.new("L", (1, 1))).multiline_textbbox((0, 0), txt, font=f, stroke_width=stroke,
                                                                         spacing=size * .12, align="center")
        if not max_w or box[2] - box[0] <= max_w or size <= 18:
            break
        size -= 2
    im = Image.new("RGBA", (int(box[2] - box[0]) + 4, int(box[3] - box[1]) + 4), (edge if stroke else fill)[:7] + "00")
    ImageDraw.Draw(im).multiline_text((2 - box[0], 2 - box[1]), txt, font=f, fill=fill, stroke_width=stroke,
                                      stroke_fill=edge, spacing=size * .12, align="center")
    return im


@lru_cache(None)
def rrect(w, h, r, fill, border=0, edge=WHITE, shadow=True):
    """Rounded box with a soft shadow. The sprite is 24 px bigger on every side."""
    s, m = 2, 24
    im = Image.new("RGBA", ((w + 2 * m) * s, (h + 2 * m) * s), INK + "00")
    d = ImageDraw.Draw(im)
    if shadow:
        d.rounded_rectangle([m * s, (m + 8) * s, (m + w) * s, (m + h + 8) * s], r * s, fill=INK + "70")
        im = im.filter(ImageFilter.GaussianBlur(7 * s))
        d = ImageDraw.Draw(im)
    d.rounded_rectangle([m * s, m * s, (m + w) * s, (m + h) * s], r * s, fill=edge if border else fill)
    if border:
        d.rounded_rectangle([(m + border) * s, (m + border) * s, (m + w - border) * s, (m + h - border) * s],
                            max(0, r - border) * s, fill=fill)
    return im.resize((w + 2 * m, h + 2 * m), Image.LANCZOS)


@lru_cache(None)
def pill(txt, size, fg=INK, bg=GOLD, pad=26, max_w=0, border=0):
    t = text(txt, size, fg, max_w=max_w)
    w, h = t.width + 2 * pad, int(size * 1.62)
    im = rrect(w, h, h // 2, bg, border).copy()
    im.alpha_composite(t, ((im.width - t.width) // 2, (im.height - t.height) // 2))
    return im


def put(fr, sp, x, y, a=1.0, scale=1.0, anchor="c"):
    """Paste a sprite centred on (x, y), or with its left or right edge there."""
    if a <= .01 or scale <= .02:
        return
    if abs(scale - 1) > .004:
        sp = sp.resize((max(1, round(sp.width * scale)), max(1, round(sp.height * scale))), Image.BILINEAR)
    mask = sp.getchannel("A")
    if a < .99:
        mask = mask.point(lambda v: int(v * a))
    px = x - sp.width / 2 if anchor == "c" else x if anchor == "l" else x - sp.width
    fr.paste(sp, (round(px), round(y - sp.height / 2)), mask)


def avail_colour(v):
    """The site's availability colours (hc() in build.py)."""
    return shorts.QUIET if v >= 97 else shorts.MODERATE if v >= 92 else shorts.BUSY if v >= 85 else shorts.VBUSY


def ease(t):
    return shorts.ease(t)


def pop(t, dur=.35):
    """0 to 1 with a little overshoot."""
    t = min(max(t / dur, 0), 1)
    return 1 + 2.7 * (t - 1) ** 3 + 1.7 * (t - 1) ** 2


def rgb(c):
    return np.array([int(c[i:i + 2], 16) for i in (1, 3, 5)], float)


# ---------------------------------------------------------------- the world: sky, park and track

SKY = {"night": ("#1a0a5e", "#5a22c8", "#e04bc0"), "glow": ("#4a35d6", "#ff5fa2", "#ffc861"),
       "day": ("#0a6cff", "#2fb4ff", "#a6f3ff")}


class World:
    def __init__(self, P, sunrise, sunset):
        self.P, self.o, self.c, self.sr, self.ss = P, P["o"], P["c"], sunrise, sunset
        ts = np.arange(self.o, self.c + 1, 5)
        rides = [(np.array(sorted(p["h"])) * 60 + 30, [p["h"][h] for h in sorted(p["h"])]) for p in P["plan"]]
        q = np.mean([np.interp(ts, a, b, left=0) for a, b in rides], axis=0)
        q = np.convolve(np.pad(q, 6, mode="edge"), np.hanning(15)[1:-1] / np.hanning(15).sum(), "valid")
        self.ts, self.q = ts, (q - q.min()) / (np.ptp(q) + 1e-9)
        self.day_g, self.night_g = self.ground(False), self.ground(True)
        self.wheel = self.make_wheel()
        rnd = random.Random(4)
        self.stars = Image.new("RGBA", (W, 1300), "#ffffff00")
        d = ImageDraw.Draw(self.stars)
        for _ in range(150):
            x, y, r = rnd.randrange(W), rnd.randrange(1300), rnd.choice([1, 1, 2, 3])
            d.ellipse([x - r, y - r, x + r, y + r], fill="#ffffff" + rnd.choice(["88", "cc", "ff"]))
        self.clouds = []
        for i in range(5):
            c = Image.new("RGBA", (420, 190), "#ffffff00")
            d = ImageDraw.Draw(c)
            for _ in range(8):
                x, r = rnd.randrange(90, 330), rnd.randrange(35, 70)
                d.ellipse([x - r, 125 - r * 1.3, x + r, 125 + r * .55], fill="#ffffffd8")
            self.clouds.append((c.filter(ImageFilter.GaussianBlur(5)), rnd.randrange(1500), 150 + i * 250, 14 + 7 * i))
        glow = Image.new("RGBA", (420, 420), "#fff3b000")
        d = ImageDraw.Draw(glow)
        d.ellipse([90, 90, 330, 330], fill="#fff3b090")
        glow = glow.filter(ImageFilter.GaussianBlur(36))
        ImageDraw.Draw(glow).ellipse([135, 135, 285, 285], fill="#ffe14d")
        self.sun = glow
        self.cars = [self.make_car(c, i == 0) for i, c in enumerate((HOT, "#FFB400", "#00B3A4"))]
        self._g = {}

    def x(self, t):
        return X0 + (t - self.o) / (self.c - self.o) * (X1 - X0)

    def track_y(self, x):
        t = self.o + (np.asarray(x, float) - X0) / (X1 - X0) * (self.c - self.o)
        return TRACK_LOW - (TRACK_LOW - TRACK_HIGH) * np.interp(t, self.ts, self.q)

    def ground(self, night):
        """Skyline, grass, supports and rails. Drawn once at twice the size."""
        s, y0 = 2, 1300
        im = Image.new("RGBA", (W * s, (H - y0) * s), "#00000000")
        d = ImageDraw.Draw(im)
        P = lambda *xy: [(x * s, (y - y0) * s) for x, y in xy]
        far, near = ("#3a1590", "#2a0d73") if night else ("#7f8cff", "#5a63e8")
        lit = "#ffe27a"
        for x, h, w in ((40, 170, 90), (150, 110, 120), (640, 150, 80), (735, 230, 60), (820, 140, 110), (990, 190, 90)):
            top = 1680 - h  # towers with pointed roofs
            d.polygon(P((x - w / 2, 1720), (x - w / 2, top), (x + w / 2, top), (x + w / 2, 1720)), fill=far)
            d.polygon(P((x - w / 2 - 10, top), (x, top - 70), (x + w / 2 + 10, top)), fill=HOT if h > 180 else near)
            for wy in range(int(top) + 22, 1660, 46):
                d.rectangle(P((x - 9, wy), (x + 9, wy + 20)), fill=lit if night else "#dfe6ff")
        for x in (250, 520):  # striped tents
            for k in range(6):
                a, b = x - 78 + k * 26, x - 52 + k * 26
                d.polygon(P((a, 1700), (b, 1700), (x, 1585)), fill=(HOT, WHITE)[k % 2])
        gx = np.arange(0, W + 9, 8)
        gy = 1690 + 12 * np.sin(gx / 130)
        d.polygon(P((0, H), *zip(gx, gy), (W, H)), fill="#1c7a4f" if night else "#35cf63")
        d.polygon(P((0, H), *zip(gx, 1772 + 14 * np.sin(gx / 170 + 2)), (W, H)), fill="#14603f" if night else "#22b455")
        xs = np.arange(-20, W + 21, 4)
        ys = self.track_y(np.clip(xs, X0, X1))
        for x in range(8, W, 44):  # supports
            y = float(self.track_y(min(max(x, X0), X1)))
            d.line(P((x, y + 10), (x, 1712)), fill="#cfd6ff" if night else WHITE, width=7 * s)
            if x + 44 < W:
                y2 = float(self.track_y(min(max(x + 44, X0), X1)))
                d.line(P((x, 1712), (x + 44, y2 + 12)), fill="#cfd6ffb0" if night else "#ffffffc0", width=3 * s)
        d.line(P(*zip(xs, ys + 14)), fill="#5b2bd9", width=8 * s, joint="curve")
        for x in range(0, W, 16):
            y = float(self.track_y(min(max(x, X0), X1)))
            d.line(P((x, y), (x, y + 14)), fill="#5b2bd9", width=4 * s)
        d.line(P(*zip(xs, ys)), fill=GOLD, width=10 * s, joint="curve")
        if night:  # a light on every sleeper
            for x in range(8, W, 32):
                y = float(self.track_y(min(max(x, X0), X1)))
                d.ellipse(P((x - 5, y - 5), (x + 5, y + 5)), fill="#fffbe0")
        return im.resize((W, H - y0), Image.LANCZOS)

    def make_wheel(self):
        s, R = 2, 150
        im = Image.new("RGBA", (400 * s, 400 * s), "#ffffff00")
        d = ImageDraw.Draw(im)
        c = 200 * s
        for i in range(12):
            a = i * math.pi / 6
            d.line([c, c, c + R * s * math.cos(a), c + R * s * math.sin(a)], fill="#ffffffe0", width=4 * s)
        for r, w in ((R, 9), (R - 26, 4)):
            d.ellipse([c - r * s, c - r * s, c + r * s, c + r * s], outline=WHITE, width=w * s)
        for i in range(12):
            a = i * math.pi / 6
            x, y = c + R * s * math.cos(a), c + R * s * math.sin(a)
            d.ellipse([x - 19 * s, y - 19 * s, x + 19 * s, y + 19 * s], fill=STOP_COLS[i % 5], outline=WHITE, width=3 * s)
        d.ellipse([c - 20 * s, c - 20 * s, c + 20 * s, c + 20 * s], fill=HOT)
        return im.resize((400, 400), Image.LANCZOS)

    def make_car(self, col, front):
        s = 3
        im = Image.new("RGBA", (90 * s, 90 * s), col + "00")
        d = ImageDraw.Draw(im)
        for hx, skin in ((32, "#ffd9b8"), (55, "#b87848")):  # riders with their arms up
            d.line([(hx - 7) * s, 28 * s, (hx - 11) * s, 5 * s], fill=skin, width=5 * s)
            d.line([(hx + 7) * s, 28 * s, (hx + 11) * s, 5 * s], fill=skin, width=5 * s)
            d.ellipse([(hx - 9) * s, 14 * s, (hx + 9) * s, 32 * s], fill=skin)
        d.rounded_rectangle([12 * s, 30 * s, 76 * s, 58 * s], 10 * s, fill=col, outline=WHITE, width=3 * s)
        if front:
            d.pieslice([54 * s, 30 * s, 88 * s, 58 * s], -90, 90, fill=GOLD)
        for wx in (26, 62):
            d.ellipse([(wx - 7) * s, 52 * s, (wx + 7) * s, 66 * s], fill=INK, outline=WHITE, width=2 * s)
        return im.resize((90, 90), Image.LANCZOS)

    def light(self, t):
        """(day, glow, night) shares of the sky at minute t."""
        up = min(max((t - self.sr + 35) / 70, 0), 1) * min(max((self.ss + 35 - t) / 70, 0), 1)
        glow = max(0, 1 - abs(t - self.sr) / 55, 1 - abs(t - self.ss) / 55)
        glow = glow * glow * (3 - 2 * glow)
        return up * (1 - glow), glow, (1 - up) * (1 - glow)

    def frame(self, t, clock, train=True):
        """The background with the day at minute t; clock is the video time, for things that keep moving."""
        w = self.light(t)
        stops = [sum(k * rgb(SKY[n][i]) for k, n in zip(w, ("day", "glow", "night"))) for i in range(3)]
        y = np.linspace(0, 1, H)
        col = np.stack([np.interp(y, (0, .5, .92), [s[c] for s in stops]) for c in range(3)], 1)
        fr = Image.fromarray(np.repeat(col[:, None].astype(np.uint8), W, 1))
        if w[2] > .02:
            put(fr, self.stars, W / 2, 650, w[2] * (.85 + .15 * math.sin(clock * 5)))
        u = (t - self.sr) / (self.ss - self.sr)
        if -.1 < u < 1.1:
            put(fr, self.sun, 60 + 960 * u, 1450 - 1230 * math.sin(math.pi * min(max(u, 0), 1)))
        for c, x, yy, v in self.clouds:
            put(fr, c, (x + clock * v * 3) % 1500 - 210, yy, .9 * w[0] + .55 * w[1])
        put(fr, self.wheel.rotate(-clock * 22, Image.BILINEAR), 395, 1530)
        k = round(w[2] * 24 + w[1] * 8)
        if k not in self._g:
            self._g[k] = Image.blend(self.day_g, self.night_g, min(k / 24, 1))
        fr.paste(self._g[k], (0, 1300), self._g[k])
        if train:
            self.train(fr, t)
        return fr

    def train(self, fr, t):
        x = self.x(t)
        for i in (2, 1, 0):
            cx = x - i * 60
            a, b = (float(self.track_y(min(max(v, X0), X1))) for v in (cx - 14, cx + 14))
            ang = math.degrees(math.atan2(a - b, 28))
            up = 26
            put(fr, self.cars[i].rotate(ang, Image.BICUBIC), cx - up * math.sin(math.radians(ang)),
                (a + b) / 2 - up * math.cos(math.radians(ang)))


# ---------------------------------------------------------------- photos

class Card:
    """A ride's picture in a white frame with its credit. at(u) gives the frame for u from 0 to 1: a photo pans and zooms.
    Rides without a free photo get a sunburst with a turning big wheel and a coaster train."""

    def __init__(self, p, col, world):
        self.world = None if p["photo"] else world
        zoom = 1.22
        if p["photo"]:
            im = Image.open(p["photo"][0]).convert("RGB")
            asp = min(max(im.width / im.height, 1.1), 1.6)
            w, h = int(480 * asp), 480
            im = Image.fromarray(shorts._cover(im, (int(w * zoom), int(h * zoom))))
            im = ImageEnhance.Contrast(ImageEnhance.Color(im).enhance(1.25)).enhance(1.06)
        else:
            w, h = 800, 480
            im = Image.new("RGB", (int(w * zoom), int(h * zoom)), col)
            d = ImageDraw.Draw(im, "RGBA")
            cx, cy = im.width / 2, im.height / 2
            for i in range(0, 24, 2):
                d.polygon([(cx, cy)] + [(cx + 1100 * math.cos(v), cy + 1100 * math.sin(v))
                                        for v in (i * math.pi / 12, (i + 1) * math.pi / 12)], fill=(255, 255, 255, 90))
        self.im, self.w, self.h = im, w, h
        self.frame = rrect(w + 36, h + 36, 30, WHITE)
        m = Image.new("L", (w * 2, h * 2), 0)
        ImageDraw.Draw(m).rounded_rectangle([0, 0, w * 2, h * 2], 40, fill=255)
        self.mask = m.resize((w, h), Image.LANCZOS)
        self.credit = None
        if p["photo"]:
            t = text("Photo: " + p["photo"][1], 20, WHITE, weight=600, max_w=w - 40)
            self.credit = Image.new("RGBA", (t.width + 24, 34), (10, 5, 40, 170))
            self.credit.alpha_composite(t, (12, (34 - t.height) // 2))

    def at(self, u, flip=False):
        u = min(max(u, 0), 1)
        k = 1 - .13 * u  # the window shrinks as it pans, so the photo grows
        vw, vh = self.im.width * k, self.im.height * k
        x, y = (self.im.width - vw) * (1 - u if flip else u), (self.im.height - vh) * .4
        im = self.im.resize((self.w, self.h), Image.BILINEAR, box=(x, y, x + vw, y + vh))
        if self.world:
            self.art(im, u)
        if self.credit:
            im.paste(self.credit, (0, 0), self.credit)  # at the top, clear of the best-time sticker
        out = self.frame.copy()
        out.paste(im, (42, 42), self.mask)
        return out

    def art(self, im, u):
        """A drawn fairground: the wheel turns while a train runs over a hill in front of it."""
        put(im, self.world.wheel.rotate(-70 * u, Image.BILINEAR), 215, 215)
        hill = lambda x: 345 - 130 * math.exp(-((x - 560) / 170) ** 2)
        xs = range(-10, self.w + 20, 10)
        d = ImageDraw.Draw(im)
        for x in range(20, self.w, 48):
            d.line([x, hill(x), x, self.h], fill=WHITE, width=8)
        d.line([(x, hill(x) + 12) for x in xs], fill="#5b2bd9", width=12, joint="curve")
        d.line([(x, hill(x)) for x in xs], fill=WHITE, width=12, joint="curve")
        for i, car in enumerate(self.world.cars):
            x = 120 + 640 * u - i * 88
            ang = math.degrees(math.atan2(hill(x - 18) - hill(x + 18), 36))
            put(im, car.resize((135, 135), Image.LANCZOS).rotate(ang, Image.BICUBIC), x - 40 * math.sin(math.radians(ang)),
                hill(x) - 40 * math.cos(math.radians(ang)))


def wrap(s, n):
    import textwrap
    return textwrap.wrap(s, n) or [s]


# ---------------------------------------------------------------- the video

class Reel:
    def __init__(self, P, day, cfg, opening=None, closing=None):
        """opening, closing = the AI presenter's clips (shorts.PresenterClip), or None for the reel without her."""
        self.P, self.day, self.opening, self.closing = P, day, opening, closing
        t_hook, t_end = (opening.length, closing.length) if opening else (T_HOOK, T_END)
        self.label = cfg["label"]
        lat, lon = P["D"]["start"]
        self.w = World(P, *sun_times(lat, lon, day, P["D"]["tz"]))
        self.plan = P["plan"]
        self.cards = [Card(p, STOP_COLS[i % 5], self.w) for i, p in enumerate(self.plan)]
        n = len(self.plan)
        self.s_stops = [t_hook + (T_FIRST + (i - 1) * T_STOP if i else 0) for i in range(n)]
        self.s_list = self.s_stops[-1] + (T_STOP if n > 1 else T_FIRST)
        self.s_end = self.s_list + T_LIST
        self.total = self.s_end + t_end
        self.strips = [(self.strip(p), self.strip(p, True)) for p in self.plan]
        logo = Image.open(os.path.join(ROOT, "assets", "channel-logo-192.png")).convert("RGBA").resize((64, 64), Image.LANCZOS)
        self.head = pill("        " + shorts.CHANNEL, 32, WHITE, INK).copy()
        m = Image.new("L", (256, 256), 0)
        ImageDraw.Draw(m).rounded_rectangle([0, 0, 255, 255], 60, fill=255)
        self.head.paste(logo.resize((44, 44), Image.LANCZOS), (24 + 22, self.head.height // 2 - 22), m.resize((44, 44)))
        self.end = None

    def her(self, clip, t):
        """The presenter full screen, t seconds into her clip."""
        fr = Image.fromarray(clip.frames[min(max(int(t * clip.RATE), 0), len(clip.frames) - 1)]).resize((W, H), Image.BILINEAR)
        put(fr, text("AI-generated presenter and voice", 30, WHITE, 3, weight=600), MID, 1455)
        return fr

    def her_opening(self, t):
        fr = self.her(self.opening, t)
        for i, (txt, size, fg, bg) in enumerate(((self.label, 54, INK, GOLD), ("Which ride first?", 72, WHITE, HOT),
                                                 (f"Forecast for {self.day:%A %-d %B}", 44, INK, STOP_COLS[1]))):
            put(fr, pill(txt, size, fg, bg, max_w=MID_W - 80), MID, (1130, 1250, 1366)[i], scale=pop(t - .4 - i * .15) if t > .4 + i * .15 else 0)
        return fr

    def ending(self, te):
        """The presenter's goodbye, or the channel's animated end card (shorts.end_card), te seconds in."""
        if self.closing:
            fr = self.her(self.closing, te)
            put(fr, pill("Don't forget to like & share", 50, INK, GOLD, max_w=MID_W - 80), MID, 1170, scale=pop(te - .1) if te > .1 else 0)
            put(fr, pill("Follow for tomorrow's best ride times", 40, WHITE, HOT, max_w=MID_W - 60), MID, 1280, scale=pop(te - .5) if te > .5 else 0)
            return fr
        if self.end is None:  # one figure per worker, reused for every frame
            self.end = shorts.plt.figure(figsize=(W / 100, H / 100), dpi=100, facecolor=shorts.BG)
        fig, made = self.end, datetime.now(ZoneInfo(self.P["D"]["tz"]))
        fig.clf()
        shorts.end_card(fig, min(te / 1.2, 1), f"forecast made {made:%A %-d %B %Y}",
                        follow="Follow for tomorrow's best ride times", te=te)
        fig.canvas.draw()
        return Image.fromarray(np.asarray(fig.canvas.buffer_rgba())[..., :3].copy())

    # rides: photo, the ride's own heat map scrolling through the day, and its best time, all on one screen (Daz, 22 Dec)
    CW, LEFT, VIEW, HEAD_X = 174, 192, 696, 450  # width of an hour, left edge and width of the window, where "now" sits
    TOP, HQ, HA = 990, 156, 100  # top of the heat map card, heights of the queue and the availability cells

    def strip(self, p, lit=False):
        """The ride's whole day, drawn once: hours, forecast queue and chance of running, in the site's colours.
        lit = once the best time is showing: that hour's box then gives the queue at that time, like the ticket, not the hour's
        average (Daz, 27 Dec, asked why the two differed)."""
        o, c = self.P["o"], self.P["c"]
        yq, ya = 104, 104 + self.HQ + 54
        im = Image.new("RGBA", (math.ceil((c - o) / 60 * self.CW), ya + self.HA), "#ffffff00")
        for h in range(o // 60, (c - 1) // 60 + 1):
            a, b = max(o, h * 60), min(c, h * 60 + 60)
            x, w = round((a - o) / 60 * self.CW), round((b - a) / 60 * self.CW) - 8
            t = text(hm(a), 38, INK, max_w=w)
            im.alpha_composite(t, (x + 4, 22 - t.height // 2 + 6))
            v, av = p["h"].get(h), p["avs"].get(h)
            if v is None:
                self.cell(im, x, yq, w, self.HQ, "#dcd8ee", "not open", "", 36, "#6f6894")
                self.cell(im, x, ya, w, self.HA, "#dcd8ee", "–", "", 44, "#6f6894")
                continue
            q = p["wait"] if lit and h == p["at"] // 60 else r5(v)
            self.cell(im, x, yq, w, self.HQ, shorts.band(q, p["ra"] if p["ra"] >= 10 else 60), str(q), "min", 88)
            if av is None:
                self.cell(im, x, ya, w, self.HA, "#dcd8ee", "–", "", 44, "#6f6894")
            else:
                self.cell(im, x, ya, w, self.HA, avail_colour(av), f"{av}%", "", 58)
        return im

    @staticmethod
    def cell(im, x, y, w, h, bg, txt, unit, size, fg=WHITE):
        im.alpha_composite(rrect(w, h, 18, bg, shadow=False).crop((24, 24, 24 + w, 24 + h)), (x, y))
        edge = 4 if fg == WHITE else 0
        t = text(txt, size, fg, edge, max_w=w - 14, edge="#160a3a99")
        im.alpha_composite(t, (x + (w - t.width) // 2, y + h // 2 - t.height // 2 - (20 if unit else 0)))
        if unit:
            u = text(unit, 36, fg, 3, max_w=w - 14, edge="#160a3a99")
            im.alpha_composite(u, (x + (w - u.width) // 2, y + h - 30 - u.height // 2))

    @lru_cache(None)
    def ticket(self, i):
        """The big gold sticker: best time to join, with the queue and the chance of running then."""
        p = self.plan[i]
        im = rrect(500, 262, 40, GOLD, 10, INK).copy()
        lines = [("FORECAST BEST TIME", 38, 44), (hm(p["at"]), 138, 128),
                 ((f"{p['wait']} min forecast queue" if p["wait"] else "No queue expected"), 40, 216)]
        for txt, size, y in lines:
            t = text(txt, size, HOT if size == 38 else INK, max_w=450)
            im.alpha_composite(t, ((im.width - t.width) // 2, 24 + y - t.height // 2))
        return im.rotate(3, Image.BICUBIC, expand=True)

    @lru_cache(None)
    def ring(self, w, h):
        im = Image.new("RGBA", ((w + 24) * 2, (h + 24) * 2), GOLD + "00")
        d = ImageDraw.Draw(im)
        d.rounded_rectangle([2, 2, im.width - 3, im.height - 3], 50, outline=INK, width=28)
        d.rounded_rectangle([7, 7, im.width - 8, im.height - 8], 46, outline=GOLD, width=18)
        return im.resize((w + 24, h + 24), Image.LANCZOS)

    def draw_stop(self, i, t, clock):
        p, n, long = self.plan[i], len(self.plan), T_STOP if i else T_FIRST
        o, c = self.P["o"], self.P["c"]
        hit = long - T_HIT
        smooth = lambda u: (lambda v: v * v * (3 - 2 * v))(min(max(u, 0), 1))
        # "now" runs from opening to closing, then flies back to the ride's best time and lands on it
        run = min(max((t - .35) / (hit - .5 - .35), 0), 1)
        now = o + (c - o) * run
        now += (p["at"] - now) * smooth((t - hit + .45) / .45)
        prev = self.plan[i - 1]["at"] if i else o
        fr = self.w.frame(prev + (p["at"] - prev) * smooth(t / .8), clock, train=False)
        self.w.train(fr, now)
        put(fr, self.head, W / 2, 142)
        if i == 0:
            put(fr, pill("GO HERE FIRST", 68, WHITE, HOT, 42, border=7), W / 2, 292,
                scale=(.5 + .5 * pop(t + .1)) * (1 + .03 * math.sin(clock * 9)))
        else:
            put(fr, pill("THEN" if i < n - 1 else "FINISH WITH", 50, INK, STOP_COLS[i % 5], 40), W / 2, 292, scale=.5 + .5 * pop(t + .1))
        k = ease((t + .12) / .4)
        put(fr, text(p["n"], 72, WHITE, 10, max_w=940), W / 2 - (1 - k) * 1100, 398)
        card = self.cards[i].at(t / long, i % 2).rotate((-1.5, 1.5)[i % 2], Image.BICUBIC, expand=True)
        put(fr, card, W / 2 + (1 - k) * 1100, 702)
        # the heat map
        st, y0 = self.strips[i][t >= hit - .02], self.TOP
        px = (now - o) / 60 * self.CW
        off = round(min(max(px - (self.HEAD_X - self.LEFT), 0), max(0, st.width - self.VIEW)))
        slide = round((1 - k) * 1100)
        ph = st.height + 36
        put(fr, rrect(MID_W, ph, 34, WHITE), MID + slide, y0 + ph / 2)
        win = st.crop((off, 0, off + self.VIEW, st.height))
        fr.paste(win, (self.LEFT + slide, y0 + 14), win)
        put(fr, text("Forecast queue", 34, "#5a4f86", weight=800), self.LEFT + slide, y0 + 88, anchor="l")
        put(fr, text("Forecast chance it's running", 34, "#5a4f86", weight=800), self.LEFT + slide, y0 + 14 + 104 + self.HQ + 28, anchor="l")
        put(fr, text("green is best", 30, "#0b9d68", weight=800), self.LEFT + self.VIEW + slide, y0 + 88, anchor="r")
        x = self.LEFT + px - off
        if k >= 1:
            lit = t >= hit - .02
            h = p["at"] // 60
            a, b = max(o, h * 60), min(c, h * 60 + 60)
            cx, cw = self.LEFT + ((a + b) / 2 - o) / 60 * self.CW - off - 4, round((b - a) / 60 * self.CW) - 8
            if lit:
                s = 1 + .25 * max(0, 1 - (t - hit) / .25) + .02 * math.sin(clock * 11)
                for yy, hh in ((104, self.HQ), (104 + self.HQ + 54, self.HA)):
                    put(fr, self.ring(cw, hh), cx, y0 + 14 + yy + hh / 2, scale=s)
            else:
                d = ImageDraw.Draw(fr, "RGBA")
                d.line([x, y0 + 40, x, y0 + ph - 14], fill=INK, width=14)
                d.line([x, y0 + 40, x, y0 + ph - 16], fill=HOT, width=8)
            put(fr, pill(hm(p["at"] if lit else now // 5 * 5), 52, WHITE, HOT, border=5), min(max(x, MID - MID_W / 2 + 85), MID + MID_W / 2 - 85), y0 + 28)
            if lit:
                put(fr, self.ticket(i), 735, 852, scale=pop(t - hit + .06, .32))
                if i == 0:
                    confetti(fr, max(t - hit, 0))
        return fr

    # hook and list ----------------------------------------------
    def draw_hook(self, t, clock):
        o = self.P["o"]
        fr = self.w.frame(max(o, self.w.sr + 75), clock, train=False)
        x = -150 + 1350 * (t / T_HOOK)  # the train runs the whole track once
        self.w.train(fr, o + (x - X0) / (X1 - X0) * (self.P["c"] - o))
        put(fr, self.head, W / 2, 142)
        put(fr, pill(self.label, 46, INK, GOLD, max_w=900), W / 2, 292)
        beat = 1 + .025 * math.sin(clock * 10.5)
        put(fr, text("WHICH RIDE", 142, WHITE, 14, max_w=940), W / 2, 418)
        put(fr, text("SHOULD YOU DO", 112, WHITE, 13, max_w=940), W / 2, 546)
        put(fr, text("FIRST?", 220, GOLD, 18), W / 2, 704, scale=beat)
        shots = [i for i, p in enumerate(self.plan) if p["photo"]] or [0]
        spots = [(290, 985, -6), (780, 995, 5), (290, 1262, 4), (780, 1268, -4)]
        for j, i in enumerate(shots[:4] if len(shots) > 1 else shots):
            sx, sy, ang = spots[j] if len(shots) > 1 else (MID, 1108, -3)
            put(fr, self.small(i, ang, len(shots) == 1), sx, sy, scale=1 + .05 * math.sin(clock * 5 + j * 1.6))
        put(fr, pill(f"Forecast for {self.day:%A %-d %B}", 46, WHITE, HOT, border=5, max_w=MID_W - 80), MID, 1440)
        return fr

    @lru_cache(None)
    def small(self, i, ang, big):
        c = self.cards[i].at(.3)
        k = (780 if big else 485) / c.width
        return c.resize((int(c.width * k), int(c.height * k)), Image.LANCZOS).rotate(ang, Image.BICUBIC, expand=True)

    def draw_list(self, t, clock):
        fr = self.w.frame(self.plan[-1]["at"], clock)
        put(fr, self.head, W / 2, 142)
        put(fr, text("FORECAST DAY PLAN", 104, GOLD, 12, max_w=940), W / 2, 296)
        put(fr, text(self.label, 50, WHITE, 7, max_w=940), W / 2, 378)
        n = len(self.plan)
        for i, p in enumerate(self.plan):
            y = 472 + i * 124
            k = ease((t + .1 - i * .08) / .3)
            put(fr, self.list_row(i), W / 2 + (1 - k) * 1100, y)
        tot = sum(p["wait"] for p in self.plan)
        y = 472 + n * 124 + 26
        said = f"Forecast: about {tot} min queuing in total" if tot else "Forecast: barely any queuing all day"
        put(fr, pill(said, 44, WHITE, HOT, border=5, max_w=MID_W - 80), MID, y, scale=pop(t - .6) if t > .6 else 0)
        put(fr, text("Forecasts can change. Check ride status on the day.", 30, WHITE, 5, max_w=MID_W), MID, y + 82)
        return fr

    @lru_cache(None)
    def list_row(self, i):
        p = self.plan[i]
        im = rrect(960, 114, 30, WHITE).copy()
        b = rrect(214, 86, 22, STOP_COLS[i % 5], shadow=False)
        im.alpha_composite(b, (24 + 14 - 24, 24 + 14 - 24))
        a = text(hm(p["at"]), 66, INK)
        im.alpha_composite(a, (24 + 14 + (214 - a.width) // 2, 24 + (114 - a.height) // 2))
        a = text(p["n"], 42, INK, max_w=680)
        im.alpha_composite(a, (24 + 254, 24 + 38 - a.height // 2))
        sub = (f"Forecast: {p['wait']} min queue" if p["wait"] else "Forecast: no queue") + (
            f"  ·  {p['avh']}% likely running" if p["avh"] is not None else "")
        a = text(sub, 32, "#5a4f86", weight=700, max_w=680)
        im.alpha_composite(a, (24 + 254, 24 + 83 - a.height // 2))
        return im

    # -------------------------------------------------------------
    def draw(self, t):
        if t < self.s_stops[0]:
            return self.her_opening(t) if self.opening else self.draw_hook(t, t)
        if t < self.s_list:
            i = max(k for k, s in enumerate(self.s_stops) if t >= s)
            return self.draw_stop(i, t - self.s_stops[i], t)
        if t < self.s_end:
            return self.draw_list(t - self.s_list, t)
        u = (t - self.s_end) / .3
        end = self.ending(t - self.s_end)
        return end if u >= 1 else Image.blend(self.draw_list(T_LIST, t), end, max(0, u))

    def sound(self):
        """Fairground waltz with the park under it: the chain lift climbs as the first ride's day runs, then a train roars by
        as each best time lands."""
        lands = [s + (T_STOP if i else T_FIRST) - T_HIT for i, s in enumerate(self.s_stops)]
        hits = self.s_stops + [self.s_list, self.s_end]
        music = shorts.score_magical(self.total, hits, 0, 0, self.s_stops[0], lands[0]).astype(float) / 32767
        passes = lands
        fx = shorts.park_sfx_stereo(self.total, self.s_stops[0] + .3, passes[0], passes[1:])[:len(music)]
        fx = fx / (np.abs(fx).max() + 1e-9)
        duck = 1 - .55 * shorts.sfx_moments(self.total, passes)[:len(music)]  # the music dips as each train rushes past
        mix = np.tanh((music[:, None] * (.8 * duck)[:, None] + fx * .75) * 1.1)
        mix *= np.minimum(1, (self.total - np.arange(len(mix)) / shorts.SR) / 1.2)[:, None]
        if self.opening:
            mix = shorts.add_voice(mix / (np.abs(mix).max() + 1e-9) * .6, self.voice_over())
        return (mix / (np.abs(mix).max() + 1e-9) * .89 * 32767).astype(np.int16)

    def voice_over(self):
        """What the presenter says and when: her two clips, each ride with its best time, and a line over the day plan."""
        out = [(0, self.opening.voice), (self.s_end, self.closing.voice),
               (self.s_list + .4, presenter.sound(presenter.voice_file("plan"), shorts.SR))]
        for i, (s, p) in enumerate(zip(self.s_stops, self.plan)):
            long = T_STOP if i else T_FIRST
            order = "first" if i == 0 else "last" if i == len(self.plan) - 1 else "then"
            out += [(s + at, v) for at, v in presenter.ride_lines(order, p["n"], p["at"], shorts.SR, long, long - T_HIT)]
        return out


def confetti(fr, t):
    d = ImageDraw.Draw(fr)
    rnd = random.Random(9)
    for _ in range(90):
        a, v = rnd.uniform(0, 2 * math.pi), rnd.uniform(350, 1150)
        x = W / 2 + math.cos(a) * v * min(t, 1.2) ** .7
        y = 420 + math.sin(a) * v * .8 * min(t, 1.2) ** .7 + 420 * t * t
        r, c, q = rnd.uniform(9, 17), rnd.choice(STOP_COLS + [HOT, WHITE]), t * rnd.uniform(4, 11) + a
        dx, dy = r * math.cos(q), r * math.sin(q)
        if y < H:
            d.polygon([(x - dx, y - dy), (x + dy * .5, y - dx * .5), (x + dx, y + dy), (x - dy * .5, y + dx * .5)], fill=c)


def words(P, label, day):
    """Title, description and tags for YouTube, in the same style as the top 5 reel."""
    plan = P["plan"]
    tag = "".join(ch for ch in label.replace("World of Adventures", "").title() if ch.isalnum())
    # Daz's wording (22 Dec). YouTube allows 100 characters, so a long park name gets a shorter date, always with the year.
    titles = [f"What should you ride first at {label} on {day:{f}}?" for f in ("%A %-d %B %Y", "%a %-d %B %Y", "%a %-d %b %Y", "%-d %b %Y")]
    title = next((t for t in titles if len(t) <= 100), titles[-1])
    tags = ["ThemePark", "UKThemeParks", tag, "QueueTimes", "FamilyDayOut", "Shorts"]
    text_ = shorts.describe(
        f"Going to {label} on {day:%A %-d %B %Y}?",
        "forecast which ride to head to first, and the best time to join each queue.",
        [p["photo"][1] for p in plan if p["photo"]], " ".join("#" + x for x in tags))
    clean = lambda x: x.replace("<", "").replace(">", "")
    return {"title": clean(title)[:100], "description": text_, "tags": tags, "date": day.isoformat(),
            "country": "United Kingdom", "parks": [label]}


_REEL = None


def _frame(f):
    return _REEL.draw(f / FPS).tobytes()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--park", required=True, help="park slug from config.json")
    ap.add_argument("--day", help="YYYY-MM-DD (default: tomorrow in UK time)")
    ap.add_argument("--presenter", action="store_true", help="the AI presenter opens and closes the reel and talks over it (presenter.py)")
    ap.add_argument("--stills", help="comma-separated times in seconds: save JPG frames instead of a video")
    ap.add_argument("--out", required=True, help="output .mp4 path")
    a = ap.parse_args()
    day = date.fromisoformat(a.day) if a.day else datetime.now(ZoneInfo("Europe/London")).date() + timedelta(days=1)
    P = load(a.park, day)
    if not P:
        sys.exit(1)
    cfg = shorts.load_config()[a.park]
    clips = []
    if a.presenter:
        gone = presenter.absent(["day-" + a.park, "end-1"], ["plan"])
        if gone:  # e.g. a new park: the reel goes out without her rather than not at all
            print("::warning::Made without the presenter, these clips are missing: " + ", ".join(gone))
        else:
            clips = [shorts.PresenterClip("day-" + a.park), shorts.PresenterClip("end-1")]
    reel = Reel(P, day, cfg, *clips)
    base = os.path.splitext(a.out)[0]
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    if a.stills:
        for t in a.stills.split(","):
            reel.draw(float(t)).save(f"{base}-{float(t):05.2f}.jpg", quality=90)
        print(f"{reel.total:.1f}s")
        return
    with tempfile.TemporaryDirectory() as tmp:
        wav = os.path.join(tmp, "sound.wav")
        shorts.write_wav(wav, reel.sound())
        ff = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
                               "-r", str(FPS), "-i", "-", "-i", wav, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "19",
                               "-preset", "medium", "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", a.out],
                              stdin=subprocess.PIPE)
        global _REEL
        _REEL = reel
        with multiprocessing.get_context("fork").Pool() as pool:  # frames are independent, so draw them on every core
            for px in pool.imap(_frame, range(int(reel.total * FPS)), chunksize=4):
                ff.stdin.write(px)
        ff.stdin.close()
        if ff.wait():
            sys.exit("ffmpeg failed")
    info = {**words(P, cfg["label"], day), "ai": bool(clips)}  # she looks real, so YouTube must be told (youtube_upload.py)
    with open(base + ".txt", "w", encoding="utf-8") as f:
        f.write(f"TITLE\n{info['title']}\n\nDESCRIPTION\n{info['description']}\n")
    with open(base + ".json", "w", encoding="utf-8") as f:
        json.dump(info, f, ensure_ascii=False, indent=1)
    print(f"Wrote {a.out} ({reel.total:.1f}s): " + ", ".join(f"{hm(p['at'])} {p['n']}" for p in P["plan"]))


if __name__ == "__main__":
    main()
