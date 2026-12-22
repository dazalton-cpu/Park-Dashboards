#!/usr/bin/env python3
"""Daily "timeline" reel for one park (Daz, 22 Dec): the day runs from opening to closing along a roller coaster track,
showing the forecast queue and the chance of running for the 5 most popular rides, the best time to join each queue and
which ride to go to first.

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

import shorts

ROOT = os.path.dirname(os.path.abspath(__file__))
W, H, FPS = 1080, 1920, 30
INK, WHITE, GOLD, HOT = "#160a3a", "#ffffff", "#FFD23F", "#FF2E63"
STOP_COLS = ["#FFD23F", "#14E0C6", "#FF8C42", "#5CC8FF", "#FF7AB6"]
X0, X1 = 80, 1000  # the whole day runs along the track between these
TRACK_LOW, TRACK_HIGH = 1650, 1465
T_HOOK, T_BOARD, T_FIRST, T_STOP, T_LIST, T_END = 2.6, 9.0, 3.1, 2.15, 3.0, 3.6  # 29.9 s: Shorts here stay under 30 s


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
    for i, p in enumerate(plan):
        x, ride = top[p["n"]], R.get(p["n"], {})
        shut = set(x.get("x") or [])
        p["h"] = {int(h): v for h, v in x["h"].items()}
        p["shut"] = {int(h) for h in shut}  # more likely shut than running
        p["ra"], p["order"] = x.get("ra") or 0, i
        if day.isoformat() == tomorrow:  # the ride data's availability forecast is for tomorrow
            p["avs"] = {h: ride["afh"][f"{h % 24:02d}"] for h in range(D["o"] // 60, (D["c"] - 1) // 60 + 1)
                        if f"{h % 24:02d}" in (ride.get("afh") or {})}
        else:
            p["avs"] = {}
        p["avh"] = p["avs"].get(p["at"] // 60)
        ph = ride.get("photo")
        f = ph and os.path.join(ROOT, "docs", "photos", ph["f"])
        p["photo"] = (f, f"{ph['by']}, {ph['lic']}") if f and os.path.exists(f) and ph.get("lic") else None
    return {"slug": slug, "D": D, "o": D["o"], "c": D["c"], "plan": plan,  # board: most popular first
            "board": [next(p for p in plan if p["n"] == x["n"]) for x in D["rides"] if any(p["n"] == x["n"] for p in plan)]}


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
        """Skyline, grass, supports, rails and hour labels. Drawn once at twice the size."""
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
        for h in range(math.ceil(self.o / 60), self.c // 60 + 1):  # hours along the grass
            x = self.x(h * 60)
            d.text(((x) * s, (1748 - y0) * s), f"{h % 24}", font=font(34 * s), fill=WHITE, anchor="mm",
                   stroke_width=4 * s, stroke_fill="#0c4a30")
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
    Rides without a free photo get a sunburst with their name."""

    def __init__(self, p, col):
        zoom = 1.22
        if p["photo"]:
            im = Image.open(p["photo"][0]).convert("RGB")
            asp = min(max(im.width / im.height, .86), 1.5)
            w, h = (900, int(900 / asp)) if 900 / asp <= 650 else (int(650 * asp), 650)
            im = Image.fromarray(shorts._cover(im, (int(w * zoom), int(h * zoom))))
            im = ImageEnhance.Contrast(ImageEnhance.Color(im).enhance(1.25)).enhance(1.06)
        else:
            w, h = 900, 560
            im = Image.new("RGB", (int(w * zoom), int(h * zoom)), col)
            d = ImageDraw.Draw(im, "RGBA")
            cx, cy = im.width / 2, im.height / 2
            for i in range(0, 24, 2):
                d.polygon([(cx, cy)] + [(cx + 1100 * math.cos(v), cy + 1100 * math.sin(v))
                                        for v in (i * math.pi / 12, (i + 1) * math.pi / 12)], fill=(255, 255, 255, 90))
            t = text("\n".join(wrap(p["n"], 14)), 104, WHITE, 10, max_w=780)
            im.paste(t, ((im.width - t.width) // 2, (im.height - t.height) // 2), t)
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
        if self.credit:
            im.paste(self.credit, (0, self.h - 34), self.credit)
        out = self.frame.copy()
        out.paste(im, (42, 42), self.mask)
        return out


def wrap(s, n):
    import textwrap
    return textwrap.wrap(s, n) or [s]


# ---------------------------------------------------------------- the video

class Reel:
    def __init__(self, P, day, cfg):
        self.P, self.day = P, day
        self.label = cfg["label"]
        lat, lon = P["D"]["start"]
        self.w = World(P, *sun_times(lat, lon, day, P["D"]["tz"]))
        self.plan, self.board = P["plan"], P["board"]
        self.cards = [Card(p, STOP_COLS[i % 5]) for i, p in enumerate(self.plan)]
        n = len(self.plan)
        self.s_board = T_HOOK
        self.s_stops = [T_HOOK + T_BOARD + (T_FIRST + (i - 1) * T_STOP if i else 0) for i in range(n)]
        self.s_list = self.s_stops[-1] + (T_STOP if n > 1 else T_FIRST)
        self.s_end = self.s_list + T_LIST
        self.total = self.s_end + T_END
        self.rows, self.strips = [self.row(p) for p in self.board], [self.strip(p) for p in self.board]
        logo = Image.open(os.path.join(ROOT, "assets", "channel-logo-192.png")).convert("RGBA").resize((64, 64), Image.LANCZOS)
        self.head = pill("        " + shorts.CHANNEL, 32, WHITE, INK).copy()
        m = Image.new("L", (256, 256), 0)
        ImageDraw.Draw(m).rounded_rectangle([0, 0, 255, 255], 60, fill=255)
        self.head.paste(logo.resize((44, 44), Image.LANCZOS), (24 + 22, self.head.height // 2 - 22), m.resize((44, 44)))
        self.end = None

    def ending(self, te):
        """The channel's animated end card (shorts.end_card), te seconds in."""
        if self.end is None:  # one figure per worker, reused for every frame
            self.end = shorts.plt.figure(figsize=(W / 100, H / 100), dpi=100, facecolor=shorts.BG)
        fig, made = self.end, datetime.now(ZoneInfo(self.P["D"]["tz"]))
        fig.clf()
        shorts.end_card(fig, min(te / 1.2, 1), f"forecast made {made:%A %-d %B %Y}",
                        follow="Follow for tomorrow's\nbest ride times", te=te)
        fig.canvas.draw()
        return Image.fromarray(np.asarray(fig.canvas.buffer_rgba())[..., :3].copy())

    # board: a heat map that scrolls through the day (Daz, 22 Dec) --------
    ROW_H, ROW_Y, GAP = 200, 356, 12
    CW, LEFT, VIEW, HEAD_X = 232, 50, 980, 400  # width of an hour, left edge and width of the window, where "now" sits

    def row(self, p):
        """The fixed part of a ride's row: white card and name."""
        im = rrect(1020, self.ROW_H, 30, WHITE).copy()
        t = text(p["n"], 40, INK, max_w=640)
        im.alpha_composite(t, (24 + 24, 24 + 32 - t.height // 2))
        return im

    def strip(self, p):
        """One ride's whole day, drawn once: forecast queue on top, chance of running below, in the site's colours."""
        o, c = self.P["o"], self.P["c"]
        im = Image.new("RGBA", (math.ceil((c - o) / 60 * self.CW), 134), "#ffffff00")
        for h in range(o // 60, (c - 1) // 60 + 1):
            a, b = max(o, h * 60), min(c, h * 60 + 60)
            x, w = round((a - o) / 60 * self.CW), round((b - a) / 60 * self.CW) - 6
            v, av = p["h"].get(h), p["avs"].get(h)
            if v is None:
                self.cell(im, x, 0, w, 84, "#dcd8ee", "not open", 32, "#6f6894")
            else:
                q = r5(v)
                self.cell(im, x, 0, w, 84, shorts.band(q, p["ra"] if p["ra"] >= 10 else 60), f"{q} min", 54)
            if av is not None and v is not None:
                self.cell(im, x, 90, w, 44, avail_colour(av), f"{av}% running", 28)
            else:
                self.cell(im, x, 90, w, 44, "#dcd8ee", "–", 28, "#6f6894")
        return im

    @staticmethod
    def cell(im, x, y, w, h, bg, txt, size, fg=WHITE):
        b = rrect(w, h, 14, bg, shadow=False).crop((24, 24, 24 + w, 24 + h))
        im.alpha_composite(b, (x, y))
        t = text(txt, size, fg, 0 if fg != WHITE else 3, max_w=w - 12, edge="#160a3a99")
        im.alpha_composite(t, (x + (w - t.width) // 2, y + (h - t.height) // 2))

    @lru_cache(None)
    def ticket(self, at, wait):
        im = rrect(212, 142, 26, GOLD, 8, INK).copy()
        for txt, size, y in (("JOIN AT", 24, 28), (at, 62, 68), (f"{wait} min" if wait else "walk on", 32, 113)):
            t = text(txt, size, INK)
            im.alpha_composite(t, ((im.width - t.width) // 2, 24 + y - t.height // 2))
        return im

    def draw_board(self, t, clock):
        o, c = self.P["o"], self.P["c"]
        run0, run1 = .7, T_BOARD - .9
        now = o + (c - o) * min(max((t - run0) / (run1 - run0), 0), 1)
        at_px = (now - o) / 60 * self.CW  # how far through the strip we are; the strip slides under a fixed "now" line
        off = min(max(at_px - (self.HEAD_X - self.LEFT), 0), max(0, self.strips[0].width - self.VIEW))
        x = self.LEFT + at_px - off
        fr = self.w.frame(now, clock)
        put(fr, self.head, W / 2, 96)
        put(fr, text("Queues & ride availability", 66, WHITE, 9, max_w=1000), W / 2, 186)
        put(fr, text("Forecast for the day  ·  green is best", 36, GOLD, 6), W / 2, 252)
        for h in range(math.ceil(o / 60), (c - 1) // 60 + 1):
            hx = self.LEFT + (h * 60 - o) / 60 * self.CW - off
            put(fr, text(f"{h % 24:02d}:00", 34, WHITE, 5), hx, 316)  # on the line where the hour starts
        for i, p in enumerate(self.board):
            y = self.ROW_Y + i * (self.ROW_H + self.GAP)
            slide = round((1 - ease((t + .2 - i * .07) / .4)) * 1100) * (1 if i % 2 else -1)
            put(fr, self.rows[i], W / 2 + slide, y + self.ROW_H / 2)
            win = self.strips[i].crop((round(off), 0, round(off) + self.VIEW, 134))
            fr.paste(win, (self.LEFT + slide, y + 56), win)
        d = ImageDraw.Draw(fr, "RGBA")
        end = self.ROW_Y + len(self.board) * (self.ROW_H + self.GAP) - self.GAP
        d.line([x, 330, x, end + 6], fill=INK, width=12)
        d.line([x, 330, x, end + 4], fill=HOT, width=6)
        for i, p in enumerate(self.board):  # each best time pops as "now" reaches it, then stays by the ride's name
            y = self.ROW_Y + i * (self.ROW_H + self.GAP)
            tt = (now - p["at"]) / (c - o) * (run1 - run0) + (t - run1 if t > run1 else 0)
            if tt > -.12:
                k = pop(tt + .12, .4)
                put(fr, pill(f"Best {hm(p['at'])}", 36, INK, GOLD, 20), 1018, y + 32, a=min(1, k), scale=k if k > 0 else 0, anchor="r")
                tx = self.LEFT + (p["at"] - o) / 60 * self.CW - off
                put(fr, self.ticket(hm(p["at"]), p["wait"]), min(tx, W - 130), y + 124, a=min(max((tx + 60) / 160, 0), 1), scale=k)
        put(fr, pill(hm(now // 5 * 5), 50, WHITE, HOT, border=5), min(max(x, 125), W - 125), 316)
        return fr

    # stops ------------------------------------------------------
    def draw_stop(self, i, t, clock):
        p, prev = self.plan[i], self.plan[i - 1]["at"] if i else self.P["o"]
        u = min(t / .8, 1)
        u = u * u * (3 - 2 * u)
        fr = self.w.frame(prev + (p["at"] - prev) * u, clock)
        col = STOP_COLS[i % 5]
        put(fr, self.head, W / 2, 96)
        if i == 0:
            put(fr, pill("GO HERE FIRST", 74, WHITE, HOT, 44, border=7), W / 2, 226, scale=pop(t) * (1 + .03 * math.sin(clock * 9)))
        else:
            put(fr, pill("THEN" if i < len(self.plan) - 1 else "FINISH WITH", 52, INK, col, 40), W / 2, 226, scale=pop(t))
        shown = prev + (p["at"] - prev) * u
        put(fr, text(hm(p["at"] if u > .97 else shown // 5 * 5), 230, WHITE, 16), W / 2, 402,
            scale=1 + .1 * math.sin(math.pi * min(max((t - .75) / .3, 0), 1)))
        k = ease((t - .1) / .45)
        card = self.cards[i].at(t / (T_STOP if i else T_FIRST), i % 2)
        put(fr, card.rotate((-2.5, 2)[i % 2], Image.BICUBIC, expand=True), W / 2 + (1 - k) * 1100, 860)
        a = pop(t - .4)
        if t > .4:
            put(fr, text("\n".join(wrap(p["n"], 36)[:2]), 66, WHITE, 9, max_w=1000), W / 2, 1268, scale=.7 + .3 * a, a=min(1, a))
        chips = [pill(f"{p['wait']} min queue" if p["wait"] else "Walk straight on", 42, INK, GOLD)]
        if p["avh"] is not None:
            chips.append(pill(f"{p['avh']}% likely running", 42, INK, WHITE))
        tot = sum(c.width - 48 for c in chips) + 22 * (len(chips) - 1)
        x = W / 2 - tot / 2
        for j, c in enumerate(chips):
            put(fr, c, x + (c.width - 48) / 2, 1376, scale=pop(t - .6 - j * .15) if t > .6 + j * .15 else 0)
            x += c.width - 48 + 22
        if i == 0 and t > .75:
            confetti(fr, t - .75)
        return fr

    # hook and list ----------------------------------------------
    def draw_hook(self, t, clock):
        o = self.P["o"]
        fr = self.w.frame(max(o, self.w.sr + 75), clock, train=False)
        x = -150 + 1350 * (t / T_HOOK)  # the train runs the whole track once
        self.w.train(fr, o + (x - X0) / (X1 - X0) * (self.P["c"] - o))
        put(fr, self.head, W / 2, 96)
        put(fr, pill(self.label, 46, INK, GOLD, max_w=900), W / 2, 204)
        beat = 1 + .025 * math.sin(clock * 10.5)
        put(fr, text("WHICH RIDE", 142, WHITE, 14, max_w=1000), W / 2, 342)
        put(fr, text("SHOULD YOU DO", 112, WHITE, 13, max_w=1000), W / 2, 478)
        put(fr, text("FIRST?", 220, GOLD, 18), W / 2, 646, scale=beat)
        shots = [i for i, p in enumerate(self.plan) if p["photo"]] or [0]
        spots = [(300, 950, -7), (775, 960, 6), (300, 1235, 5), (775, 1240, -5)]
        for j, i in enumerate(shots[:4] if len(shots) > 1 else shots):
            sx, sy, ang = spots[j] if len(shots) > 1 else (540, 1080, -3)
            put(fr, self.small(i, ang, len(shots) == 1), sx, sy, scale=1 + .05 * math.sin(clock * 5 + j * 1.6))
        put(fr, pill(f"{self.day:%A %-d %B}", 46, WHITE, HOT, border=5), W / 2, 1420)
        return fr

    @lru_cache(None)
    def small(self, i, ang, big):
        c = self.cards[i].at(.3)
        k = (840 if big else 480) / max(c.width, c.height * 1.3)
        return c.resize((int(c.width * k), int(c.height * k)), Image.LANCZOS).rotate(ang, Image.BICUBIC, expand=True)

    def draw_list(self, t, clock):
        fr = self.w.frame(self.plan[-1]["at"], clock)
        put(fr, self.head, W / 2, 96)
        put(fr, text("YOUR DAY PLAN", 104, GOLD, 12, max_w=1000), W / 2, 222)
        put(fr, text(self.label, 50, WHITE, 7, max_w=1000), W / 2, 318)
        n = len(self.plan)
        for i, p in enumerate(self.plan):
            y = 470 + i * 166
            k = ease((t + .1 - i * .08) / .3)
            put(fr, self.list_row(i), W / 2 + (1 - k) * 1100, y)
        tot = sum(p["wait"] for p in self.plan)
        y = 470 + n * 166 - 4
        said = f"About {tot} min queuing in total" if tot else "Barely any queuing all day"
        put(fr, pill(said, 44, WHITE, HOT, border=5), W / 2, y, scale=pop(t - .6) if t > .6 else 0)
        put(fr, text("Forecast only. Check ride status on the day.", 30, WHITE, 5), W / 2, y + 78)
        return fr

    @lru_cache(None)
    def list_row(self, i):
        p = self.plan[i]
        im = rrect(980, 146, 34, WHITE).copy()
        b = rrect(214, 114, 24, STOP_COLS[i % 5], shadow=False)
        im.alpha_composite(b, (24 + 16 - 24, 24 + 16 - 24))
        a = text(hm(p["at"]), 66, INK)
        im.alpha_composite(a, (24 + 16 + (214 - a.width) // 2, 24 + (146 - a.height) // 2))
        a = text(p["n"], 42, INK, max_w=700)
        im.alpha_composite(a, (24 + 254, 24 + 50 - a.height // 2))
        sub = (f"{p['wait']} min queue" if p["wait"] else "Walk straight on") + (
            f"  ·  {p['avh']}% likely running" if p["avh"] is not None else "")
        a = text(sub, 32, "#5a4f86", weight=700, max_w=700)
        im.alpha_composite(a, (24 + 254, 24 + 103 - a.height // 2))
        return im

    # -------------------------------------------------------------
    def draw(self, t):
        if t < self.s_board:
            return self.draw_hook(t, t)
        if t < self.s_stops[0]:
            return self.draw_board(t - self.s_board, t)
        if t < self.s_list:
            i = max(k for k, s in enumerate(self.s_stops) if t >= s)
            return self.draw_stop(i, t - self.s_stops[i], t)
        if t < self.s_end:
            return self.draw_list(t - self.s_list, t)
        u = (t - self.s_end) / .3
        end = self.ending(t - self.s_end)
        return end if u >= 1 else Image.blend(self.draw_list(T_LIST, t), end, max(0, u))

    def sound(self):
        """Fairground waltz with the park under it: the chain lift climbs while the day runs, then a train roars by at each stop."""
        hits = [self.s_board] + self.s_stops + [self.s_list, self.s_end]
        music = shorts.score_magical(self.total, hits, 0, 0, self.s_board, self.s_stops[0]).astype(float) / 32767
        passes = self.s_stops
        fx = shorts.park_sfx_stereo(self.total, self.s_board + .4, passes[0], passes[1:])[:len(music)]
        fx = fx / (np.abs(fx).max() + 1e-9)
        duck = 1 - .55 * shorts.sfx_moments(self.total, passes)[:len(music)]  # the music dips as each train rushes past
        mix = np.tanh((music[:, None] * (.8 * duck)[:, None] + fx * .75) * 1.1)
        mix *= np.minimum(1, (self.total - np.arange(len(mix)) / shorts.SR) / 1.2)[:, None]
        return (mix / (np.abs(mix).max() + 1e-9) * .89 * 32767).astype(np.int16)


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
    plan, first = P["plan"], P["plan"][0]
    tag = "".join(ch for ch in label.replace("World of Adventures", "").title() if ch.isalnum())
    title = f"Which ride first at {label}? Best ride times for {day:%A %-d %B}"
    if len(title) > 100:
        title = f"{label}: best ride times for {day:%A %-d %B}"
    lines = "\n".join(f"{hm(p['at'])} {p['n']} ({str(p['wait']) + ' min queue' if p['wait'] else 'walk on'}"
                      + (f", {p['avh']}% likely running" if p["avh"] is not None else "") + ")" for p in plan)
    credit = "; ".join(sorted({p["photo"][1] for p in plan if p["photo"]}))
    tags = ["ThemePark", "UKThemeParks", tag, "QueueTimes", "FamilyDayOut", "Shorts"]
    text_ = (f"Going to {label} on {day:%A %-d %B %Y}? 🎢 Start with {first['n']} at {hm(first['at'])}, then follow the "
             f"day hour by hour. Here are the best times to join the queue for {len(plan)} of the most popular rides:\n\n{lines}\n\n"
             f"🔔 Like and follow {shorts.CHANNEL.title()} for tomorrow's best ride times.\n\n{shorts.DISCLAIMER}\n\n{shorts.CREDITS}\n"
             + (f"Photos: {credit} (Wikimedia Commons)\n" if credit else "") + "\n" + " ".join("#" + x for x in tags))
    clean = lambda x: x.replace("<", "").replace(">", "")
    return {"title": clean(title)[:100], "description": clean(text_), "tags": tags, "date": day.isoformat(),
            "country": "United Kingdom", "parks": [label]}


_REEL = None


def _frame(f):
    return _REEL.draw(f / FPS).tobytes()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--park", required=True, help="park slug from config.json")
    ap.add_argument("--day", help="YYYY-MM-DD (default: tomorrow in UK time)")
    ap.add_argument("--stills", help="comma-separated times in seconds: save JPG frames instead of a video")
    ap.add_argument("--out", required=True, help="output .mp4 path")
    a = ap.parse_args()
    day = date.fromisoformat(a.day) if a.day else datetime.now(ZoneInfo("Europe/London")).date() + timedelta(days=1)
    P = load(a.park, day)
    if not P:
        sys.exit(1)
    cfg = shorts.load_config()[a.park]
    reel = Reel(P, day, cfg)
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
    info = words(P, cfg["label"], day)
    with open(base + ".txt", "w", encoding="utf-8") as f:
        f.write(f"TITLE\n{info['title']}\n\nDESCRIPTION\n{info['description']}\n")
    with open(base + ".json", "w", encoding="utf-8") as f:
        json.dump(info, f, ensure_ascii=False, indent=1)
    print(f"Wrote {a.out} ({reel.total:.1f}s): " + ", ".join(f"{hm(p['at'])} {p['n']}" for p in P["plan"]))


if __name__ == "__main__":
    main()
