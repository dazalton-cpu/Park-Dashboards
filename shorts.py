#!/usr/bin/env python3
"""Make vertical (1080 x 1920) chart videos for YouTube Shorts and Facebook Reels from the queue database.

  python shorts.py ride --park disneyland-park-paris --ride "Peter Pan's Flight" \
      --hook "This queue hit 90 minutes." --sub "The ride lasts about 3." --out shorts/peter-pan.mp4

Each video comes with a .txt file beside it holding a suggested title, caption and hashtags.
The video is silent: add music from the YouTube or Facebook audio library when posting.

The site address shown in the video comes from SHORTS_URL when set.
Needs matplotlib and ffmpeg. Reads data/parks.db (python db.py pull), or the file named by --db or PARKS_DB.
"""
import argparse
import json
import math
import os
import sqlite3
import subprocess
import sys
import textwrap
from datetime import date

import matplotlib

matplotlib.use("Agg")
import matplotlib.patheffects as pe  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from matplotlib.collections import PolyCollection  # noqa: E402
from matplotlib.patches import Arc, Circle, FancyBboxPatch, Polygon, Rectangle  # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))
CHANNEL = "INSIDE THE ATTRACTIONS"
SITE = os.environ.get("SHORTS_URL", "tinyurl.com/ParkDashboards")
W, H, FPS = 1080, 1920, 30

# The site's dark theme and queue colours (build.py)
BG, CARD, INK, MUTE, LINE = "#0f0d1c", "#1a1730", "#efedfb", "#a29dc2", "#2c2848"
ACCENT, WARM, PINK = "#6d3cf5", "#ff8a3d", "#d43fd0"
QUIET, MODERATE, BUSY, VBUSY, OFF = "#18b07b", "#e7b416", "#f2762e", "#e5384f", "#4a4566"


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


TAGLINE = "Ride performance and forecasting for theme parks\nacross UK, Europe and North America"


def header(fig, date_txt=None, alpha=1.0):
    fig.text(.5, .962, CHANNEL, ha="center", va="center", color=ACCENT, fontsize=26, fontweight="bold",
             alpha=alpha, zorder=5)
    fig.patches.append(Rectangle((.38, .946), .24, .004, transform=fig.transFigure, color=WARM, alpha=alpha,
                                 zorder=5))
    if date_txt:
        fig.patches.append(FancyBboxPatch((.29, .905), .42, .028, boxstyle="round,pad=0,rounding_size=.014",
                                          transform=fig.transFigure, color=CARD, alpha=.9 * alpha, zorder=5))
        fig.text(.5, .919, date_txt.upper(), ha="center", va="center", color=INK, fontsize=21,
                 fontweight="bold", alpha=alpha, zorder=6)


def end_card(fig, a, date_txt):
    fig.patch.set_facecolor(BG)
    for i, c in enumerate([ACCENT, PINK, WARM]):
        fig.patches.append(Rectangle((.2 + i * .2, .695), .2, .012, transform=fig.transFigure, color=c, alpha=a))
    fig.text(.5, .6, "INSIDE THE\nATTRACTIONS", ha="center", va="center", color=INK, fontsize=78,
             fontweight="bold", alpha=a, linespacing=1.05)
    for i, (line, col) in enumerate([("Plan your visit", QUIET), ("Track ride performance", MODERATE),
                                     ("Forecast ride availability", BUSY)]):
        b = ease((a - .2 - i * .15) / .5) if a < 1 else 1
        fig.text(.2, .47 - i * .045, "●", ha="center", va="center", color=col, fontsize=30, alpha=b)
        fig.text(.24, .47 - i * .045, line, ha="left", va="center", color=INK, fontsize=36, fontweight="bold",
                 alpha=b)
    fig.patches.append(FancyBboxPatch((.12, .28), .76, .06, boxstyle="round,pad=0,rounding_size=.025",
                                      transform=fig.transFigure, color=ACCENT, alpha=a))
    fig.text(.5, .31, SITE, ha="center", va="center", color="white", fontsize=38, fontweight="bold", alpha=a)
    fig.text(.5, .245, "Follow for more ride stories", ha="center", va="center", color=WARM, fontsize=30,
             fontweight="bold", alpha=a)
    fig.text(.5, .205, f"Data: {date_txt}", ha="center", va="center", color=MUTE, fontsize=24, alpha=a)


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
        ax.add_patch(Circle((cx, cy), r * 1.06, color=ACCENT, alpha=.18, lw=0))
        ax.add_patch(Circle((cx, cy), r * 1.02, color=ACCENT, alpha=.25, lw=0))
        ax.add_patch(Circle((cx, cy), r, color="#151233", lw=0))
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
        ax.add_collection(PolyCollection(polys, facecolor="#3b3566", edgecolor="#6f68a8", linewidths=1.2))


def park_location(slug, cfg, latlon):
    if latlon:
        return [float(v) for v in latlon.split(",")]
    p = cfg.get(slug, {})
    for key in ("entrance", "latlon", "location"):
        if p.get(key):
            return p[key][:2]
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
    open_w = [(w, i) for i, (_, o, w) in enumerate(rows) if o]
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
    T_GLOBE = 6.5 if globe else 0
    T_CLOCK = 5.5 if ride_min else 0
    T_GROW, T_PEAK, T_BEST, T_END = 6.5, 3.5, 4.0, 5.0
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
        u = min(max((t - .5) / 3.4, 0), 1)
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
        pin_t = t - 3.9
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
        u = ease((t - .6) / 2.4)
        q = worst * u
        ring(ax, W * .27, H * .56, 175, q / worst, VBUSY, "QUEUING", f"{q:.0f}")
        rr = min(ride_min, ride_min * ease((t - 3.1) / .6)) if t > 3.1 else 0
        ring(ax, W * .73, H * .56, 175, rr / worst, QUIET, "RIDING", f"{rr:.0f}" if t > 3.1 else "0")
        if t > 3.6:
            x = worst / ride_min
            fig.text(.5, .335, f"{x:.0f}× longer in the queue\nthan on the ride", ha="center", va="center",
                     color=INK, fontsize=46, fontweight="bold", alpha=ease((t - 3.6) / .5), linespacing=1.2)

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
            col = band(w, worst) if op else OFF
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
                c = "#3a3558" if in_peak and i != hi else QUIET if in_best else band(w, worst)
                ax.bar(i, w * ease(frac), width=.8, color=c)
            else:
                ax.bar(i, top * .04, width=.8, color=OFF)
        if in_best:
            p = ease((t - s_best) / .5)
            ax.annotate(f"Only {best} min at {best_t}", xy=(best_i, best), xytext=(best_i, best + top * .45),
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
            end_card(fig, min((t - s_end) / 1.2, 1), date_txt)
            return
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

    v = Video(args.out)
    for f in range(int(total * FPS)):
        v.frame(draw, f / FPS)
    v.close()

    tags = args.tags or "#ThemePark #QueueTimes #Shorts"
    with open(os.path.splitext(args.out)[0] + ".txt", "w") as f:
        f.write(f"TITLE\n{hook} {sub}".strip() + f" | {args.ride}\n\n"
                f"CAPTION\n{args.ride} at {park} hit a {worst}-minute posted wait at {peak_t} on {date_txt}. "
                f"Would you wait that long?\nPlan your visit, track ride performance and forecast ride availability: {SITE}\n\n"
                f"HASHTAGS\n{tags}\n")
    print(f"Wrote {args.out} ({total:.0f}s, peak {worst} min at {peak_t}, {n} readings)")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="kind", required=True)
    r = sub.add_parser("ride", help="one ride's queue through a day, building to its peak")
    r.add_argument("--park", required=True, help="park slug from config.json")
    r.add_argument("--ride", required=True, help="ride name as in the database")
    r.add_argument("--day", help="park's local date (default: latest day with readings)")
    r.add_argument("--hook", help="big opening line (default: 'This queue hit N minutes.')")
    r.add_argument("--answer", help="line over the day's chart (default: 'Those who were in the queue at HH:MM did.')")
    r.add_argument("--plan", help="line over the shortest queue (default: 'Maybe I can help you plan your day...')")
    r.add_argument("--sub", help="second line under the hook")
    r.add_argument("--tags", help="hashtags for the caption file")
    r.add_argument("--ride-minutes", type=float, help="how long the ride lasts; adds a queue-vs-ride clock scene")
    r.add_argument("--latlon", help="park location 'lat,lon' for the opening globe (default: config entrance)")
    r.add_argument("--photo", help="your own photo of the ride (JPG/PNG), shown full screen behind the video")
    r.add_argument("--stills", help="comma-separated times in seconds: save PNG frames instead of a video")
    r.add_argument("--db", help="path to parks.db")
    r.add_argument("--out", required=True, help="output .mp4 path")
    args = ap.parse_args()
    ride_video(args)


if __name__ == "__main__":
    main()
