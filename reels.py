#!/usr/bin/env python3
"""The two daily reels, UK only for now (Daz's timetable, 22 Dec): the best parks to visit tomorrow, public at 5:30pm, and
a timeline of one of those parks' day (timeline_reel.py), public at 7am that day.

  python reels.py make --out reels       the best parks to visit tomorrow, one reel per country (shorts.yml, from 4:30pm UK)
  python reels.py timeline --out reels   tomorrow's timeline reel (timeline.yml, in the evening)
  python reels.py due                    prints "timeline" once it's time to make that one (collect.yml asks every run)
  python reels.py publish --out reels    save what was made to the "reels" release for the YouTube upload job

The home page only ranks tomorrow once every park in a country has opened, so the reels rebuild the site's pages
locally (never committed) with the clock moved to late evening, then read those. Countries come from the
COUNTRIES environment variable (comma separated, default "United Kingdom"). The day is DAY (YYYY-MM-DD) or
tomorrow in UK time. No videos on the evening of 25 December, or when a country's parks are all closed the
next day (Daz, 22 Dec): see open_parks(). youtube_upload.py keeps to the same two dates.

Handover to youtube.yml (agreed 22 Dec): release tag "reels", assets "<id>.mp4" then "<id>.json" (uploaded last;
{title, description, tags, date}). youtube.yml adds "<id>.youtube.json" once uploaded. Old reels are deleted a
week after their date; upload markers only once their date has passed.
"""
import argparse
import glob
import json
import os
import random
import re
import subprocess
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.abspath(__file__))
TAG = "reels"
KEEP_DAYS = 7
SHORT = {"United Kingdom": "uk", "United States": "usa"}
NO_VIDEO_EVENINGS = {(12, 25)}  # (month, day)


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
    """The country's parks that may have a video about `day`, which is made the evening before. None on 25 December.
    Only published opening hours count: the site estimates hours for parks that publish none, even on Christmas Day."""
    evening = day - timedelta(days=1)
    if (evening.month, evening.day) in NO_VIDEO_EVENINGS:
        return []
    sys.path.insert(0, ROOT)
    import build
    hours = build.advertised_hours()
    with open(os.path.join(ROOT, "config.json"), encoding="utf-8") as f:
        parks = {p["slug"]: p for p in json.load(f)["parks"]}
    return [s for s, p in parks.items()
            if (p.get("country") or "United Kingdom") == country and (s, day.isoformat()) in hours]


def reel_day():
    return date.fromisoformat(os.environ["DAY"]) if os.environ.get("DAY") else uk_today() + timedelta(days=1)


def make(out):
    day = reel_day()
    countries = [c.strip() for c in os.environ.get("COUNTRIES", "United Kingdom").split(",") if c.strip()]
    os.makedirs(out, exist_ok=True)
    for c in [c for c in countries if not open_parks(c, day)]:
        print(f"::notice::No videos for {c} about {day}: 25 December, or no park says it's open that day")
        countries.remove(c)
    if not countries:
        return
    build_pages_for(day)
    made = 0
    for country in countries:
        rid = reel_id(country, day)
        cmd = [sys.executable, os.path.join(ROOT, "shorts.py"), "countdown", "--country", country,
               "--day", day.isoformat(), "--out", os.path.join(out, rid + ".mp4")]
        with_her = os.environ.get("PRESENTER") == "true"  # the AI presenter (presenter.py)
        r = subprocess.run(cmd + (["--presenter"] if with_her else []))
        if r.returncode and with_her:  # never lose the day's reel because of her
            print("::warning::The reel with the presenter failed, so making it without her")
            r = subprocess.run(cmd)
        if r.returncode == 0 and os.path.exists(os.path.join(out, rid + ".json")):
            made += 1
        else:
            print(f"::notice::No reel for {country} on {day} (all parks closed, or no forecast yet)")
    print(f"Made {made} reel(s) for {day}")


def make_timeline(out):
    """One UK park a day, picked at random from the evening's best parks reel (Daz, 22 Dec). It's made once the parks have
    closed: the last hours' queues can still move tomorrow's plan, and the video must match the site (Daz, 22 Dec: one made
    an hour before closing ended up 10 min out)."""
    day = reel_day()
    parks = open_parks("United Kingdom", day)
    if not parks:
        print(f"::notice::No timeline reel about {day}: 25 December, or no park says it's open that day")
        return
    os.makedirs(out, exist_ok=True)
    build_pages_for(day)
    import shorts
    import timeline_reel
    cfg = shorts.load_config()
    frozen = shorts.frozen_parks(parks, cfg)
    ready = []
    for slug in parks:
        try:
            if slug not in frozen and timeline_reel.load(slug, day):
                ready.append(slug)
        except Exception as e:
            print(f"Timeline: skipping {slug}: {e!r}")
    if not ready:
        print(f"::notice::No timeline reel about {day}: no UK park has a plan for that day")
        return
    names = release_files()
    top = best_parks(names, day)
    best = [s for s in ready if cfg[s]["label"] in top]
    slug = pick_park(best, ready, names, day, still_open(ready))
    if not slug:
        print(f"::notice::No timeline reel about {day}: the only park with a plan had the last one")
        return
    print(f"Timeline: {slug} (from {', '.join(best) or 'all open parks: ' + ', '.join(ready)})")
    base = os.path.join(out, f"uk-timeline-{slug}-{day.isoformat()}")
    cmd = [sys.executable, os.path.join(ROOT, "timeline_reel.py"), "--park", slug, "--day", day.isoformat(), "--out", base + ".mp4"]
    if os.environ.get("PRESENTER") == "true":  # the AI presenter (presenter.py)
        if subprocess.run(cmd + ["--presenter"]).returncode == 0:
            return
        print("::warning::The reel with the presenter failed, so making it without her")
    subprocess.run(cmd, check=True)


def pick_park(best, ready, names, day, busy=()):
    """best = parks in that evening's best parks reel with a plan for the day; ready = every park with one, used if that reel
    is missing; names = files on the release; busy = parks still open now, passed over when another has closed. A rerun for
    the same day keeps its park, and picks the same one again if nothing was saved. Never the park of the last timeline reel
    (Daz, 22 Dec: not the same park twice in a row), so None if there's no other."""
    again = [s for s in ready if f"uk-timeline-{s}-{day.isoformat()}.json" in names]
    if again:
        return again[0]
    last = last_timeline(names, day)
    pool = [s for s in best if s != last] or [s for s in ready if s != last]
    pool = sorted([s for s in pool if s not in busy] or pool)
    return random.Random(day.isoformat()).choice(pool) if pool else None


def last_timeline(names, day=date.max):
    """The park of the last timeline reel about a day before `day`, going by the files on the release."""
    made = [(m.group(2), m.group(1)) for m in (re.fullmatch(r"uk-timeline-(.+)-(\d{4}-\d\d-\d\d)\.json", n) for n in names) if m]
    return max((x for x in made if x[0] < day.isoformat()), default=(None, None))[1]


def best_parks(names, day):
    """The park names in the UK's best parks reel about `day`, or none if it isn't on the release."""
    name = reel_id("United Kingdom", day) + ".json"
    if name not in names:
        return []
    r = gh("api", "-H", "Accept: application/octet-stream", names[name], check=False)
    try:
        return json.loads(r.stdout)["parks"]
    except (ValueError, KeyError):
        return []


def release_files():
    """{file name: API address} of everything on the "reels" release."""
    repo = os.environ.get("GITHUB_REPOSITORY", "dazalton-cpu/park-dashboards")
    r = gh("api", f"repos/{repo}/releases/tags/{TAG}", "--jq", '.assets[] | .name + " " + .url', check=False)
    return dict(x.split(" ", 1) for x in r.stdout.splitlines()) if r.returncode == 0 else {}


def still_open(slugs, after=0):
    """The parks whose published closing time today, plus `after` minutes, hasn't passed yet."""
    import build
    hours = build.advertised_hours()
    now = datetime.now(ZoneInfo("Europe/London"))
    closing = {s: hours[(s, now.date().isoformat())][4] for s in slugs if (s, now.date().isoformat()) in hours}
    return {s for s, t in closing.items() if (t if t.tzinfo else t.replace(tzinfo=now.tzinfo)) + timedelta(minutes=after) > now}


def timeline_due():
    """Is it time to make tomorrow's timeline reel? Once every UK park that's open tomorrow has been closed for 20 minutes
    today and the best parks reel is saved. By 10:30pm at the latest, and without that reel from 8pm. Never twice."""
    now, day = datetime.now(ZoneInfo("Europe/London")), uk_today() + timedelta(days=1)
    parks = open_parks("United Kingdom", day)
    if not parks or now.hour < 16 or (still_open(parks, 20) and (now.hour, now.minute) < (22, 30)):
        return False
    names = release_files()
    if any(n.startswith("uk-timeline-") and n.endswith(f"-{day.isoformat()}.json") for n in names):
        return False
    return now.hour >= 20 or reel_id("United Kingdom", day) + ".json" in names


def gh(*args, check=True):
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=check)


def publish(out):
    repo = os.environ.get("GITHUB_REPOSITORY", "dazalton-cpu/park-dashboards")
    if gh("release", "view", TAG, "-R", repo, check=False).returncode != 0:
        gh("release", "create", TAG, "-R", repo, "--title", "Reels",
           "--notes", "Daily reels (made by shorts.yml and timeline.yml, uploaded to YouTube as private by youtube.yml).")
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
    timelines = [a["name"] for a in names if re.fullmatch(r"uk-timeline-.+-\d{4}-\d\d-\d\d\.json", a["name"])]
    keep = max(timelines, key=lambda n: n[-15:], default=None)  # so the next one can be a different park, however long the gap
    for a in names:
        m = re.search(r"(\d{4}-\d\d-\d\d)", a["name"])
        if not m or a["name"] == keep:
            continue
        age = (today - date.fromisoformat(m.group(1))).days
        if age > KEEP_DAYS:  # also covers the "<id>.youtube.json" markers, which are only kept until then
            gh("release", "delete-asset", TAG, a["name"], "-R", repo, "-y", check=False)
            print("Deleted old", a["name"])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=["make", "timeline", "due", "publish"])
    ap.add_argument("--out", default="reels")
    a = ap.parse_args()
    if a.step == "due":
        print("timeline" if timeline_due() else "nothing")
    else:
        {"make": make, "timeline": make_timeline, "publish": publish}[a.step](a.out)


if __name__ == "__main__":
    main()
