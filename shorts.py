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
import os
import sqlite3
import subprocess
import sys
import textwrap
from datetime import date

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyBboxPatch, Rectangle  # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))
CHANNEL = "INSIDE THE ATTRACTIONS"
SITE = os.environ.get("SHORTS_URL", "dazalton-cpu.github.io/Park-Dashboards")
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


def header(fig, alpha=1.0):
    fig.text(.5, .955, CHANNEL, ha="center", va="center", color=ACCENT, fontsize=26, fontweight="bold",
             alpha=alpha, fontfamily="DejaVu Sans")
    fig.patches.append(Rectangle((.38, .938), .24, .004, transform=fig.transFigure, color=WARM, alpha=alpha))


def end_card(fig, a):
    fig.patch.set_facecolor(BG)
    for i, c in enumerate([ACCENT, PINK, WARM]):
        fig.patches.append(Rectangle((.2 + i * .2, .65), .2, .012, transform=fig.transFigure, color=c, alpha=a))
    fig.text(.5, .56, "INSIDE THE\nATTRACTIONS", ha="center", va="center", color=INK, fontsize=78,
             fontweight="bold", alpha=a, linespacing=1.05)
    fig.text(.5, .455, "Live queue times for 100+ theme parks\nupdated every 15 minutes", ha="center", va="center",
             color=MUTE, fontsize=34, alpha=a, linespacing=1.4)
    fig.patches.append(FancyBboxPatch((.2, .345), .6, .055, boxstyle="round,pad=0,rounding_size=.025",
                                      transform=fig.transFigure, color=ACCENT, alpha=a))
    fig.text(.5, .3725, "Follow for more", ha="center", va="center", color="white", fontsize=40,
             fontweight="bold", alpha=a)
    fig.text(.5, .3, SITE, ha="center", va="center", color=WARM, fontsize=28, alpha=a)


def ride_video(args):
    db = args.db or os.environ.get("PARKS_DB") or os.path.join(ROOT, "data", "parks.db")
    day, rows = ride_day(db, args.park, args.ride, args.day)
    park = load_config().get(args.park, {}).get("label", args.park)
    waits = [w if o else 0 for _, o, w in rows]
    worst = max(waits)
    peak_i = waits.index(worst)
    peak_t = rows[peak_i][0]
    n = len(rows)
    d = date.fromisoformat(day)
    date_txt = d.strftime("%A %-d %b %Y")
    hook = args.hook or f"This queue hit {worst} minutes."
    sub = args.sub or ""
    ride_txt = "\n".join(textwrap.wrap(args.ride, 24))

    # Timeline in seconds
    T_HOOK, T_GROW, T_PEAK, T_END = 2.5, 11.0, 4.0, 4.0
    total = T_HOOK + T_GROW + T_PEAK + T_END

    def draw(fig, t):
        if t >= total - T_END:
            end_card(fig, ease((t - (total - T_END)) / .6))
            return
        header(fig)
        a_hook = ease(t / .5)
        fig.text(.5, .875, hook, ha="center", va="center", color=INK, fontsize=56 if len(hook) <= 28 else 46, fontweight="bold",
                 alpha=a_hook)
        if sub:
            fig.text(.5, .825, sub, ha="center", va="center", color=WARM, fontsize=44, fontweight="bold",
                     alpha=ease((t - .7) / .5))
        fig.text(.5, .765, ride_txt, ha="center", va="center", color=INK, fontsize=42, linespacing=1.15,
                 alpha=ease((t - 1.0) / .5))
        fig.text(.5, .725, f"{park}  ·  {date_txt}", ha="center", va="center", color=MUTE, fontsize=26,
                 alpha=ease((t - 1.2) / .5))

        # How many bars are showing
        g = (t - T_HOOK) / T_GROW
        shown = n * min(g, 1) if g > 0 else 0
        k = min(int(shown), n - 1) if shown > 0 else -1
        in_peak = t >= T_HOOK + T_GROW

        # Big counter
        if k >= 0:
            i_show = peak_i if in_peak else k
            tm, op, w = rows[i_show]
            col = band(w, worst) if op else OFF
            fig.text(.5, .645, f"{w}" if op else "—", ha="center", va="center", color=col, fontsize=150,
                     fontweight="bold")
            fig.text(.5, .585, ("minutes  ·  " if op else "temporary delay  ·  ") + tm, ha="center",
                     va="center", color=MUTE, fontsize=32)

        ax = fig.add_axes([.09, .27, .82, .27], facecolor=BG)
        top = max(worst * 1.18, 10)
        ax.set_xlim(-.7, n - .3)
        ax.set_ylim(0, top)
        for s in ax.spines.values():
            s.set_visible(False)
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
        ax.set_ylabel("minutes", color=MUTE, fontsize=20)
        for i in range(k + 1):
            _, op, w = rows[i]
            frac = min(max(shown - i, 0), 1) if not in_peak else 1
            if op:
                c = "#3a3558" if in_peak and i != peak_i else band(w, worst)
                ax.bar(i, w * ease(frac), width=.8, color=c)
            else:
                ax.bar(i, top * .04, width=.8, color=OFF)
        if in_peak:
            p = ease((t - T_HOOK - T_GROW) / .5)
            ax.annotate(f"Peak {worst} min\nat {peak_t}", xy=(peak_i, worst), xytext=(peak_i, worst + top * .02),
                        ha="center", va="bottom", color=INK, fontsize=30, fontweight="bold", alpha=p)
        fig.text(.5, .215, "Posted wait every 15 minutes", ha="center", va="center", color=MUTE, fontsize=22)

    v = Video(args.out)
    for f in range(int(total * FPS)):
        v.frame(draw, f / FPS)
    v.close()

    tags = args.tags or "#ThemePark #QueueTimes #Shorts"
    with open(os.path.splitext(args.out)[0] + ".txt", "w") as f:
        f.write(f"TITLE\n{hook} {sub}".strip() + f" | {args.ride}\n\n"
                f"CAPTION\n{args.ride} at {park} hit a {worst}-minute posted wait at {peak_t} on {date_txt}. "
                f"Would you wait that long?\nLive queue times for 100+ theme parks: {SITE}\n\n"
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
    r.add_argument("--sub", help="second line under the hook")
    r.add_argument("--tags", help="hashtags for the caption file")
    r.add_argument("--db", help="path to parks.db")
    r.add_argument("--out", required=True, help="output .mp4 path")
    args = ap.parse_args()
    ride_video(args)


if __name__ == "__main__":
    main()
