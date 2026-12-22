#!/usr/bin/env python3
"""Weekly "biggest queues" reel for one country (Daz, 22 Dec): the 5 longest advertised queues of the last 7 days. Each one
flies to the park on the map, then shows the ride, its advertised queue, and how close our forecast for that hour was.

  python biggest_queues.py --country "United Kingdom" --out reels/uk-queues-2026-12-27.mp4

The morning reel job (availability.yml) calls make(): the UK on Sundays and the USA on Mondays.

Queues are what the parks advertised, straight from the database (python db.py pull), after the site's own clean-up of faulty
readings. The forecast is the site's morning forecast for that ride and hour, which only uses the days before it. Accuracy is
100% minus the gap between the forecast and the advertised queue, as a share of the advertised queue. A ride with no
forecast for that hour says so and gets no score.

Each ride appears once, on its worst day. To make it a tour of the country it's one ride per park; when too few parks are
open for that, up to two per park, and so on. The reel says which. The look, sounds, map and end card come from shorts.py.
Writes .mp4, .txt and .json (the handover file youtube.yml reads).
"""
import argparse
import json
import math
import multiprocessing
import os
import re
import subprocess
import sys
import tempfile
import textwrap
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
from matplotlib.patches import Circle, Ellipse, FancyBboxPatch, Polygon
import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
from PIL import Image

import availability_reel
import build
import db
import shorts
from shorts import H, NAVY, POP, W, ease

ROOT = os.path.dirname(os.path.abspath(__file__))
UK = "United Kingdom"
SHORT = {UK: "UK", "United States": "USA"}
THE = {UK: "the UK", "United States": "the USA"}
TOP, DAYS = 5, 7
MIN_WAIT = 30  # a shorter queue than this isn't worth a place, so another ride from a busier park gets it
FPS = shorts.FPS
INK = "#0a0a23"
T_INTRO, T_EACH, T_RECAP, T_END = 3.3, 4.1, 3.4, 2.7  # 29.9 s with 5 rides: Shorts stay under 30 s
T_MAP = 1.25  # how long the map shows before the ride
R_PARK = 16000  # map zoom on each park, as in the top 5 reel


# ---------------------------------------------------------------- data

def last_full_day(country, now=None):
    """Today if all of the country's parks that publish hours have closed for the day, otherwise yesterday."""
    now = now or datetime.now(ZoneInfo("UTC"))
    hours, latest = build.advertised_hours(), None
    for slug, p in shorts.load_config().items():
        if (p.get("country") or UK) != country:
            continue
        today = now.astimezone(ZoneInfo(p.get("tz") or "Europe/London")).date()
        h = hours.get((slug, today.isoformat()))
        done = today if not h or (h[4].tzinfo and now > h[4]) else today - timedelta(days=1)
        latest = min(latest or done, done)
    return latest


def metrics(first, last):
    """The site's figures for each recorded day up to `last`, with enough days before `first` to remake its forecasts."""
    cfg = build.load_config()
    build.PARK_TZ.update({p["slug"]: p.get("tz") for p in cfg["parks"]})
    days = [d for d in db.days() if (first - timedelta(days=31)).isoformat() <= d <= last.isoformat()]
    m = {d: build.analyse_day(d, cfg) for d in days}
    build.classify_closures(days, m, cfg)
    build.enrich_rides(days, m, cfg)
    return days, m


def accuracy(forecast, actual):
    return max(0, round(100 * (1 - abs(forecast - actual) / actual)))


def biggest(country, last, top=TOP):
    """(rides, first day, last day, rides allowed per park): the longest advertised queues, longest first."""
    first = last - timedelta(days=DAYS - 1)
    days, m = metrics(first, last)
    days = [d for d in days if d >= first.isoformat()]
    parks = {s: p for s, p in shorts.load_config().items() if (p.get("country") or UK) == country}
    best = {}
    for d in days:
        for slug in parks.keys() & m[d].keys():
            others = [r["ride"] for r in m[d][slug]["rides"]]
            for r in m[d][slug]["rides"]:
                if r.get("nopick") or r.get("kind") == "show" or (r.get("max") or 0) < MIN_WAIT:
                    continue
                if len({w for _, w in r["series"] if w is not None}) < 2:
                    continue  # the same queue all day: a stuck feed, not a real one
                at = next(t for t, w in r["series"] if w == r["max"])
                hour = lambda x: next((x[k] for k in (at[:2], str(int(at[:2]))) if k in (x or {})), None)
                it = {"slug": slug, "park": parks[slug]["label"], "ride": r["ride"], "wait": r["max"], "day": d, "at": at,
                      "avg": hour(r.get("hourly")) or 0, "fc": hour(r.get("fc_hourly")), "land": r.get("land"), "others": others}
                k = (slug, build.norm(r["ride"]))
                if k not in best or (it["wait"], it["avg"]) > (best[k]["wait"], best[k]["avg"]):
                    best[k] = it
    ranked = sorted(best.values(), key=lambda x: (-x["wait"], -x["avg"], x["ride"]))
    for cap in range(1, top + 1):  # one ride per park if there are enough parks
        out, used = [], {}
        for it in ranked:
            if used.get(it["slug"], 0) < cap and len(out) < top:
                used[it["slug"]] = used.get(it["slug"], 0) + 1
                out.append(it)
        if len(out) == top:
            break
    for it in out:
        it["acc"] = None if it["fc"] is None else accuracy(it["fc"], it["wait"])
        it["show_fc"] = None if it["fc"] is None else build.r5(it["fc"])
        it["loc"] = shorts.PARK_LATLON.get(it["slug"]) or shorts.park_location(it["slug"], parks, None)
        it["name"] = re.sub(r"[™®]", "", it["ride"]).replace("’", "'").strip()
    used = set()
    for it in sorted(out, key=lambda x: ride_photo_file(x) is None):  # rides with their own photo choose first
        it["photo"], it["credit"], it["other"] = photo(it, used)
    seen = [d for d in days if any(s in m[d] for s in parks)]
    return out, date.fromisoformat(seen[0]) if seen else first, last, cap


def ride_photo_file(it):
    """(path, photo details) of a free photo of this very ride, or None."""
    ph = build.ride_photo(it["slug"], it["ride"], [it["land"]], it["others"])
    f = ph and os.path.join(ROOT, "docs", "photos", ph["f"])
    ok = f and os.path.exists(f) and ph.get("lic") and ph["f"] not in availability_reel.SKIP_PHOTOS
    return (f, ph) if ok else None


def photo(it, used):
    """(image, credit, note for the screen when it shows another part of the park). `used` keeps one picture from standing
    in for two rides; of the park's other photos, the brightest is taken."""
    own = ride_photo_file(it)
    if own:
        f, ph = own
        by = re.sub(r"[^\w .,'&()-]", "", ph.get("by") or "", flags=re.A).strip() or "Wikimedia Commons"
        img, credit, other = shorts._cover(Image.open(f), shorts.PHOTO_SIZE), f"Photo: {by}, {ph['lic']}", None
    else:
        spare = [(i, c, f"Shown: {ride}") for i, c, ride in availability_reel.photos(it["slug"], k=8)]
        spare = [x for x in spare if x[0].tobytes() not in used] or [
            (i, c, f"Elsewhere at {it['park']}") for i, c in shorts.park_photos(it["slug"], k=8) if i.tobytes() not in used]
        if not spare:
            return None, None, None
        img, credit, other = max(spare, key=lambda x: x[0].mean())
    used.add(img.tobytes())
    return img, credit.replace("Photo: ", ""), other


# ---------------------------------------------------------------- drawing

def acc_colour(v):  # the same steps as the site's queue forecast accuracy
    return shorts.QUIET if v >= 80 else shorts.MODERATE if v >= 65 else shorts.BUSY if v >= 50 else shorts.VBUSY


def span(a, b):
    if a == b:
        return f"{b:%-d %B %Y}"
    left = f"{a:%-d}" if (a.month, a.year) == (b.month, b.year) else f"{a:%-d %B}" if a.year == b.year else f"{a:%-d %B %Y}"
    return f"{left} to {b:%-d %B %Y}"


class Reel:
    def __init__(self, country, items, first, last, cap):
        self.country, self.items, self.dates, self.cap = country, items, span(first, last), cap
        self.n = len(items)
        self.s_recap = T_INTRO + self.n * T_EACH
        self.s_end = self.s_recap + T_RECAP
        self.total = self.s_end + T_END
        self.globe = shorts.Globe()
        self.view = shorts.COUNTRY_VIEW.get(country) or (*items[0]["loc"], 4000)
        self.montage = [it["photo"] for it in reversed(items) if it["photo"] is not None]

    def say(self, fig, x, y, txt, size, fg="white", bg=None, a=1.0, z=8):
        if a <= 0:
            return
        box = dict(boxstyle="round,pad=0.32,rounding_size=0.5", fc=bg, ec="none", alpha=a) if bg else None
        fig.text(x, y, txt, ha="center", va="center", color=fg, fontsize=size, fontweight="bold", alpha=a, zorder=z, bbox=box,
                 linespacing=1.15, path_effects=None if bg else [pe.withStroke(linewidth=size / 5, foreground=INK)])

    def vivid(self, fig):
        ax = fig.add_axes([0, 0, 1, 1], zorder=-5)
        ax.imshow(shorts._vgrad(shorts.POP_BG), aspect="auto", interpolation="bilinear")
        ax.axis("off")

    def box(self, fig, x, y, w, h, col, a=1.0, z=7, r=.03):
        fig.patches.append(FancyBboxPatch((x, y), w, h, boxstyle=f"round,pad=0,rounding_size={r}",
                                          transform=fig.transFigure, color=col, alpha=a, zorder=z))

    def draw(self, fig, t):
        if t >= self.s_end:
            te = t - self.s_end
            shorts.end_card(fig, min(te / 1.2, 1), self.dates, follow="Check back next week\nfor the next top 5", te=te * 1.2)
        elif t >= self.s_recap:
            self.recap(fig, t - self.s_recap)
        elif t < T_INTRO:
            self.intro(fig, t)
        else:
            k = min(int((t - T_INTRO) / T_EACH), self.n - 1)
            self.ride(fig, k, t - T_INTRO - k * T_EACH)

    def intro(self, fig, t):
        if self.montage:
            shorts.show_photo(fig, self.montage[int(t / .5) % len(self.montage)], (t % .5) / .5)
            shorts.shade(fig)
        else:
            self.vivid(fig)
        shorts.header(fig, self.dates)
        pop = 1 + .08 * math.sin(min(t / .35, 1) * math.pi)
        for i, ln in enumerate(("How long would you", "queue for one ride?")):
            self.say(fig, .5, .772 - i * .066, ln, 46 * pop, fg=INK, bg=POP[i], a=ease((t - i * .15) / .3))
        b = ease((t - 1.1) / .35)
        self.say(fig, .5, .58, f"Top {self.n} biggest queues", 50, fg=INK, bg=POP[2], a=b)
        self.say(fig, .5, .518, f"in {THE.get(self.country, self.country)} this week", 46, a=b)
        self.say(fig, .5, .465, "One ride per park" if self.cap == 1 else f"Up to {self.cap} rides per park", 28, a=b)

    def ride(self, fig, k, tt):
        rank = self.n - k
        it, col = self.items[rank - 1], POP[(rank - 1) % len(POP)]
        if tt < T_MAP + .3:
            self.map(fig, k, it, rank, tt)
        u = tt - T_MAP
        if u >= 0:
            fade = ease(u / .3)
            if it["photo"] is not None:
                shorts.show_photo(fig, it["photo"], u / (T_EACH - T_MAP), alpha=fade)
                shorts.shade(fig)
            else:
                self.vivid(fig)
        shorts.header(fig, self.dates)
        big = 1 + .22 * math.sin(min(tt / .45, 1) * math.pi)
        dw, a = .17 * big, ease(tt / .3)
        for kw in (dict(color=col), dict(fill=False, ec="white", lw=6)):
            fig.patches.append(Ellipse((.5, .765), dw, dw * W / H, transform=fig.transFigure, alpha=a, zorder=7, **kw))
        fig.text(.5, .765, f"#{rank}", ha="center", va="center", color=INK, fontsize=82 * big, fontweight="bold", alpha=a, zorder=8)
        if u < 0:  # on the map: which park
            self.say(fig, .5, .66, "\n".join(textwrap.wrap(it["park"], 20)), 54, a=ease((tt - .3) / .3))
            return
        lines = textwrap.wrap(it["name"], 22)
        if len(lines) > 2:
            lines = [lines[0], textwrap.shorten(" ".join(lines[1:]), 24, placeholder="…")]
        self.say(fig, .5, .655, "\n".join(lines), 50 if len(lines) == 1 else 44, a=ease(u / .25))
        self.say(fig, .5, .59, it["park"], 28, fg=INK, bg=col, a=ease((u - .1) / .25))
        self.card(fig, it, col, u)
        if rank == 1 and u > .75:
            for q in range(26):  # confetti for number one
                ang, d = q / 26 * 2 * math.pi + q, (.05 + .38 * ease((u - .75) / 1.1)) * (.6 + .1 * ((q * 7) % 5))
                fig.patches.append(Ellipse((.5 + d * math.cos(ang) * .9, .765 + d * math.sin(ang) * .5), .024, .024 * W / H,
                                           transform=fig.transFigure, color=POP[q % 5], alpha=max(0, 1 - (u - .75) / 1.9), zorder=9))

    def card(self, fig, it, col, u):
        """White card: the advertised queue counting up, then our forecast and its accuracy bar."""
        b = ease((u - .1) / .3)
        x0, w, y0, h = .17, .66, .285, .265
        self.box(fig, x0, y0, w, h, "white", .96 * b)
        self.box(fig, x0, y0 + h - .04, w, .04, col, b, r=.02)
        put = lambda x, y, s, size, c=INK, ha="center", a=b, weight="bold": fig.text(
            x, y, s, ha=ha, va="center", color=c, fontsize=size, fontweight=weight, alpha=max(0, min(1, a)), zorder=9)
        put(.5, y0 + h - .02, "LONGEST ADVERTISED QUEUE", 21)
        put(.5, y0 + .173, f"{round(it['wait'] * ease((u - .15) / .8))} min", 88, "#e5384f")
        d = date.fromisoformat(it["day"])
        put(.5, y0 + .122, f"{d:%A %-d %B} at {it['at']}", 23, "#5b6475")
        c = ease((u - .95) / .3)
        fig.patches.append(FancyBboxPatch((x0 + .04, y0 + .1005), w - .08, .0006, boxstyle="square,pad=0",
                                          transform=fig.transFigure, color="#cfd6e2", alpha=c, zorder=8))
        if it["acc"] is None:
            put(.5, y0 + .066, "No forecast to score yet", 27, a=c)
            put(.5, y0 + .034, "We hadn't recorded this hour before", 20, "#5b6475", a=c)
        else:
            put(x0 + .04, y0 + .076, f"We forecast {it['show_fc']} min", 26, ha="left", a=c)
            put(x0 + .04, y0 + .049, "Forecast accuracy", 21, "#5b6475", "left", c)
            f = ease((u - 1.1) / .7)
            put(x0 + w - .04, y0 + .062, f"{round(it['acc'] * f)}%", 46, acc_colour(it["acc"]), "right", c)
            self.box(fig, x0 + .04, y0 + .018, w - .08, .012, "#e3e8f0", c, 8, .006)
            if it["acc"] * f >= 3:
                self.box(fig, x0 + .04, y0 + .018, (w - .08) * it["acc"] / 100 * f, .012, acc_colour(it["acc"]), c, 9, .006)
        if it["credit"]:
            txt = (it["other"] + ". " if it["other"] else "") + "Photo: " + it["credit"]
            fig.text(.5, y0 - .018, txt, ha="center", va="center", color="white", fontsize=15, alpha=.95 * b, zorder=9,
                     path_effects=[pe.withStroke(linewidth=3, foreground="black")])

    def map(self, fig, k, it, rank, tt):
        self.vivid(fig)
        ax = fig.add_axes([0, 0, 1, 1], zorder=1)
        ax.set_xlim(0, W); ax.set_ylim(0, H); ax.axis("off"); ax.patch.set_alpha(0)
        la0, lo0, r0 = self.view if k == 0 else (*self.items[rank]["loc"], R_PARK)
        la1, lo1 = it["loc"]
        u = ease(tt / .75)
        hop = math.hypot(la1 - la0, (lo1 - lo0) * math.cos(math.radians(la1)))
        lat, lon = la0 + (la1 - la0) * u, lo0 + (lo1 - lo0) * u
        r = (r0 + (R_PARK - r0) * u) * (1 - min(.85, .15 + hop / 12) * math.sin(math.pi * u) * (k > 0))  # pull back on long trips
        cx, cy = W / 2, H * .44
        self.globe.draw(ax, lon, lat, cx, cy, r)
        la, lo, a0, o0 = map(math.radians, (la1, lo1, lat, lon))
        x = cx + r * math.cos(la) * math.sin(lo - o0)
        y = cy + r * (math.cos(a0) * math.sin(la) - math.sin(a0) * math.cos(la) * math.cos(lo - o0))
        d = ease((tt - .5) / .3)
        y += (1 - d) * 260
        s = 1.4
        ax.add_patch(Circle((x, y), 11 * s, color=shorts.ACCENT, alpha=d, zorder=4))
        ax.add_patch(Polygon([[x - 24 * s, y + 38 * s], [x + 24 * s, y + 38 * s], [x, y - 2]], color=shorts.VBUSY, alpha=d, zorder=5))
        ax.add_patch(Circle((x, y + 52 * s), 28 * s, color=shorts.VBUSY, alpha=d, zorder=5))
        ax.text(x, y + 52 * s, str(rank), ha="center", va="center", color="white", fontsize=36, fontweight="bold", alpha=d, zorder=6)

    def recap(self, fig, tt):
        self.vivid(fig)
        shorts.header(fig, self.dates)
        a = ease(tt / .3)
        self.say(fig, .5, .79, "The full rundown", 54, fg=INK, bg=POP[2], a=a)
        top, rh = .715, .076
        self.box(fig, .17, top - rh * self.n - .055, .66, rh * self.n + .085, "white", .96 * a, 3)
        head = lambda x, s, ha: fig.text(x, top, s, ha=ha, va="center", color="#5b6475", fontsize=15, fontweight="bold",
                                         linespacing=1.1, alpha=a, zorder=4)
        head(.265, "RIDE", "left"); head(.625, "QUEUE", "center"); head(.755, "FORECAST\nACCURACY*", "center")
        for i, it in enumerate(self.items):
            b = ease((tt - .2 - i * .1) / .3)
            if b <= 0:
                continue
            y, dx, col = top - .055 - i * rh, .3 * (1 - b), POP[i % len(POP)]
            fig.patches.append(Ellipse((.215 + dx, y), .06, .06 * W / H, transform=fig.transFigure, color=col, alpha=b, zorder=4))
            put = lambda x, yy, s, size, c=NAVY, ha="center", **kw: fig.text(
                x + dx, yy, s, ha=ha, va="center", color=c, fontsize=size, fontweight="bold", alpha=b, zorder=5, **kw)
            put(.215, y, f"#{i + 1}", 21, INK)
            lines = textwrap.wrap(it["name"], 19)
            if len(lines) > 2:
                lines = [lines[0], textwrap.shorten(" ".join(lines[1:]), 19, placeholder="…")]
            put(.265, y + .009, "\n".join(lines), 17, ha="left", linespacing=1.0)
            put(.265, y - (.022 if len(lines) > 1 else .013), it["park"].replace(" World of Adventures", ""), 12.5, "#5b6475", "left")
            put(.625, y, f"{it['wait']} min", 20)
            if it["acc"] is None:
                put(.755, y, "no score", 15, "#5b6475")
            else:
                self.box(fig, .755 - .045 + dx, y - .014, .09, .028, acc_colour(it["acc"]), b, 4, .016)
                put(.755, y, f"{it['acc']}%", 19, "white")
        fig.text(.5, top - rh * self.n - .037, "*our forecast for that hour against the advertised queue", ha="center", va="center",
                 color="#5b6475", fontsize=15, alpha=a, zorder=5)

    # ------------------------------------------------------------ sound

    def sound(self):
        """The top 5 reel's mix: dramatic score, a real coaster passing on each reveal and a roar into number one."""
        S = shorts
        at = [T_INTRO + i * T_EACH for i in range(self.n)]
        music = S.score(self.total, [1.1] + at + [self.s_end], 0, 0, T_INTRO - 1.2, at[-1]).astype(float) / 32767
        passes = [T_INTRO - .1] + at[1:]
        fx = S.park_sfx_stereo(self.total, .3, passes[0], passes[1:],
                               S.ride_roar(self.items[0]["slug"], [self.items[0]["ride"]]))[:len(music)]
        fx = fx / (np.abs(fx).max() + 1e-9)
        duck = 1 - .55 * np.maximum(S.sfx_moments(self.total, passes), S.sfx_moments(self.total, [passes[-1] - 1.2], 3.0))[:len(music)]
        mix = np.tanh((music[:, None] * (.8 * duck)[:, None] + fx * .75) * 1.1)
        mix *= np.minimum(1, (self.total - np.arange(len(mix)) / S.SR) / 1.8)[:, None]
        return (mix / (np.abs(mix).max() + 1e-9) * .89 * 32767).astype(np.int16)


# ---------------------------------------------------------------- output

def words(reel, day):
    """Title, description and tags for YouTube."""
    c, s, items = reel.country, SHORT.get(reel.country, reel.country), reel.items
    tags = ["ThemePark", f"{s.replace(' ', '')}ThemeParks", "QueueTimes"]
    for it in items:
        t = re.sub(r"[^A-Za-z0-9]", "", it["park"].replace("World of Adventures", "").replace("LEGOLAND", "Legoland").title())
        if t not in tags and len(tags) < 7:
            tags.append(t)
    tags.append("Shorts")
    lines = "\n".join(
        f"#{i + 1} {it['name']}, {it['park']}: {it['wait']} min on {date.fromisoformat(it['day']):%A %-d %B} at {it['at']} ("
        + (f"we forecast {it['show_fc']} min, {it['acc']}% accurate" if it["acc"] is not None else "no forecast for that hour yet")
        + ")" for i, it in enumerate(items))
    credit = "; ".join(sorted({it["credit"] for it in items if it["credit"]}))
    rule = "one ride per park" if reel.cap == 1 else f"up to {reel.cap} rides per park"
    text = (f"How long would you queue for one ride? 🎢 These are the {len(items)} biggest queues in {THE.get(c, c)} from {reel.dates}, "
            f"with {rule}, and how close our forecasts came:\n\n{lines}\n\n"
            "Queues are the longest times the parks advertised. Accuracy compares our forecast for that ride and hour, made from "
            "earlier days, with the queue advertised.\n\n"
            f"🔔 Like, share and follow {shorts.CHANNEL.title()} for next week's top {len(items)}.\n\n{shorts.DISCLAIMER}\n\n{shorts.CREDITS}\n"
            + (f"Photos: {credit} (Wikimedia Commons)\n" if credit else "")
            + (shorts.sound_credits() + "\n" if shorts.sound_credits() else "") + "\n" + " ".join("#" + x for x in tags))
    clean = lambda x: x.replace("<", "").replace(">", "")
    return {"title": clean(f"Top {len(items)} biggest theme park queues in {THE.get(c, c)}, {reel.dates}")[:100],
            "description": clean(text), "tags": tags, "date": day.isoformat(), "country": c,
            "parks": list(dict.fromkeys(it["park"] for it in items))}


_REEL = _FIG = None


def _frame(f):
    global _FIG
    if _FIG is None:
        _FIG = plt.figure(figsize=(W / 100, H / 100), dpi=100, facecolor=shorts.BG)
    _FIG.clf()
    _REEL.draw(_FIG, f / FPS)
    _FIG.canvas.draw()
    return _FIG.canvas.buffer_rgba().tobytes()


def reel_id(country, day):
    return f"{SHORT.get(country, country).lower().replace(' ', '-')}-queues-{day.isoformat()}"


def make(country, day, out_dir, last=None):
    """For the reel timetable (availability.yml): write <id>.mp4, .txt and .json for the reel posted on `day` into out_dir.
    False if there's too little to show."""
    return render(country, day, os.path.join(out_dir, reel_id(country, day) + ".mp4"), last)


def render(country, day, out, last=None, stills=None):
    global _REEL
    items, first, last, cap = biggest(country, last or last_full_day(country))
    for i, it in enumerate(items):
        print(f"#{i + 1} {it['wait']} min {it['ride']} ({it['slug']}) {it['day']} {it['at']}, forecast {it['fc']}, accuracy {it['acc']}, "
              f"photo {'of another ride' if it['other'] else 'yes' if it['credit'] else 'none'}")
    if len(items) < TOP or any(not it["loc"] for it in items):
        print(f"::notice::No biggest queues reel for {country}: {len(items)} rides reached {MIN_WAIT} minutes")
        return False
    _REEL = reel = Reel(country, items, first, last, cap)
    base = os.path.splitext(out)[0]
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with multiprocessing.get_context("fork").Pool() as pool:  # frames are independent, so draw them on every core
        if stills:
            for t, px in zip(stills, pool.map(_frame, [round(t * FPS) for t in stills])):
                Image.frombytes("RGBA", (W, H), px).convert("RGB").save(f"{base}-{t:05.2f}.jpg", quality=90)
            print(f"{reel.total:.1f}s")
            return True
        with tempfile.TemporaryDirectory() as tmp:
            wav = os.path.join(tmp, "sound.wav")
            shorts.write_wav(wav, reel.sound())
            ff = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{W}x{H}",
                                   "-r", str(FPS), "-i", "-", "-i", wav, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "19",
                                   "-preset", "medium", "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", out],
                                  stdin=subprocess.PIPE)
            for px in pool.imap(_frame, range(int(reel.total * FPS)), chunksize=4):
                ff.stdin.write(px)
            ff.stdin.close()
            if ff.wait():
                raise RuntimeError("ffmpeg failed")
    info = words(reel, day)
    with open(base + ".txt", "w", encoding="utf-8") as f:
        f.write(f"TITLE\n{info['title']}\n\nDESCRIPTION\n{info['description']}\n")
    with open(base + ".json", "w", encoding="utf-8") as f:
        json.dump(info, f, ensure_ascii=False, indent=1)
    print(f"Wrote {out} ({reel.total:.1f}s)")
    return True


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--country", default=UK)
    ap.add_argument("--day", help="YYYY-MM-DD the reel is dated (default: tomorrow in UK time)")
    ap.add_argument("--last", help="YYYY-MM-DD last day of queues to include (default: the last day every park has finished)")
    ap.add_argument("--stills", help="comma-separated times in seconds: save JPG frames instead of a video")
    ap.add_argument("--out", required=True, help="output .mp4 path")
    a = ap.parse_args()
    day = date.fromisoformat(a.day) if a.day else datetime.now(ZoneInfo("Europe/London")).date() + timedelta(days=1)
    ok = render(a.country, day, a.out, date.fromisoformat(a.last) if a.last else None,
              [float(t) for t in a.stills.split(",")] if a.stills else None)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
