#!/usr/bin/env python3
"""Nightly reels (run by .github/workflows/shorts.yml): "top 5 to visit tomorrow", and a timeline of one UK park's day.

  python reels.py make --out reels       build tomorrow's ranking and render one reel per country,
                                         then the timeline reel (timeline_reel.py) for the park whose turn it is
  python reels.py publish --out reels    save them to the "reels" release for the YouTube upload job

The home page only ranks tomorrow once every park in a country has opened, so `make` rebuilds the site's pages
locally (never committed) with the clock moved to late evening, then reads that ranking. Countries come from the
COUNTRIES environment variable (comma separated, default "United Kingdom"). The day is DAY (YYYY-MM-DD) or
tomorrow in UK time. No videos on the evenings of 25 and 26 December, or when a country's parks are all closed the
next day (Daz, 22 Dec): see open_parks(). youtube_upload.py keeps to the same two dates.

Handover to youtube.yml (agreed 22 Dec): release tag "reels", assets "<id>.mp4" then "<id>.json" (uploaded last;
{title, description, tags, date}). youtube.yml adds "<id>.youtube.json" once uploaded. Old reels are deleted a
week after their date; upload markers only once their date has passed.
"""
import argparse
import glob
import json
import os
import re
import subprocess
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.abspath(__file__))
TAG = "reels"
KEEP_DAYS = 7
SHORT = {"United Kingdom": "uk", "United States": "usa"}
NO_VIDEO_EVENINGS = {(12, 25), (12, 26)}  # (month, day)


def reel_id(country, day):
    return f"{SHORT.get(country) or re.sub(r'[^a-z0-9]+', '-', country.lower()).strip('-')}-top5-{day.isoformat()}"


def uk_today():
    return datetime.now(ZoneInfo("Europe/London")).date()


def build_pages_for(day):
    """Rebuild docs/ with each park's clock moved so the home page ranks `day` (late tonight ranks tomorrow,
    just after midnight ranks today)."""
    sys.path.insert(0, ROOT)
    import build
    real = build.park_now

    def shifted(slug, tz=None):
        now = real(slug, tz)
        if (day - now.date()).days == 1:
            return now.replace(hour=23, minute=30)
        if (day - now.date()).days == 0:
            return now.replace(hour=0, minute=30)
        return now
    build.park_now = shifted
    build.main()


def open_parks(country, day):
    """The country's parks that may have a video about `day`, which is made the evening before. None on 25 and 26 December.
    Only published opening hours count: the site estimates hours for parks that publish none, even on Christmas Day."""
    evening = day - timedelta(days=1)
    if (evening.month, evening.day) in NO_VIDEO_EVENINGS:
        return []
    sys.path.insert(0, ROOT)
    import build
    import shorts
    hours = build.advertised_hours()
    return [s for s, p in shorts.load_config().items()
            if (p.get("country") or "United Kingdom") == country and (s, day.isoformat()) in hours]


def make(out):
    day = date.fromisoformat(os.environ["DAY"]) if os.environ.get("DAY") else uk_today() + timedelta(days=1)
    countries = [c.strip() for c in os.environ.get("COUNTRIES", "United Kingdom").split(",") if c.strip()]
    os.makedirs(out, exist_ok=True)
    for c in [c for c in countries if not open_parks(c, day)]:
        print(f"::notice::No videos for {c} about {day}: 25 or 26 December, or no park says it's open that day")
        countries.remove(c)
    if not countries:
        return
    build_pages_for(day)
    made = 0
    for country in countries:
        rid = reel_id(country, day)
        r = subprocess.run([sys.executable, os.path.join(ROOT, "shorts.py"), "countdown", "--country", country,
                            "--day", day.isoformat(), "--out", os.path.join(out, rid + ".mp4")])
        if r.returncode == 0 and os.path.exists(os.path.join(out, rid + ".json")):
            made += 1
        else:
            print(f"::notice::No reel for {country} on {day} (all parks closed, or no forecast yet)")
    if "United Kingdom" not in countries:
        return
    try:  # a problem here must never hold back the top 5
        made += make_timeline(out, day)
    except Exception as e:
        print(f"::warning::No timeline reel: {e!r}")
    print(f"Made {made} reel(s) for {day}")


def make_timeline(out, day):
    """One UK park a day, taking turns (Daz, 22 Dec): the park with the longest wait since its last timeline reel, going by
    the files on the "reels" release (kept for a week). Parks that haven't had one go first, most ride photos first.
    Parks still open are passed over while another has closed: the last hours' queues can still move tomorrow's plan, and the
    video must match the site (Daz, 22 Dec: Chessington's was made at 6pm, an hour before closing, and ended up 10 min out)."""
    import shorts
    import timeline_reel
    cfg = shorts.load_config()
    uk = open_parks("United Kingdom", day)
    frozen = shorts.frozen_parks(uk, cfg)
    ready = {}
    for slug in uk:
        try:
            plan = None if slug in frozen else timeline_reel.load(slug, day)
        except Exception as e:
            print(f"Timeline: skipping {slug}: {e!r}")
            continue
        if plan:
            ready[slug] = sum(1 for p in plan["plan"] if p["photo"])
    if not ready:
        print(f"::notice::No timeline reel on {day}: no UK park has a plan for that day")
        return 0
    repo = os.environ.get("GITHUB_REPOSITORY", "dazalton-cpu/park-dashboards")
    r = gh("api", f"repos/{repo}/releases/tags/{TAG}", "--jq", ".assets[].name", check=False)
    slug = next_park(ready, r.stdout.split() if r.returncode == 0 else [], day, still_open(ready))
    print(f"Timeline: {slug} (of {', '.join(ready)})")
    base = os.path.join(out, f"uk-timeline-{slug}-{day.isoformat()}")
    subprocess.run([sys.executable, os.path.join(ROOT, "timeline_reel.py"), "--park", slug, "--day", day.isoformat(),
                    "--out", base + ".mp4"], check=True)
    return int(os.path.exists(base + ".json"))


def still_open(slugs):
    """The parks whose published closing time today hasn't passed yet."""
    import build
    hours = build.advertised_hours()
    now = datetime.now(ZoneInfo("Europe/London"))
    closing = {s: hours[(s, now.date().isoformat())][4] for s in slugs if (s, now.date().isoformat()) in hours}
    return {s for s, t in closing.items() if (t if t.tzinfo else t.replace(tzinfo=now.tzinfo)) > now}


def next_park(ready, names, day, busy=()):
    """ready = {slug: number of ride photos}; names = files on the release; busy = parks still open now, which only get a
    turn when no other park is ready. A rerun for the same day keeps its park."""
    last = {}
    for n in names:
        m = re.match(r"uk-timeline-(.+)-(\d{4}-\d\d-\d\d)\.", n)
        if m:
            last[m.group(1)] = max(last.get(m.group(1), ""), m.group(2))
    again = [s for s in ready if last.get(s) == day.isoformat()]
    return again[0] if again else min(ready, key=lambda s: (s in busy, last.get(s, ""), -ready[s]))


def gh(*args, check=True):
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=check)


def publish(out):
    repo = os.environ.get("GITHUB_REPOSITORY", "dazalton-cpu/park-dashboards")
    if gh("release", "view", TAG, "-R", repo, check=False).returncode != 0:
        gh("release", "create", TAG, "-R", repo, "--title", "Reels",
           "--notes", "Nightly reels (made by shorts.yml, uploaded to YouTube as private by youtube.yml).")
    for js in sorted(glob.glob(os.path.join(out, "*.json"))):
        mp4 = js[:-5] + ".mp4"
        if not os.path.exists(mp4):
            continue
        gh("release", "upload", TAG, mp4, "-R", repo, "--clobber")
        gh("release", "upload", TAG, js, "-R", repo, "--clobber")  # last: tells youtube.yml the reel is complete
        print("Saved", os.path.basename(mp4))
    # tidy up: videos a week after their date, upload markers once their date has passed
    names = json.loads(gh("release", "view", TAG, "-R", repo, "--json", "assets").stdout)["assets"]
    today = uk_today()
    for a in names:
        m = re.search(r"(\d{4}-\d\d-\d\d)", a["name"])
        if not m:
            continue
        age = (today - date.fromisoformat(m.group(1))).days
        if age > KEEP_DAYS:  # also covers the "<id>.youtube.json" markers, which are only kept until then
            gh("release", "delete-asset", TAG, a["name"], "-R", repo, "-y", check=False)
            print("Deleted old", a["name"])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=["make", "publish"])
    ap.add_argument("--out", default="reels")
    a = ap.parse_args()
    make(a.out) if a.step == "make" else publish(a.out)


if __name__ == "__main__":
    main()
