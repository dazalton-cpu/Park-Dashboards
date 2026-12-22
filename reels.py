#!/usr/bin/env python3
"""Nightly "top 5 to visit tomorrow" reels (run by .github/workflows/shorts.yml).

  python reels.py make --out reels       build tomorrow's ranking and render one reel per country
  python reels.py publish --out reels    save them to the "reels" release for the YouTube upload job

The home page only ranks tomorrow once every park in a country has opened, so `make` rebuilds the site's pages
locally (never committed) with the clock moved to late evening, then reads that ranking. Countries come from the
COUNTRIES environment variable (comma separated, default "United Kingdom"). The day is DAY (YYYY-MM-DD) or
tomorrow in UK time. A country whose parks are all closed that day (Christmas Day, say) gets no reel.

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


def make(out):
    day = date.fromisoformat(os.environ["DAY"]) if os.environ.get("DAY") else uk_today() + timedelta(days=1)
    countries = [c.strip() for c in os.environ.get("COUNTRIES", "United Kingdom").split(",") if c.strip()]
    os.makedirs(out, exist_ok=True)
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
    print(f"Made {made} reel(s) for {day}")


def gh(*args, check=True):
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=check)


def publish(out):
    repo = os.environ.get("GITHUB_REPOSITORY", "dazalton-cpu/park-dashboards")
    if gh("release", "view", TAG, "-R", repo, check=False).returncode != 0:
        gh("release", "create", TAG, "-R", repo, "--title", "Reels",
           "--notes", "Nightly top 5 reels (made by shorts.yml, uploaded to YouTube as private by youtube.yml).")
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
