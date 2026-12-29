#!/usr/bin/env python3
"""Best ride availability reels (Daz, 22 Dec): takes on the last week, in the same style as the nightly top 5.

  python availability_reel.py video --kind uk --out reels/x.mp4        the UK parks
  python availability_reel.py video --kind europe --out reels/x.mp4    top 5 parks in Europe (UK included)
  python availability_reel.py video --kind america --out reels/x.mp4   top 5 parks in the USA
  python availability_reel.py video --kind rides --out reels/x.mp4     top 5 rides in the world: popular and rarely closed
  python availability_reel.py daily --out reels                        make the day's (run by .github/workflows/availability.yml)

Everything is read from the site's own pages (docs/rides/<slug>.json, docs/index.html), so no database is needed. Park
figures count only rides with a posted queue, so they can differ a little from the site's. The period is the 7 days up to
yesterday, or as much of it as has been recorded; the reel always shows the dates it really covers.

Timetable (Daz, 22 Dec evening): the UK reel every Saturday, public at 9am. The two daily reels are made by reels.py. The
other kinds, and the two weekly biggest queues reels (biggest_queues.py), are held: they're only made when asked for by
name (KINDS), and only go up when sent by hand. American parks are to follow later, with the same three reels.
"""
import argparse
import glob
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import textwrap
from datetime import date, timedelta

import numpy as np

import presenter
import shorts
from shorts import FPS, H, INK, NAVY, POP, POP_BG, QUIET, SR, W, ease, plt
from matplotlib.patches import Circle, Ellipse, FancyBboxPatch, Polygon
import matplotlib.patheffects as pe

ROOT = shorts.ROOT
KINDS = ("uk", "europe", "america", "rides")
QUEUES = {"queues-uk": "United Kingdom", "queues-usa": "United States"}  # biggest_queues.py
PLAN = {5: ("uk",)}  # weekday (Monday is 0): what is made that day
EUROPE = {"United Kingdom", "Ireland", "France", "Germany", "Netherlands", "Belgium", "Spain", "Italy", "Denmark",
          "Sweden", "Norway", "Finland", "Poland", "Austria", "Switzerland", "Portugal"}
MIN_DAYS = 3     # recorded days a park or ride needs
MIN_RIDES = 10   # with a posted queue, so a park with a handful of rides can't win on them alone
MIN_RIDES_UK = 8  # fewer parks to choose from, and Alton Towers has just 10 in winter
AREA = {"uk": "in the UK", "europe": "in Europe", "america": "in the USA", "rides": "in the world"}
RIDE_OPEN = 95   # "rarely closed": running at least this % of its park's opening hours
# close-ups of visitors, models or machines rather than rides, a ride as it looked before it was rebuilt (Test Track), and
# one filed under another ride's name (Dragon's Apprentice, shown for The Dragon)
SKIP_PHOTOS = {"legoland-windsor/ac99380fda.jpg",
               "legoland-windsor/0cb450032f.jpg",
               "epcot/e282d4193f.jpg",
               "legoland-windsor/fb70cc4bb5.jpg",
               "legoland-deutschland/dbf89cfc8a.jpg",
               "legoland-florida/321a1ecf4e.jpg",
               "legoland-deutschland/14331a3e6d.jpg",
               "universal-epic-universe/70dee4bcf1.jpg"}
VIEW = {"uk": (53.5, -2.5, 4200), "europe": (50, 8, 1500), "america": (38.5, -96, 1500), "rides": (35, -60, 700)}


# --- the figures ----------------------------------------------------------------------------------

def country(p):
    return p.get("country") or "United Kingdom"  # UK parks carry no country


def load_parks(last):
    """{slug: {...}} for parks whose feed can be trusted for the 7 days up to `last`. Same sums as the site: minutes
    running out of minutes the park was open; planned closures left out, unplanned all-day closures count as 0."""
    window = {(last - timedelta(days=i)).isoformat() for i in range(7)}
    out = {}
    for slug, p in shorts.load_config().items():
        try:
            with open(os.path.join(ROOT, "docs", "rides", slug + ".json"), encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            continue
        rides, days = {}, {}
        for name, r in d["rides"].items():
            rec = {k: x for k, x in r["days"].items() if k in window and x[5] != "planned" and x[3]}
            ran = [x for x in rec.values() if x[5] == "ran"]
            if not ran:
                continue
            for k, x in rec.items():
                days[k] = max(days.get(k, 0), x[3])
            waits = [x[0] for x in ran if x[0]]
            rides[name] = {"open": sum(x[2] for x in rec.values()), "of": sum(x[3] for x in rec.values()),
                           "days": len(rec), "live": any(x[1] > x[0] for x in ran), "queue": sum(waits) / len(waits) if waits else 0, "kind": r.get("kind"),
                           "rank": (r.get("pop") or [0, 999])[1], "photo": r.get("photo")}
            rides[name]["pct"] = 100 * rides[name]["open"] / rides[name]["of"]
        if len(days) < MIN_DAYS or max(days) < (last - timedelta(days=2)).isoformat():
            continue
        # Feeds that can't be trusted: "open" round the clock, or never a single minute's closure on any ride in the
        # whole period (parks closed for winter whose feed is stuck on "open" look exactly like that).
        shut = sum(r["of"] - r["open"] for r in rides.values())
        if max(days.values()) > 18 * 60 or shut <= 0:
            print(f"Leaving out {slug}: its live feed doesn't report closures believably")
            continue
        out[slug] = {"slug": slug, "label": p.get("label") or d["label"], "country": country(p), "rides": rides,
                     "days": sorted(days), "pct": 100 * sum(r["open"] for r in rides.values()) / sum(r["of"] for r in rides.values())}
    return out


def pickable(name, ride):
    import build
    return ride["kind"] != "show" and not build.NO_PICK.search(name)


def ranking(kind, last, n=5):
    """The top n, best first. Parks: by availability. Rides: rarely closed (RIDE_OPEN), then by average queue (how many
    people want to ride), one ride per park."""
    parks = load_parks(last)
    if kind != "rides":
        want = {"uk": {"United Kingdom"}, "europe": EUROPE, "america": {"United States"}}[kind]
        # Only rides whose posted queue moved count: a figure that never changes (Gardaland's 5 minutes all day) isn't live. Otherwise playgrounds and model displays, which never close, would lift a park
        # (LEGOLAND Deutschland's Miniland), and shows and character meets with set times would drag one down.
        for p in parks.values():
            p["rides"] = {k: x for k, x in p["rides"].items() if x["live"] and pickable(k, x)}
            p["pct"] = 100 * sum(x["open"] for x in p["rides"].values()) / max(1, sum(x["of"] for x in p["rides"].values()))
        items = [p for p in parks.values() if p["country"] in want and len(p["rides"]) >= (MIN_RIDES_UK if kind == "uk" else MIN_RIDES)]
        items.sort(key=lambda p: -p["pct"])
        for p in items[:n]:
            names = sorted((r for r in p["rides"] if pickable(r, p["rides"][r])), key=lambda r: p["rides"][r]["rank"])
            p["top"] = [(r, p["rides"][r]["pct"]) for r in names[:3]]
        return items[:n]
    items = [dict(p["rides"][r], ride=r, slug=p["slug"], label=p["label"], country=p["country"], dates=p["days"])
             for p in parks.values() for r in p["rides"]
             if pickable(r, p["rides"][r]) and p["rides"][r]["days"] >= MIN_DAYS and p["rides"][r]["pct"] >= RIDE_OPEN]
    items.sort(key=lambda r: (-r["queue"], -r["pct"]))
    seen, out = set(), []
    for r in items:
        if r["slug"] not in seen:
            seen.add(r["slug"])
            out.append(dict(r, days=r["dates"]))
    return out[:n]


def photos(slug, first=(), only=None, k=4):
    """[(image, credit, ride)]: the photos the site itself shows for rides that ran in the period, the named ones first."""
    from PIL import Image
    with open(os.path.join(ROOT, "docs", "rides", slug + ".json"), encoding="utf-8") as fh:
        rides = json.load(fh)["rides"]
    running = shorts.running_rides(slug) or set()
    names = [r for r in rides if rides[r].get("photo") and (r in only if only else r in running)]
    names = [r for r in names if rides[r]["photo"]["f"] not in SKIP_PHOTOS]
    names.sort(key=lambda r: (first.index(r) if r in first else 99, (rides[r].get("pop") or [0, 999])[1]))
    out, seen = [], set()
    for name in names:
        ph = rides[name]["photo"]
        if ph["f"] in seen:
            continue
        seen.add(ph["f"])
        try:
            img = shorts._cover(Image.open(os.path.join(ROOT, "docs", "photos", ph["f"])), shorts.PHOTO_SIZE)
        except Exception as e:  # a broken picture shouldn't stop the video
            print(f"Skipping photo {ph['f']}: {e}", file=sys.stderr)
            continue
        by = re.sub(r"[^\w .,'&()-]", "", ph.get("by") or "", flags=re.A).strip() or "Wikimedia Commons"
        out.append((img, f"{by}, {ph['lic']}", name))
        if len(out) == k:
            break
    return out


def positions():
    """{slug: (lat, lon)} from the home page's map."""
    with open(os.path.join(ROOT, "docs", "index.html"), encoding="utf-8") as fh:
        page = fh.read()
    return {m[0]: (float(m[2]), float(m[1])) for m in
            re.findall(r'data-slug="([^"]+)"[^>]*?data-lon="([-\d.]+)" data-lat="([-\d.]+)"', page)}


def span(days, year=False):
    """The dates covered. With the year for YouTube titles and descriptions (Daz, 22 Dec), without it on screen."""
    a, b = date.fromisoformat(min(days)), date.fromisoformat(max(days))
    if year:
        return f"{a:%-d %B %Y}–{b:%-d %B %Y}" if a.year != b.year else f"{span(days)} {b.year}"
    if a == b:
        return f"{a:%-d %B}"
    return f"{a:%-d}–{b:%-d %B}" if a.month == b.month else f"{a:%-d %B}–{b:%-d %B}"


def question(kind, items, year=False):
    """The opening line and, with the year, the YouTube title, in Daz's words (22 Dec), one phrase per line."""
    days = [d for it in items for d in it["days"]]
    a, b = date.fromisoformat(min(days)), date.fromisoformat(max(days))
    first = f"{a:%-d %B %Y}" if year and a.year != b.year else f"{a.day}" if a.month == b.month else f"{a:%-d %B}"
    dates = f"between {first} and {b:%-d %B}{f' {b.year}' if year else ''}?"
    if kind == "rides":
        return f"Which popular rides had\nthe best availability\n{dates}"
    return f"Which parks {AREA[kind]} had\nthe best ride availability\n{dates}"


# --- the video ------------------------------------------------------------------------------------

def tidy(name, n):
    name = re.sub(r"[™®©]", "", name).replace("’", "'").replace(" World of Adventures", "").strip()
    return name if len(name) <= n else name[:n - 1].rstrip(" -:,") + "…"


def video(kind, day, out, stills=None, until=None, with_her=False):
    last = until or day - timedelta(days=1)
    items = ranking(kind, last)
    n = len(items)
    if n < 3:
        sys.exit(f"Not enough recorded days for the {kind} reel yet")
    rides = kind == "rides"
    period = span([d for it in items for d in it["days"]])
    full = len({d for it in items for d in it["days"]}) >= 7
    where = AREA[kind]
    hook = question(kind, items)
    title = f"Top {n} rides {where}" if rides else f"Top {n} parks {where}"
    pos = positions()
    for it in items:
        it["loc"] = pos.get(it["slug"]) or shorts.PARK_LATLON.get(it["slug"]) or shorts.park_location(it["slug"], shorts.load_config(), None)
        if not it["loc"]:
            sys.exit(f"No map position for {it['label']}")
        it["photos"] = (photos(it["slug"], only=[it["ride"]]) or photos(it["slug"], k=3)) if rides else photos(it["slug"], [r for r, _ in it["top"]])
        it["name"] = tidy(it["ride"], 44) if rides else it["label"]
        print(f"{it['name']} ({it['label']}): {it['pct']:.1f}%, {len(it['days'])} days, {len(it['photos'])} photo(s)"
              + (f", queue {it['queue']:.0f}" if rides else f", {len(it['rides'])} rides"))
    montage = [ph[0] for it in items[1:] + items[:1] for ph in it["photos"][:2]]  # the winner comes last
    globe = shorts.Globe()
    cx, cy = W / 2, H * .5
    zoom = 9000
    t_intro, t_recap, t_end = 3.6, 3.5, 2.8
    each = [3.8] * (n - 1) + [4.7]  # the winner gets the longest
    opening = ending = None
    if with_her:  # the AI presenter opens and closes the reel, and talks over the rest
        gone = presenter.absent(["week", "end-1"], ["recap"] + [f"place-{i + 1}-{it['slug']}" for i, it in enumerate(items)])
        if kind != "uk" or gone:
            print("::warning::Made without the presenter, these clips are missing: " + (", ".join(gone) or "only the UK reel has them"))
        else:
            opening, ending = shorts.PresenterClip("week"), shorts.PresenterClip("end-1")
            t_intro, t_end = opening.length, ending.length
            if n > 4:
                each, t_recap = [3.55] * (n - 1) + [3.95], 2.85  # 29.9 s, with time to say every figure
    starts = [t_intro + sum(each[:i]) for i in range(n)]
    s_recap = t_intro + sum(each)
    s_end = s_recap + t_recap
    total = s_end + t_end  # 29.8 s with 5
    assert total < 30

    def say(fig, x, y, txt, size, fg=INK, bg=None, a=1.0, z=8):
        box = dict(boxstyle="round,pad=0.32,rounding_size=0.5", fc=bg, ec="none", alpha=a) if bg else None
        fig.text(x, y, txt, ha="center", va="center", color=fg, fontsize=size, fontweight="bold", alpha=a, zorder=z,
                 bbox=box, linespacing=1.15,
                 path_effects=None if bg else [pe.withStroke(linewidth=size / 5, foreground="#0a0a23")])

    def text(fig, x, y, txt, size, ha="left", col="#0a0a23", a=1.0, z=8, **kw):
        fig.text(x, y, txt, ha=ha, va="center", color=col, fontsize=size, fontweight="bold", alpha=a, zorder=z, **kw)

    def box(fig, x, y, w, h, col, a, z=7, r=.03):
        fig.patches.append(FancyBboxPatch((x, y), w, h, boxstyle=f"round,pad=0,rounding_size={min(r, w / 2, h / 2)}",
                                          transform=fig.transFigure, color=col, alpha=a, zorder=z, lw=0))

    def vivid(fig):
        ax = fig.add_axes([0, 0, 1, 1], zorder=-5)
        ax.imshow(shorts._vgrad(POP_BG), aspect="auto", interpolation="bilinear")
        ax.axis("off")

    def chart_map(fig, lat, lon, r, pin=None):
        ax = fig.add_axes([0, 0, 1, 1], zorder=1)
        ax.set_xlim(0, W); ax.set_ylim(0, H); ax.axis("off"); ax.patch.set_alpha(0)
        globe.draw(ax, lon, lat, cx, cy, r)
        if pin:
            (la, lo), drop, rank = pin
            la, lo, la0, lo0 = map(math.radians, (la, lo, lat, lon))
            x = cx + r * math.cos(la) * math.sin(lo - lo0)
            y = cy + r * (math.cos(la0) * math.sin(la) - math.sin(la0) * math.cos(la) * math.cos(lo - lo0)) + (1 - drop) * 260
            ax.add_patch(Polygon([[x - 24, y + 38], [x + 24, y + 38], [x, y - 2]], color=shorts.VBUSY, alpha=drop, zorder=5))
            ax.add_patch(Circle((x, y + 52), 28, color=shorts.VBUSY, alpha=drop, zorder=5))
            ax.text(x, y + 52, str(rank), ha="center", va="center", color="white", fontsize=26, fontweight="bold",
                    alpha=drop, zorder=6)

    def intro(fig, t):
        if montage:
            k = int(t / .42) % len(montage)
            shorts.show_photo(fig, montage[k], (t % .42) / .42)
            shorts.shade(fig)
        else:
            vivid(fig)
        for i, ln in enumerate(hook.split("\n")):
            say(fig, .5, .77 - i * .062, ln, 38 * min(1, 30 / len(ln)), fg="#0a0a23", bg=POP[(0, 1, 3)[i]], a=ease((t - i * .15) / .3))
        b = ease((t - 1.3) / .35)
        if b:
            say(fig, .5, .54, title, 50, fg="#0a0a23", bg=POP[2], a=b)

    def scene(fig, k, tt):
        rank, it = n - k, items[n - 1 - k]
        col, phs, dur = POP[rank - 1], it["photos"], each[k]
        t_ph = .95 if phs else 99
        if tt < t_ph + .3:
            vivid(fig)
            la0, lo0, r0 = VIEW[kind] if k == 0 else (*items[rank]["loc"], zoom)
            la1, lo1 = it["loc"]
            u = ease(tt / .7)
            dlon = (lo1 - lo0 + 180) % 360 - 180  # the short way round the globe
            r = (r0 + (zoom - r0) * u) * (1 - (.85 if rides else .5) * math.sin(math.pi * u) * (k > 0))
            chart_map(fig, la0 + (la1 - la0) * u, lo0 + dlon * u, max(r, 520), (it["loc"], ease((tt - .5) / .3), rank))
        if phs and tt >= t_ph:
            seg = (dur - t_ph) / len(phs)
            q = min(int((tt - t_ph) / seg), len(phs) - 1)
            into = tt - t_ph - q * seg
            shorts.show_photo(fig, phs[q][0], into / seg, alpha=ease(into / .3) if q == 0 else 1)
            if q and into < .25:
                shorts.show_photo(fig, phs[q - 1][0], 1, alpha=1 - into / .25, z=1.5)
            shorts.shade(fig)
            fig.text(.5, .548, ("" if rides and phs[q][2] == it["ride"] else
                                 f"{'Elsewhere in the park: ' if rides else ''}{tidy(phs[q][2], 30)}  ·  ") + "Photo: " + phs[q][1], ha="center",
                     va="center", color="white", fontsize=15, alpha=.95, zorder=6,
                     path_effects=[pe.withStroke(linewidth=3, foreground="black")])
        shorts.header(fig, period)
        a = ease(tt / .3)
        big = 1 + .22 * math.sin(min(tt / .45, 1) * math.pi)
        dw, dh = .19 * big, .19 * big * W / H
        for kw in ({"color": col}, {"fill": False, "ec": "white", "lw": 6}):
            fig.patches.append(Ellipse((.5, .76), dw, dh, transform=fig.transFigure, alpha=a, zorder=7, **kw))
        text(fig, .5, .76, f"#{rank}", 92 * big, "center", a=a)
        name = "\n".join(textwrap.wrap(it["name"], 20 if len(it["name"]) <= 40 else 24))
        lines = name.count("\n") + 1
        say(fig, .5, .637, name, {1: 56, 2: 48}.get(lines, 38), a=ease((tt - .2) / .3))
        # the card: the availability figure counts up beside its bar
        b = ease((tt - .6) / .3)
        up = ease((tt - .7) / .9)
        x0, wd, y0, h = .17, .66, .246, .276  # centred, and clear of the like and share buttons (Daz, 22 Dec)
        box(fig, x0, y0, wd, h, "white", .96 * b)
        box(fig, x0, y0 + h - .04, wd, .04, col, b, r=.02)
        text(fig, x0 + wd / 2, y0 + h - .02, "AVAILABILITY", 19, "center", a=b)
        shown = it["pct"] * up if up < 1 else it["pct"]
        text(fig, x0 + .03, y0 + h - .08, f"{shown:.1f}%", 58, a=b)
        sub = (f"of {it['label']}'s\nopening hours" if len(it["label"]) < 20 else "of the park's\nopening hours") if rides else \
            f"of opening hours,\n{len(it['rides'])} rides with queues"
        text(fig, x0 + wd - .03, y0 + h - .08, sub, 18, "right", "#5b6475", a=b, linespacing=1.25)
        box(fig, x0 + .03, y0 + h - .127, wd - .06, .014, "#e3e8f0", b)
        if up > .02:
            box(fig, x0 + .03, y0 + h - .127, (wd - .06) * shown / 100, .014, QUIET, b, z=8)
        if not rides:
            text(fig, x0 + .03, y0 + .132, "ITS MOST POPULAR RIDES", 14, col="#5b6475", a=b)
        rows = ([("Park", it["label"]), ("Average queue", f"{it['queue']:.0f} min"), ("Country", it["country"])] if rides
                else [(tidy(r, 33), f"{p:.0f}%") for r, p in it["top"]])
        for i, (left, right) in enumerate(rows):
            c = ease((tt - .9 - i * .15) / .3)
            yy = y0 + (.115 if rides else .102) - i * .037
            text(fig, x0 + .03, yy, left, 21 if len(left) <= 26 else 18.5, a=c, col="#5b6475" if rides else "#0a0a23")
            if rides and i != 1:
                text(fig, x0 + wd - .03, yy, tidy(right, 27), 21, "right", a=c)
            else:
                fc = col if rides else QUIET if p_ok(right) else "#e7b416"
                text(fig, x0 + wd - .045, yy, right, 21, "right", a=c, z=9,
                     bbox=dict(boxstyle="round,pad=0.28,rounding_size=0.6", fc=fc, ec="none", alpha=c))
        if rank == 1 and tt > .9:  # confetti for number one
            for q in range(26):
                ang = q / 26 * 2 * math.pi + q
                d = (.05 + .38 * ease((tt - .9) / 1.1)) * (.6 + .4 * ((q * 7) % 5) / 4)
                fig.patches.append(Ellipse((.5 + d * math.cos(ang) * .9, .76 + d * math.sin(ang) * .5), .024,
                                           .024 * W / H, transform=fig.transFigure, color=POP[q % 5],
                                           alpha=max(0, 1 - (tt - .9) / 2.2), zorder=9))

    def p_ok(txt):
        return float(txt.rstrip("%")) >= 90

    def recap(fig, tt):
        vivid(fig)
        a = ease(tt / .35)
        say(fig, .5, .79, "The full rundown", 54, fg="#0a0a23", bg=POP[2], a=a)
        say(fig, .5, .735, ("Popular and rarely closed, " if rides else f"Parks {where}, ") + period, 28, a=a)
        top, rh, x0, wd = .685, .075, .17, .66  # centred, as the card
        box(fig, x0, top - rh * n - .062, wd, rh * n + .087, "white", .95 * a, z=3)
        text(fig, x0 + .1, top + .003, "RIDE" if rides else "PARK", 15, col="#5b6475", a=a)
        if rides:
            text(fig, x0 + wd - .165, top + .003, "AVG QUEUE", 13, "right", "#5b6475", a=a)
        text(fig, x0 + wd - .025, top + .003, "AVAILABILITY", 11.5 if rides else 15, "right", "#5b6475", a=a)
        for r, it in enumerate(items):
            b = ease((tt - .25 - r * .12) / .3)
            if b <= 0:
                continue
            y, dx, col = top - .05 - r * rh, .3 * (1 - b), POP[r]
            fig.patches.append(Ellipse((x0 + .05 + dx, y), .065, .065 * W / H, transform=fig.transFigure, color=col, alpha=b, zorder=4))
            text(fig, x0 + .05 + dx, y, f"#{r + 1}", 22, "center", a=b)
            if rides:
                text(fig, x0 + .1 + dx, y + .011, tidy(it["ride"], 25), 17, col=NAVY, a=b)
                text(fig, x0 + .1 + dx, y - .013, tidy(it["label"], 27), 14, col="#5b6475", a=b)
                text(fig, x0 + wd - .165 + dx, y, f"{it['queue']:.0f} min", 18, "right", NAVY, a=b)
            else:
                text(fig, x0 + .1 + dx, y + .011, tidy(it["label"], 28), 19, col=NAVY, a=b)
                text(fig, x0 + .1 + dx, y - .013, f"{len(it['rides'])} rides with queues" if kind == "uk" else it["country"], 14, col="#5b6475", a=b)
            text(fig, x0 + wd - .035 + dx, y, f"{it['pct']:.1f}%", 20, "right", a=b, z=9,
                 bbox=dict(boxstyle="round,pad=0.28,rounding_size=0.6", fc=col, ec="none", alpha=b))
        note = ("Longest queues among rides with 95%+ availability, one per park" if rides else
                "Share of opening hours that rides with queues were running")
        text(fig, x0 + wd / 2, top - rh * n - .035, note, 13.5, "center", "#5b6475", a=a)

    def draw(fig, t):
        if t >= s_end and ending:
            te = t - s_end
            ending.show(fig, te)
            say(fig, .5, .40, "Don't forget to\nlike & share", 46, fg="#0a0a23", bg=POP[2], a=ease(te / .3))
            say(fig, .5, .315, "Follow for more\nride availability", 32, fg="#0a0a23", bg=POP[1], a=ease((te - .5) / .3))
        elif t < t_intro and opening:
            opening.show(fig, t)
            for i, ln in enumerate(hook.split("\n")):
                say(fig, .5, .425 - i * .057, ln, 36 * min(1, 26 / len(ln)), fg="#0a0a23", bg=POP[(0, 1, 3)[i]], a=ease((t - .5 - i * .15) / .3))
        elif t >= s_end:
            shorts.end_card(fig, min((t - s_end) / 1.2, 1), period, follow="Follow for more\nof the world's best rides"
                            if rides else "Follow for more\nride availability", te=t - s_end)
        elif t >= s_recap:
            recap(fig, t - s_recap)
        elif t < t_intro:
            intro(fig, t)
        else:
            k = max(i for i in range(n) if t >= starts[i])
            scene(fig, k, t - starts[k])

    base = os.path.splitext(out)[0]
    if stills:
        fig = plt.figure(figsize=(W / 100, H / 100), dpi=100, facecolor=shorts.BG)
        for ts in stills.split(","):
            fig.clf()
            draw(fig, float(ts))
            fig.savefig(f"{base}-{ts}s.png", dpi=50)
        print(f"Total {total:.1f}s")
        return
    silent = base + ".silent.mp4"
    v = shorts.Video(silent)
    for f in range(int(total * FPS)):
        v.frame(draw, f / FPS)
    v.close()
    lines = []
    if opening:
        lines = [(0, opening.voice), (s_end, ending.voice), (s_recap + .1, presenter.sound(presenter.voice_file("recap"), SR))]
        lines += [(starts[k] + .1, presenter.pct_line(n - k, items[n - 1 - k]["slug"], items[n - 1 - k]["pct"], SR, each[k] - .05)) for k in range(n)]
    add_sound(silent, out, total, t_intro, starts, s_end, items[0], lines)
    os.remove(silent)
    write_caption(base, kind, items, day, full, where, bool(opening))
    print(f"Wrote {out} ({total:.1f}s)")


def add_sound(silent, out, total, t_intro, starts, s_end, top, lines=()):
    """The nightly reel's mix: code-made music that dips as each train rushes past, real ride sounds on top."""
    music = shorts.score(total, [1.4] + starts + [s_end], 0, 0, t_intro - 1.2, starts[-1], True).astype(float) / 32767
    passes = [t_intro - .1] + starts[1:]
    named = [top["ride"]] if "ride" in top else [r for r, _ in top["top"]]
    fx = shorts.park_sfx_stereo(total, .3, passes[0], passes[1:], shorts.ride_roar(top["slug"], named))[:len(music)]
    fx = fx / (np.abs(fx).max() + 1e-9)
    duck = 1 - .55 * np.maximum(shorts.sfx_moments(total, passes), shorts.sfx_moments(total, [passes[-1] - 1.2], 3.0))[:len(music)]
    mix = np.tanh((music[:, None] * (.8 * duck)[:, None] + fx * .75) * 1.1)
    mix *= np.minimum(1, (total - np.arange(len(mix)) / SR) / 1.8)[:, None]
    if lines:
        mix = shorts.add_voice(mix / (np.abs(mix).max() + 1e-9) * .6, lines)
    with tempfile.TemporaryDirectory() as tmp:
        wav = os.path.join(tmp, "score.wav")
        shorts.write_wav(wav, (mix / (np.abs(mix).max() + 1e-9) * .89 * 32767).astype(np.int16))
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", silent, "-i", wav, "-c:v", "copy", "-c:a", "aac",
                        "-b:a", "192k", "-shortest", "-movflags", "+faststart", out], check=True)


def write_caption(base, kind, items, day, full, where, ai=False):
    # Daz: the description never gives away the results, so no names, places or figures, and nothing in ranking order
    yt = question(kind, items, year=True).replace("\n", " ")
    period = span([d for it in items for d in it["days"]], year=True)
    when = f"in the last week ({period})" if full else f"over {period}"
    if kind == "rides":
        ask = "Looking for a popular ride you can count on?"
        does = f"find rides with huge queues that hardly ever closed {when}."
        tags = "#ThemePark #RollerCoaster #BestRides #Shorts"
    else:
        ask = f"Planning a theme park trip {where}?"
        does = f"compare how often the rides were open at parks {where} {when}."
        tags = "#ThemePark #RideAvailability " + {"uk": "#UKThemeParks", "europe": "#EuropeanThemeParks", "america": "#USAThemeParks"}[kind] + " #Shorts"
    text = shorts.describe(ask, does, [c for it in items for _, c, _ in it["photos"]], tags)
    with open(base + ".txt", "w", encoding="utf-8") as f:
        f.write(f"TITLE\n{yt}\n\nDESCRIPTION\n{text}\n")
    with open(base + ".json", "w", encoding="utf-8") as f:
        json.dump({"title": yt[:100], "description": text, "date": day.isoformat(),
                   "ai": ai,  # the presenter looks real, so YouTube must be told (youtube_upload.py)
                   "tags": [h[1:] for h in tags.split()] + sorted(re.sub(r"[^A-Za-z0-9]", "", it["label"].title()) for it in items),
                   "parks": [it["label"] for it in items]}, f, ensure_ascii=False, indent=1)


# --- the timetable ----------------------------------------------------------------------------------

def daily(out):
    """Make what PLAN says for the day and isn't on the "reels" release yet, or exactly the KINDS asked for."""
    import reels
    day = date.fromisoformat(os.environ["DAY"]) if os.environ.get("DAY") else reels.uk_today()
    asked = [k for k in os.environ.get("KINDS", "").split(",") if k in KINDS or k in QUEUES]
    kinds = asked or PLAN.get(day.weekday(), ())
    if kinds and not asked:
        repo = os.environ.get("GITHUB_REPOSITORY", "dazalton-cpu/park-dashboards")
        r = reels.gh("api", f"repos/{repo}/releases/tags/{reels.TAG}", "--jq", ".assets[].name", check=False)
        if r.returncode:
            sys.exit("Couldn't read the reels release, so it isn't clear whether today's reel has been made")
        kinds = [k for k in kinds if f"availability-{k}-{day.isoformat()}.json" not in r.stdout.split()]
    print(f"{day}: making {', '.join(kinds) or 'nothing'}")
    os.makedirs(out, exist_ok=True)
    failed = []
    for kind in kinds:
        if kind in QUEUES:
            import biggest_queues
            if not biggest_queues.make(QUEUES[kind], day, out):
                failed.append(kind)
            continue
        base = os.path.join(out, f"availability-{kind}-{day.isoformat()}")
        cmd = [sys.executable, os.path.abspath(__file__), "video", "--kind", kind, "--day", day.isoformat(), "--out", base + ".mp4"]
        cmd += ["--until", os.environ["UNTIL"]] if os.environ.get("UNTIL") else []
        with_her = os.environ.get("PRESENTER") == "true" and kind == "uk"  # the AI presenter (presenter.py)
        if subprocess.run(cmd + (["--presenter"] if with_her else [])).returncode and with_her:
            print("::warning::The reel with the presenter failed, so making it without her")
            subprocess.run(cmd)
        if not os.path.exists(base + ".json"):  # leave nothing half-made behind for the publish step
            for f in glob.glob(base + "*"):
                os.remove(f)
            failed.append(kind)
    if failed:
        print(f"::warning::Not made for {day}: {', '.join(failed)}")
    if kinds and len(failed) == len(kinds):
        sys.exit(1)  # so the run shows as failed, and the collector tries again


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=["video", "daily"])
    ap.add_argument("--kind", choices=KINDS)
    ap.add_argument("--day", help="YYYY-MM-DD the reel is posted (default today, UK); it covers the 7 days before")
    ap.add_argument("--until", help="YYYY-MM-DD last day the reel covers (default the day before --day), for a remake posted later")
    ap.add_argument("--out", required=True)
    ap.add_argument("--presenter", action="store_true", help="the AI presenter opens and closes the UK reel and talks over it (presenter.py)")
    ap.add_argument("--stills", help="comma separated seconds: save PNGs instead of a video")
    a = ap.parse_args()
    if a.step == "daily":
        return daily(a.out)
    import reels
    video(a.kind, date.fromisoformat(a.day) if a.day else reels.uk_today(), a.out, a.stills,
          date.fromisoformat(a.until) if a.until else None, a.presenter)


if __name__ == "__main__":
    main()
