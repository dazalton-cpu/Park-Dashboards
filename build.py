#!/usr/bin/env python3
"""Build the static, day-stamped dashboard site into docs/ from the CSVs in data/.

  docs/index.html                 latest day + last-14-days summary per park
  docs/days/YYYY-MM-DD.html       one dashboard per day
  docs/data/daily_summary.csv     one row per park per day (handy for video scripts)
"""
import urllib.parse
import csv
import db  # the collected readings (data/parks.db)
import glob
import html
import json
import math
from zoneinfo import ZoneInfo
import os
import re
import shutil
import time
import statistics
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
OUT = os.path.join(ROOT, "docs")
CHART_JS = "https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.js"


NON_RIDE_WORDS = re.compile(
    r"\b(shop|store|boutique|emporium|gifts?|kitchen|caf[eé]|coffee|diner|restaurant|bar|grill|pizz\w*|burgers?|"
    r"fish and chips|churros|doughnuts?|popcorn|treats|snacks?|sweets|ice cream|food|eatery|bakery|deli|pub|tavern|"
    r"hot chocolate|bites|hut|kiosk|starbucks|staff room)\b", re.I)
# Grottos, shuttles, photo spots, meet-and-greets and shows stay in even when Queue-Times lists them without a land
KEEP_WORDS = re.compile(r"\b(grotto|santa|shuttle|bus|train|railway|meet|greet|show|photo|ride|coaster|experience)\b", re.I)


def is_ride(park_has_lands, name, land, overrides):
    """Keep rides, shows, attractions and services such as grottos and shuttles; drop shops and food outlets.

    Queue-Times puts rides inside a land and lists shops and restaurants without one, so for parks
    that use lands an entry with no land is treated as a shop or restaurant. Names are also checked
    for words such as shop, kitchen or diner. config.json "attraction_overrides" can force either way:
    {"park-slug": {"include": ["Ride name"], "exclude": ["Shop name"]}}.
    """
    o = overrides or {}
    kind = o.get("_types", {}).get(norm(name))
    if kind == "RESTAURANT":
        return False
    if kind in ("ATTRACTION", "SHOW") and name.lower() not in o.get("exclude", set()):
        return True
    if name.lower() in o.get("include", set()):
        return True
    if name.lower() in o.get("exclude", set()):
        return False
    if NON_RIDE_WORDS.search(name):
        return False
    if park_has_lands and not land:
        return bool(KEEP_WORDS.search(name))
    return True


def load_config():
    with open(os.path.join(ROOT, "config.json"), encoding="utf-8") as f:
        return json.load(f)


def park_info():
    try:
        with open(os.path.join(DATA, "cache", "parks_resolved.json"), encoding="utf-8") as f:
            return {p["slug"]: p for p in json.load(f).get("parks", [])}
    except (OSError, ValueError):
        return {}


def park_labels():
    return {slug: p["label"] for slug, p in park_info().items()}


def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def fnum(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def norm(name):
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


_TPW = None


def tpw():
    """ThemeParks.wiki data saved by collect.py: ride catalogue, live status and schedules, per park."""
    global _TPW
    if _TPW is None:
        try:
            with open(os.path.join(DATA, "cache", "themeparks_wiki.json"), encoding="utf-8") as f:
                _TPW = json.load(f)
        except (OSError, ValueError):
            _TPW = {}
        add_hand_hours(_TPW, load_config())
    return _TPW


HAND_HOURS = {}  # slug -> last date entered by hand
SHUT_TO = {}  # slug -> last day of the closed season entered by hand
REOPENS = {}  # slug -> announced first day of the next season, for those
PATCHY = set()  # attractions whose feed lists only some of their opening days


def add_hand_hours(cache, cfg):
    """Opening days and closed seasons from config "opening_hours", "closed_season" and "patchy_hours" (Daz, 24 Dec: Flamingo Land
    showed as open on Christmas Day; check them all). Used only while the feed publishes no hours, except that for "patchy_hours"
    attractions they fill in the days the feed leaves out. See opening_hours_note in config.json for what days left out mean."""
    tz = {p["slug"]: p.get("tz") or "Europe/London" for p in cfg.get("parks", [])}
    PATCHY.update(cfg.get("patchy_hours") or [])
    fed = {slug: {x["date"] for x in e.get("schedule", []) if x.get("type") == "OPERATING"} for slug, e in cache.items()}
    for slug, by_day in (cfg.get("opening_hours") or {}).items():
        have = fed.get(slug) or set()
        if not by_day or (have and slug not in PATCHY):
            continue  # the feed has started publishing hours: those win

        def at(d, t, after=""):  # a closing time at or before the opening time is after midnight
            day = date.fromisoformat(d) + timedelta(days=int(bool(after) and t <= after))
            return datetime.fromisoformat(f"{day}T{t}").replace(tzinfo=ZoneInfo(tz[slug])).isoformat()
        e = cache.setdefault(slug, {})
        e["schedule"] = e.get("schedule", []) + [{"date": d, "type": "OPERATING", "open": at(d, o), "close": at(d, c, o)}
                                                 for d, (o, c) in sorted(by_day.items()) if d not in have]
        if not have:
            HAND_HOURS[slug] = max(by_day)
    for slug, x in (cfg.get("closed_season") or {}).items():
        if fed.get(slug):
            continue
        if x.get("reopens"):
            REOPENS[slug] = x["reopens"]
            SHUT_TO[slug] = (date.fromisoformat(x["reopens"]) - timedelta(days=1)).isoformat()
        else:
            SHUT_TO[slug] = x["closed_to"]


def published(slug):
    """What is known about an attraction's opening days: ({date: its hours}, the last date known about, "" if nothing is)."""
    sched = {x["date"]: x for x in tpw().get(slug, {}).get("schedule", []) if x.get("type") == "OPERATING"}
    return sched, max([*sched, SHUT_TO.get(slug, "")])


def day_known(slug, d):
    """"open", "closed" or "tbc" (not announced) for a date, or None if the attraction publishes nothing about its days."""
    d = d if isinstance(d, str) else d.isoformat()
    sched, last = published(slug)
    if d in sched:
        return "open"
    if last:
        return "closed" if d <= last and slug not in PATCHY else "tbc"
    return "tbc" if likely_shut(date.fromisoformat(d)) else None


def likely_shut(d):
    """Christmas Day: an attraction that publishes no opening hours can't be assumed open, however recently its rides ran."""
    return d.isoformat()[5:] == "12-25"


_HOURS = None


def advertised_hours():
    """{(park, date): (open_hhmm, close_hhmm, hours)} from data/hours.csv plus the cached future schedule."""
    global _HOURS
    if _HOURS is None:
        _HOURS = {}
        rows = db.hours_rows()
        for slug, e in tpw().items():
            rows += [{"park": slug, **x} for x in e.get("schedule", []) if x.get("type") == "OPERATING"]
        for r in rows:
            try:
                o, c = datetime.fromisoformat(r["open"]), datetime.fromisoformat(r["close"])
            except (KeyError, ValueError):
                continue
            _HOURS[(r["park"], r["date"])] = (o.strftime("%H:%M"), c.strftime("%H:%M"), round((c - o).total_seconds() / 3600, 2), o, c)
    return _HOURS


def park_now(slug, tz=None):
    """Now in the park's own time: its configured zone, else the UTC offset its published schedule uses."""
    from zoneinfo import ZoneInfo
    if tz:
        try:
            return datetime.now(ZoneInfo(tz))
        except Exception:
            pass
    for x in tpw().get(slug, {}).get("schedule", []):
        try:
            return datetime.now(datetime.fromisoformat(x["open"]).tzinfo)
        except Exception:
            continue
    return datetime.now(ZoneInfo("Europe/London"))


def park_schedule_status(slug, tz):
    """What the park advertises for today, in the park's own time zone."""
    from zoneinfo import ZoneInfo
    by_day, last = published(slug)
    sched = list(by_day.values())
    if not last:
        return {"known": False}
    now = park_now(slug, tz)
    today = now.date().isoformat()
    by_hand = max(HAND_HOURS.get(slug, ""), SHUT_TO.get(slug, ""))
    if by_hand and today > by_hand:
        return {"known": False}  # the days entered by hand have run out: go by the live feed again
    if slug in PATCHY and today not in by_day:
        return {"known": False}  # its feed leaves days out, so a missing day doesn't mean it's shut
    todays = [x for x in sched if x["date"] == today]
    nxt = next((x for x in sorted(sched, key=lambda x: x["open"]) if datetime.fromisoformat(x["open"]) > now), None)
    out = {"known": True, "next": None}
    if nxt:
        nd = date.fromisoformat(nxt["date"])
        out["next"] = (("today" if nxt["date"] == today else "tomorrow" if (nd - now.date()).days == 1 else nd.strftime("%a %-d %b"))
                       + " at " + datetime.fromisoformat(nxt["open"]).strftime("%H:%M"))
    elif REOPENS.get(slug, "") > today:
        out["next"] = date.fromisoformat(REOPENS[slug]).strftime("%a %-d %b %Y")
    if not todays:
        out["state"], out["hours"] = "closed_today", None
        return out
    o, c = datetime.fromisoformat(todays[0]["open"]), datetime.fromisoformat(todays[0]["close"])
    out["hours"] = f'{o.strftime("%H:%M")}–{c.strftime("%H:%M")}'
    out["state"] = "before" if now < o else "after" if now > c else "open"
    return out


def despike(samples, ts_sorted):
    """Feeds sometimes post a silly queue for a reading or two (e.g. Manta 30, 601, 5 min). Long queues are fine (3-4 hours
    happen), but a jump that drops straight back isn't real (Daz). A run of up to 2 readings, each at least 60 min above and
    more than 3x both the previous reading and the next valid reading, is replaced by the average of those two. At the start
    or end of the day, with only one neighbour, it has to be 150+ min to count."""
    by = defaultdict(list)
    for t in ts_sorted:
        for r in samples[t]:
            by[(r["ride_id"], r["ride"])].append(r)
    for obs in by.values():
        w = [int(r["wait_minutes"]) if r["is_open"] == "1" else None for r in obs]
        i = 0
        while i < len(w):
            v = w[i]
            if not v or v < 60:
                i += 1
                continue
            prev = next((w[k] for k in range(i - 1, -1, -1) if w[k] is not None), None)
            for run in (1, 2):
                nxt = next((w[k] for k in range(i + run, len(w)) if w[k] is not None), None)
                nb = [x for x in (prev, nxt) if x is not None]
                vals = [x for x in w[i:i + run] if x is not None]
                if (len(vals) == run and nb and (len(nb) == 2 or min(vals) >= 150)
                        and all(x >= 3 * max(max(nb), 1) and x - max(nb) >= 60 for x in vals)):
                    fix = round(sum(nb) / len(nb))
                    for k in range(i, i + run):
                        obs[k]["wait_minutes"] = str(fix)
                        w[k] = fix
                    i += run - 1
                    break
            i += 1


LOOKBACK_DAYS = 7  # a ride that ran on any of the park's last 7 open days is expected to be running


def stale_days(all_metrics):
    """{(park, day)} where the feed can't be believed, so no availability is worked out: the attraction publishes no hours
    and its rides are still "running" in the small hours, day and night (22 Dec: six attractions, some shut for winter).
    The days either side count too, because the feed was already stuck before midnight."""
    hours, out = advertised_hours(), set()
    for d, parks in all_metrics.items():
        for park, m in parks.items():
            if any("02:00" <= p["t"] < "06:00" and p["open"] for p in m["timeline"]):
                for n in (-1, 0, 1):
                    k = (park, (date.fromisoformat(d) + timedelta(days=n)).isoformat())
                    if k not in hours:
                        out.add(k)
    return out


def uk_day(days):
    """The day the all-attraction pages call today: the UK date. Asia starts the next day while the UK, Europe and America
    are still on this one, so the newest day with data would be a page of one or two attractions."""
    uk = datetime.now(ZoneInfo("Europe/London")).date().isoformat()
    return next((d for d in reversed(days) if d <= uk), days[-1]) if days else None


def day_steps(day, days):
    """(day before, day after) for a dated page's buttons. The today page, with every attraction on its own local day, is the last
    stop: going forward ends there, and the next day isn't offered before the UK reaches it, even once Asia has started it (Daz,
    22 Dec: at 11pm on Tuesday the Tuesday page led on to Wednesday, but the today page didn't)."""
    uk = datetime.now(ZoneInfo("Europe/London")).date().isoformat()
    past = [d for d in days if d < uk]
    if day > uk:  # only reached from a link to an attraction that is a day ahead
        return "today", None
    return next((d for d in reversed(past) if d < day), None), next((d for d in past if d > day), "today")


def step_link(d, back, today, cls):
    """One of those buttons. today = the file name of the today page in that folder."""
    words = "Today" if d == "today" else nice_date(d[-10:], False) + (" forecast" if d.startswith("forecast-") else "")
    return f'<a class="{cls}" href="{today if d == "today" else d}.html">{"‹ " + words if back else words + " ›"}</a>'


def local_days(days, all_metrics):
    """Each attraction's own day (Daz, 22 Dec: when Japan moves on it's a new day, with nothing from yesterday in it).
    Returns ({park: day}, {park: day}): attractions that have opened on their own local date, and those still to open, with
    the day before. The second lot are shown as yesterday's and never counted in today's figures."""
    on, waiting = {}, {}
    for park in {p for d in days[-3:] for p in all_metrics[d]}:
        now = park_now(park, PARK_TZ.get(park))
        today, yday = now.date().isoformat(), (now.date() - timedelta(days=1)).isoformat()
        got = lambda d: (all_metrics.get(d) or {}).get(park)
        adv, m = advertised_hours().get((park, today)), got(today)
        if m and not m["avail"].get("stale") and (not (adv and adv[3].tzinfo) or datetime.fromisoformat(m["last_ts"]) >= adv[3]):
            on[park] = today
        elif got(yday) and not got(yday)["avail"].get("stale") and (
                now < adv[3] + timedelta(minutes=45) if adv and adv[3].tzinfo else now.hour < 10):
            waiting[park] = yday
    return on, waiting


GAP_AFTER, READING_MIN = 22, 15  # minutes: collections run every 15, so a longer wait than GAP_AFTER means one was missed
THIN_SHARE = 0.5  # with less than this share of its open hours watched, an attraction's day gets no availability figure
_GAPS = None


def missed_minutes(start, end):
    """Minutes between two times when the collector itself wasn't running (27 Dec: 9:15am to 5:10pm, bar one reading). Nobody was
    looking, so that time says nothing about rides and must never count as closed."""
    global _GAPS
    if _GAPS is None:
        ts = [datetime.fromisoformat(t) for t in db.sample_times()]
        _GAPS = [(a + timedelta(minutes=READING_MIN), b) for a, b in zip(ts, ts[1:]) if (b - a).total_seconds() > GAP_AFTER * 60]
    return sum(max(0.0, (min(b, end) - max(a, start)).total_seconds() / 60) for a, b in _GAPS)


def no_figure(avail):
    """True when a day can't have an availability figure, so nothing may learn from it: a stuck feed, or too few readings."""
    return bool(avail.get("stale") or avail.get("thin"))


def classify_closures(days, all_metrics, cfg):
    """Split rides that never opened on a day into scheduled closures and unplanned all-day closures.

    Scheduled: listed in config.json "scheduled_closures", or not seen running on any of the park's
    previous LOOKBACK_DAYS open days (closed for winter, refurbishment, or out of season).
    Unplanned: ran recently but stayed shut all day. These count against availability like a breakdown.
    """
    manual = {slug: {n.lower() for n in names} for slug, names in cfg.get("scheduled_closures", {}).items()}
    history = defaultdict(list)  # park -> [set of rides that ran] for previous open days
    stale = stale_days(all_metrics)
    for d in days:
        for park, m in all_metrics[d].items():
            prev = history[park][-LOOKBACK_DAYS:]
            recent = set().union(*prev) if prev else set()
            known = manual.get(park, set())
            a = m["avail"]
            sched, unpl = [], []
            for r in m["never"]:
                key = (r["ride"], r["land"])
                if r["ride"].lower() in known or key not in recent:
                    sched.append(r)
                else:
                    unpl.append(r)
            # ThemeParks.wiki: refurbishments, and catalogue rides missing from Queue-Times today
            e = tpw().get(park, {})
            live = {norm(k): v for k, v in e.get("live", {}).items()}
            for lst in (sched, unpl):
                for r in lst:
                    r["why"] = "Refurbishment" if live.get(norm(r["ride"])) == "REFURBISHMENT" else "Not operating today"
            # the official feed says DOWN right now: that's a breakdown, not a seasonal closure
            fresh = d == date.today().isoformat() and e.get("live_ts") and \
                (datetime.now(timezone.utc) - datetime.fromisoformat(e["live_ts"])).total_seconds() < 40 * 60
            if fresh:
                down_now = [r for r in sched if live.get(norm(r["ride"])) == "DOWN"]
                sched = [r for r in sched if live.get(norm(r["ride"])) != "DOWN"]
                for r in down_now:
                    r["why"] = "Down (official status)"
                unpl += down_now
                for r in m["now"]:
                    if r["state"] == "open" and live.get(norm(r["ride"])) == "DOWN":
                        r["state"], r["open"] = "down", False
            refurb = [r for r in unpl if r["why"] == "Refurbishment"]
            unpl = [r for r in unpl if r["why"] != "Refurbishment"]
            sched += refurb
            seen = {norm(r["ride"]) for r in m["rides"]} | {norm(r["ride"]) for r in m["never"]}
            for c in e.get("catalogue", []):
                if c["type"] in ("ATTRACTION", "SHOW") and norm(c["name"]) not in seen:
                    seen.add(norm(c["name"]))
                    sched.append({"ride": c["name"], "land": "", "why": "Refurbishment" if live.get(norm(c["name"])) == "REFURBISHMENT"
                                  else "Not operating today", "missing": True})
            a["scheduled"], a["unplanned"] = sched, unpl
            a["history_days"] = len(prev)
            adv = advertised_hours().get((park, d))
            whole = (datetime.fromisoformat(m["last_ts"]) - datetime.fromisoformat(m["first_ts"])).total_seconds() / 60 + a["step"]
            missed = missed_minutes(datetime.fromisoformat(m["first_ts"]), datetime.fromisoformat(m["last_ts"]))
            if adv:
                # compare with advertised hours, up to the latest reading on a day still in progress
                step = a["step"]
                first_ts = datetime.fromisoformat(m["first_ts"])
                last_ts = datetime.fromisoformat(m["last_ts"])
                # if the collector itself only started after opening time, don't count that gap as lost
                # on the first day we recorded a park the collector itself may have started after opening time,
                # so don't count that gap as rides being closed
                start = max(adv[3], first_ts) if not prev else adv[3]
                end = min(adv[4], last_ts + timedelta(minutes=step))
                a["advertised"] = f"{adv[0]}–{adv[1]}"
                a["advertised_h"] = adv[2]
                # before the advertised opening nothing is owed yet (readings then are rides testing), so nothing is counted
                whole = (end - start).total_seconds() / 60
                missed = missed_minutes(start, end) if last_ts >= adv[3] else 0
                a["park_hours"] = round(max(step, whole - missed) / 60, 2) if last_ts >= adv[3] else 0.0
                a["possible_h"] = round(a["rides"] * a["park_hours"], 1)
            a["allday_h"] = round(len(unpl) * a["park_hours"], 1)
            a["possible_h"] = round(a["possible_h"] + a["allday_h"], 1)
            if adv:
                a["edge_h"] = round(max(0.0, a["possible_h"] - a["actual_h"] - a["down_h"] - a["allday_h"]), 1)
            a["pct"] = round(min(100.0, 100 * a["actual_h"] / a["possible_h"]), 1) if a["possible_h"] else None
            if (park, d) in stale:
                a["stale"] = True
                a.update(possible_h=0.0, actual_h=0.0, down_h=0.0, edge_h=0.0, allday_h=0.0, pct=None)
            elif missed > (1 - THIN_SHARE) * whole:
                # most of the day went unwatched: a few readings can't say how long rides ran, or that one never opened
                a["thin"] = True
                a["unplanned"] = unpl = []
                a.update(possible_h=0.0, actual_h=0.0, down_h=0.0, edge_h=0.0, allday_h=0.0, pct=None)
            sched_keys = {(x["ride"], x["land"]) for x in sched}
            unpl_keys = {(x["ride"], x["land"]) for x in unpl}
            for r in m["now"]:
                k = (r["ride"], r["land"])
                if k in sched_keys:
                    r["state"] = "scheduled"
                elif k in unpl_keys and r["state"] == "notyet":
                    r["state"] = "allday"
            history[park].append({(r["ride"], r["land"]) for r in m["rides"]})


def _by_hour(obs, samples):
    """Posted waits while open, grouped by local hour."""
    out = defaultdict(list)
    for t, is_open, wait in obs:
        if is_open:
            out[samples[t][0]["local_time"][:2]].append(wait)
    return out


THRILL_WORDS = re.compile(r"(coaster|mountain|hyperspace|tower of terror|drop|free ?fall|launch|loop|"
                          r"smiler|nemesis|oblivion|galactica|wicker man|stealth|colossus|swarm|saw\b|vampire|"
                          r"dragon'?s fury|mamba|kong|blue fire|silver star|wodan|taron|baron 1898|joris|"
                          r"shambhala|dragon khan|red force|untamed|helix|valhalla|icon|big one|zadra|hyperion|blitz|euro-?mir|bob run|"
                          r"supersplash|vindjammer|voltron|eurosat|pegasus|f\.l\.y|black mamba|taron|raik|maus au chocolat)", re.I)

# rides aimed at small children are family rides even when the name says "coaster" or "dragon"
KIDDIE_WORDS = re.compile(r"(duplo|junior|\bkids?\b|\bmini\b|baby|little|tots|tiny|cbeebies|peppa|bluey|octonauts|"
                          r"kiddie|children|toddler|\bjr\b|family coaster)", re.I)

# open, but not something to "queue for" as a ride recommendation
NO_PICK = re.compile(r"(grotto|santa|pap[aá] noel|reyes magos|tomtehuset|stoomtrein|meet |meet-|photo|character|playground|play area|soft play|sensory|shuttle|bus\b|monorail|station|walkthrough|walk-through|trail|hill train|railroad|railway|cable car|chairlift|chair lift|sky ?ride|gondola|tram\b|ferry|express station|ep-express|main street vehicles|omnibus)", re.I)

def keyword_thrill(name, h=None):
    return bool(THRILL_WORDS.search(name)) and not KIDDIE_WORDS.search(name) and not (h and h < 100)


def ride_info(park, cfg=None):
    """{normalised ride name: {"kind": "thrill"|"family"|"show", "lat", "lon"}} from ThemeParks.wiki and config."""
    e = tpw().get(park, {})
    det = {norm(k): v for k, v in e.get("details", {}).items()}
    pc = next((x for x in (cfg or {}).get("parks", []) if x.get("slug") == park), {})
    limit = ((cfg or {}).get("thrill_min_height_cm") or {}).get(park, 120 if pc.get("country") == "United States" else 125)
    out = {}
    for c in e.get("catalogue", []):
        k = norm(c["name"])
        if c["type"] == "SHOW":
            kind = "show"
        else:
            dd = det.get(k) or {}
            h = dd.get("min_height")
            # some parks publish the unaccompanied height (often 120 cm even for trains), so use 125 cm and skip transport
            kind = ("family" if dd.get("kind") == "TRANSPORT" else
                    "thrill" if (h and limit and h >= limit) or keyword_thrill(c["name"], h) else "family")
        out[k] = {"kind": kind, "lat": c.get("lat"), "lon": c.get("lon"),
                  "transport": c["type"] != "SHOW" and (det.get(k) or {}).get("kind") == "TRANSPORT"}
    return out


def guess_kind(name, land):
    if keyword_thrill(name) or ("thrill" in (land or "").lower() and not KIDDIE_WORDS.search(name)):
        return "thrill"
    return "family"


def ride_area(r):
    """The part of the attraction a ride is in, or "" if it isn't known."""
    return r.get("area") or (r["land"] if r["land"].strip().lower() not in GENERIC_AREAS else "")


def auto_areas(rides):
    """Parks with no published areas: cluster rides by position and name each zone after its best-known ride."""
    pts = [r for r in rides if r.get("lat") is not None]
    if len(pts) < 6:
        return
    k = max(2, min(6, round(len(pts) / 6)))
    xy = lambda r: (r["lat"], r["lon"] * 0.62)
    d2 = lambda a, b: (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2
    srt = sorted(pts, key=lambda r: r["ride"])
    cents = [xy(srt[0])]
    while len(cents) < k:  # farthest-point start, so the result is the same every run
        cents.append(xy(max(srt, key=lambda r: min(d2(xy(r), c) for c in cents))))
    for _ in range(25):
        groups = [[] for _ in cents]
        for r in srt:
            groups[min(range(len(cents)), key=lambda i: d2(xy(r), cents[i]))].append(r)
        new = [(sum(xy(r)[0] for r in g) / len(g), sum(xy(r)[1] for r in g) / len(g)) if g else cents[i] for i, g in enumerate(groups)]
        if new == cents:
            break
        cents = new
    for g in groups:
        if not g:
            continue
        cand = [r for r in g if not r.get("nopick")] or g
        star = max(cand, key=lambda r: (r.get("kind") == "thrill", r.get("pop") or 0, r.get("ravg") or 0, -len(r["ride"])))
        name = re.sub(r"\s*\(.*?\)|\s+single rider.*$", "", star["ride"], flags=re.I).replace("\u200b", "").strip()
        for r in g:
            r["area"] = f"Around {name}"


def r5(v):
    """A queue as visitors see it: posted queues come in 5-minute steps (Daz, 22 Dec). Same rounding as R5 in the browser.
    Only for showing: calculations, rankings and accuracy checks keep the exact value."""
    return int(v / 5 + 0.5 + 1e-7) * 5


def ride_queue_forecast(park, target, days, all_metrics, cfg, lookback=30, info=None):
    """The morning forecast: {ride: {hour: minutes}} for one date, using only the days before it.

    Each earlier day's hourly queues are scaled by how busy that day was expected to be compared with this one
    (weekday, school and public holidays, weather), recent days counting most.
    """
    prev = [p for p in days if p < target and park in all_metrics[p]][-lookback:]
    if not prev:
        return {}
    p_info = (info or park_info()).get(park, {})
    c = country_of(p_info)  # not config.json: some attractions have no country there
    f_d = expected_factor(date.fromisoformat(target), park, p_info, all_metrics, cfg)[0]
    effects = weather_effects(min(target, park_now(park, p_info.get("tz")).date().isoformat()), all_metrics, cfg)
    acc, names = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0])), {}
    for j, p in enumerate(prev):
        w = FC_DECAY ** (len(prev) - 1 - j)
        k = f_d / ((day_factor(date.fromisoformat(p), c, cfg)[0] or 1) * weather_factor(day_weather(all_metrics[p][park]), effects)[0])
        for r in all_metrics[p][park]["rides"]:
            names[norm(r["ride"])] = r["ride"]
            for h, v in r.get("hourly", {}).items():
                a = acc[norm(r["ride"])][h]
                a[0] += v * k * w; a[1] += w
    return {names[n]: {h: round(a[0] / a[1], 4) for h, a in byh.items() if a[1]} for n, byh in acc.items()}


# How far today's queues so far move the rest of today's forecast (Daz, 22 Dec). The two weights are minutes of forecast queue
# that count against today's evidence, so one odd reading or a quiet first hour can't swing the day. Set by replaying 20-22 Dec.
ADJ_PARK, ADJ_RIDE, ADJ_MAX = 500, 200, 2


def adjust_today(fc, park, target, all_metrics, info=None):
    """The forecast to show: today's hours still to come are scaled by how today's queues compare with the morning forecast so
    far, across the attraction and for each ride. Hours already gone, and other days, keep the morning forecast."""
    m = all_metrics.get(target, {}).get(park)
    if not m:
        return fc
    now = park_now(park, (info or park_info()).get(park, {}).get("tz"))
    if now.date().isoformat() != target:
        return fc
    known = lambda h: 5 <= int(h) < now.hour  # finished hours; before 05:00 belongs to the evening before
    so_far = defaultdict(lambda: [0.0, 0.0])
    today = {norm(r["ride"]): r.get("hourly", {}) for r in m["rides"]}
    for name, byh in fc.items():
        for h, v in today.get(norm(name), {}).items():
            if h in byh and known(h):
                so_far[name][0] += v
                so_far[name][1] += byh[h]
    if not so_far:
        return fc
    g = (sum(a for a, _ in so_far.values()) + ADJ_PARK) / (sum(f for _, f in so_far.values()) + ADJ_PARK)
    out = {}
    for name, byh in fc.items():
        a, f = so_far.get(name, (0, 0))
        k = min(ADJ_MAX, max(1 / ADJ_MAX, (a + ADJ_RIDE * g) / (f + ADJ_RIDE)))
        out[name] = {h: round(v * k, 4) if int(h) >= now.hour else v for h, v in byh.items()}
    return out


def shown_forecast(park, target, days, all_metrics, cfg):
    """The one queue forecast every page shows, exact; round it with r5 (R5 in the browser) when it's displayed."""
    return adjust_today(ride_queue_forecast(park, target, days, all_metrics, cfg), park, target, all_metrics)


def queue_forecasts(days, all_metrics, cfg):
    """Each ride's morning forecast for every recorded day, as r["fc_hourly"] and r["fc_avg"] (its average over the hours the
    ride actually ran): forecasts are only ever checked against these. r["fc_show"] is the forecast to display."""
    info = park_info()
    for d in days:
        for park, m in all_metrics[d].items():
            am = ride_queue_forecast(park, d, days, all_metrics, cfg, info=info)
            fc = {norm(n): byh for n, byh in am.items()}
            show = {norm(n): byh for n, byh in adjust_today(am, park, d, all_metrics, info).items()}
            for r in m["rides"]:
                hf = fc.get(norm(r["ride"]))
                if not hf:
                    continue
                r["fc_hourly"] = {h: round(v, 2) for h, v in hf.items()}
                r["fc_show"] = {h: round(v, 2) for h, v in show[norm(r["ride"])].items()}
                hrs_ = [h for h in r.get("hourly", {}) if h in hf] or list(hf)
                r["fc_avg"] = round(statistics.mean(hf[h] for h in hrs_), 1)


def enrich_rides(days, all_metrics, cfg):
    """Add ride type, location and typical wait by hour (from every recorded day) to each day's live list."""
    overrides = cfg.get("ride_types", {})
    profiles = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for d in days:
        for park, m in all_metrics[d].items():
            for r in m["rides"]:
                for h, v in r.get("hourly", {}).items():
                    profiles[park][norm(r["ride"])][h].append(v)
    queue_forecasts(days, all_metrics, cfg)
    ride_avgs = defaultdict(lambda: defaultdict(list))
    for d in days:
        for park, m in all_metrics[d].items():
            for r in m["rides"]:
                if r["max"] > 0:
                    ride_avgs[park][norm(r["ride"])].append(r["max"])
    pops = {}
    for d in days:
        for park, m in all_metrics[d].items():
            if park not in pops:
                pops[park] = popularity(park, days, all_metrics)
            info = ride_info(park, cfg)
            ov = {norm(n): k for k, names in overrides.get(park, {}).items() for n in names}
            today_avg = {norm(r["ride"]): r["avg"] for r in m["rides"]}
            for r in m["now"]:
                k = norm(r["ride"])
                i = info.get(k, {})
                r["kind"] = ov.get(k) or i.get("kind") or guess_kind(r["ride"], r["land"])
                r["lat"], r["lon"] = i.get("lat"), i.get("lon")
                pp = pops[park].get(r["ride"]) or (0, 0, 0, 0)
                r["pop"], r["poprank"], r["poptotal"] = pp[0], pp[1], pp[2]
                if i.get("transport") or NO_PICK.search(r["ride"]):
                    r["nopick"] = True
                prof = {h: round(statistics.mean(v), 1) for h, v in profiles[park][k].items()}
                r["prof"] = prof
                r["typ"] = today_avg.get(k) or (round(statistics.mean(prof.values()), 1) if prof else 0)
                ra = ride_avgs[park].get(k)
                r["ravg"] = max(ra) if ra else 0  # the worst queue we've seen on this ride
            # areas: config names first, then the nearest ride with a known area (within 150 m)
            real_lands = {r["land"] for r in m["now"] if r["land"].strip().lower() not in GENERIC_AREAS}
            if not cfg.get("areas", {}).get(park) and len(real_lands) < 2:
                auto_areas(m["now"])
            amap = cfg.get("areas", {}).get(park)
            if amap:
                for r in m["now"]:
                    r["area"] = next((a for a, keys in amap.items() if any(k.lower() in r["ride"].lower() for k in keys)), None)
                known = [r for r in m["now"] if r.get("area") and r.get("lat") is not None]
                for r in m["now"]:
                    if r.get("area") or r.get("lat") is None or r.get("nopick") and "grotto" not in r["ride"].lower():
                        continue
                    near = min(known, key=lambda k: (k["lat"] - r["lat"]) ** 2 + ((k["lon"] - r["lon"]) * 0.62) ** 2, default=None)
                    if near and ((near["lat"] - r["lat"]) ** 2 + ((near["lon"] - r["lon"]) * 0.62) ** 2) ** 0.5 * 111000 < 150:
                        r["area"] = near["area"]


def analyse_day(day, cfg=None):
    """Return {park_slug: metrics} for one date. Shops and restaurants are left out."""
    queues = db.queue_rows(day)
    ov = {slug: {k: {n.lower() for n in v} for k, v in o.items()}
          for slug, o in ((cfg or {}).get("attraction_overrides", {}) or {}).items()}
    has_lands = defaultdict(bool)
    for r in queues:
        if r["land"]:
            has_lands[r["park"]] = True
    for slug, e in tpw().items():
        ov.setdefault(slug, {})["_types"] = {norm(c["name"]): c["type"] for c in e.get("catalogue", [])}
    queues = [r for r in queues if is_ride(has_lands[r["park"]], r["ride"], r["land"], ov.get(r["park"]))]
    weather = db.weather_rows(day)
    by_park = defaultdict(list)
    for r in queues:
        by_park[r["park"]].append(r)
    wx_by_park = defaultdict(dict)
    for w in weather:
        wx_by_park[w["park"]][w["ts_utc"]] = w

    result = {}
    for park, rows in by_park.items():
        samples = defaultdict(list)          # ts -> rows
        for r in rows:
            samples[r["ts_utc"]].append(r)
        # a late night runs past midnight: those readings belong to the night before, so they don't start the new day
        eve = advertised_hours().get((park, (date.fromisoformat(day) - timedelta(days=1)).isoformat()))
        if eve and eve[4].tzinfo and eve[4].date().isoformat() == day:
            for t in [t for t in samples if datetime.fromisoformat(t) < eve[4] + timedelta(minutes=40)]:
                del samples[t]
        ts_sorted = sorted(samples)
        if not ts_sorted:
            continue
        # After closing, a feed can keep one or two rides flagged open for hours (stale entries). Drop readings at the end
        # of the day where hardly anything is running: under 10% of the day's peak, or under 25% once past the advertised close.
        adv = advertised_hours().get((park, day))
        close_at = adv[4] if adv and adv[4].tzinfo else None
        if close_at is not None and datetime.fromisoformat(ts_sorted[0]) > close_at + timedelta(minutes=20):
            continue  # first checked after it had shut (an attraction added that evening): not a day's record
        n_open = {t: sum(1 for r in samples[t] if r["is_open"] == "1") for t in ts_sorted}
        peak_n = max(n_open.values(), default=0)
        # Queue-Times can keep a whole park "open" for hours after closing. If the park's own feed (ThemeParks.wiki) says
        # every ride is closed right now, trust it: readings after the advertised close are dropped.
        e_tpw = tpw().get(park, {})
        live = e_tpw.get("live") or {}
        live_at = datetime.fromisoformat(e_tpw["live_ts"]) if e_tpw.get("live_ts") else None
        # fresh, or simply taken after the advertised close (the park's feed can lag the queue feed)
        tpw_shut = bool(live) and not any(v == "OPERATING" for v in live.values()) and live_at is not None and (
            (datetime.now(timezone.utc) - live_at).total_seconds() < 40 * 60
            or (close_at is not None and live_at > close_at + timedelta(minutes=15)))
        if close_at is not None:  # readings well after the advertised close are stale feeds, not a late night
            while len(ts_sorted) > 1 and datetime.fromisoformat(ts_sorted[-1]) > close_at + (timedelta(minutes=10) if tpw_shut else timedelta(minutes=5)):
                samples.pop(ts_sorted.pop())
        while len(ts_sorted) > 1 and (n_open[ts_sorted[-1]] < 0.1 * peak_n or (
                close_at is not None and datetime.fromisoformat(ts_sorted[-1]) > close_at and n_open[ts_sorted[-1]] < 0.25 * peak_n)):
            samples.pop(ts_sorted.pop())

        despike(samples, ts_sorted)
        # sample interval in minutes (median gap), used for downtime minutes
        times = [datetime.fromisoformat(t) for t in ts_sorted]
        gaps = [(b - a).total_seconds() / 60 for a, b in zip(times, times[1:]) if not missed_minutes(a, b)]
        interval = statistics.median(gaps) if gaps else 15

        timeline = []
        for t in ts_sorted:
            srows = samples[t]
            waits = [int(r["wait_minutes"]) for r in srows if r["is_open"] == "1" and int(r["wait_minutes"]) > 0]
            open_count = sum(1 for r in srows if r["is_open"] == "1")
            wx = wx_by_park[park].get(t, {})
            timeline.append({
                "t": srows[0]["local_time"],
                "avg": round(statistics.mean(waits), 1) if waits else 0,
                "open": open_count,
                "temp": fnum(wx.get("temp_c")),
                "rain": fnum(wx.get("precip_mm_next_1h")),
                "wind": fnum(wx.get("wind_ms")),
                "symbol": wx.get("symbol", ""),
            })

        # per ride
        rides = defaultdict(list)
        for t in ts_sorted:
            for r in samples[t]:
                rides[(r["ride_id"], r["ride"], r["land"])].append((t, r["is_open"] == "1", int(r["wait_minutes"])))
        ride_stats = []
        loc = {t: p["t"] for t, p in zip(ts_sorted, timeline)}
        park_open_n = {t: sum(1 for r in samples[t] if r["is_open"] == "1") for t in ts_sorted}
        peak_open_n = max(park_open_n.values(), default=0) or 1
        adv = advertised_hours().get((park, day))
        # readings before the advertised opening (rides testing, early entry) don't count towards availability (Daz, 21 Dec:
        # UK showed 18% before any park had opened)
        open_at = adv[3] if adv and adv[3].tzinfo else None
        outside = {t for t in ts_sorted if open_at is not None and datetime.fromisoformat(t) < open_at}
        # nor do readings at or after the advertised close: the time owed stops there, so counting them hid real delays
        # (22 Dec: LEGOLAND Windsor showed 100% on a day it lost about 5 ride-hours)
        outside |= {t for t in ts_sorted if close_at is not None and datetime.fromisoformat(t) >= close_at}
        # minutes each counted reading stands for: the usual gap, or less when extra readings would add up to more than the
        # time the attraction has been open
        n_possible, step = len(ts_sorted) - len(outside), interval  # every sample within its advertised hours
        if n_possible and open_at is not None and close_at is not None:
            end = min(close_at, times[-1] + timedelta(minutes=interval))
            step = min(interval, max(1, (end - open_at).total_seconds() / 60 - missed_minutes(open_at, end)) / n_possible)
        for (rid, name, land), obs in rides.items():
            open_idx = [i for i, o in enumerate(obs) if o[1]]
            if not open_idx:
                continue  # never opened today (seasonal, refurbishment) - not a breakdown
            first, last = open_idx[0], open_idx[-1]
            down_samples = sum(1 for o in obs[first:last + 1] if not o[1] and o[0] not in outside)
            # closed after its last opening while the park was still in full swing: that's a delay too (otherwise a ride
            # that is down right now wouldn't show until it reopened). Once the park starts winding down (fewer than 75% of
            # its rides running, or within 45 minutes of the advertised close) it counts as closed for the day instead.
            closed_from = None
            for o in obs[last + 1:]:
                winding = park_open_n.get(o[0], 0) < 0.75 * peak_open_n or (
                    close_at is not None and datetime.fromisoformat(o[0]) >= close_at - timedelta(minutes=45))
                if winding:
                    closed_from = loc[o[0]]
                    break
                if o[0] not in outside:
                    down_samples += 1
            waits = [o[2] for o in obs if o[1] and o[2] > 0]
            n_open = sum(1 for i in open_idx if obs[i][0] not in outside)
            ride_stats.append({
                "ride": name, "land": land,
                "avg": round(statistics.mean(waits), 1) if waits else 0,
                "max": max(waits) if waits else 0,
                "down_min": int(round(down_samples * step)),
                "hourly": {h: round(statistics.mean(v), 1) for h, v in _by_hour(obs, samples).items()},
                # availability: park operating time vs time this ride was actually running
                "possible_min": int(round(n_possible * step)),
                "open_min": int(round(n_open * step)),
                "edge_min": int(round(max(0, n_possible - n_open - down_samples) * step)),  # late open / early close
                "series": [[loc[o[0]], o[2] if o[1] else None] for o in obs],
                "closed_from": closed_from,  # local time it closed for the day (None: still counted as a delay, or open)
            })
        ride_stats.sort(key=lambda r: (-r["avg"], r["ride"]))
        opened_today = {(r["ride"], r["land"]) for r in ride_stats}
        done_for_day = {(r["ride"], r["land"]): r["closed_from"] for r in ride_stats}
        never = sorted({(name, land) for (rid, name, land) in rides} - opened_today)

        # share of today's operating rides that were running at each sample
        operating = {(r["ride"], r["land"]) for r in ride_stats}
        for t, p in zip(ts_sorted, timeline):
            running = sum(1 for r in samples[t] if r["is_open"] == "1" and (r["ride"], r["land"]) in operating)
            p["pct"] = round(100 * running / len(operating), 1) if operating else None
        possible = sum(r["possible_min"] for r in ride_stats)
        actual = sum(r["open_min"] for r in ride_stats)
        avail = {
            "park_hours": round(len(ts_sorted) * interval / 60, 2), "step": interval,
            "rides": len(ride_stats),
            "never_opened": len(rides) - len(ride_stats),
            "allday_h": 0.0, "scheduled": [], "unplanned": [],
            "possible_h": round(possible / 60, 1),
            "actual_h": round(actual / 60, 1),
            "down_h": round(sum(r["down_min"] for r in ride_stats) / 60, 1),
            "edge_h": round(sum(r["edge_min"] for r in ride_stats) / 60, 1),
            "pct": round(100 * actual / possible, 1) if possible else None,
        }

        avgs = [p["avg"] for p in timeline]
        peak = max(timeline, key=lambda p: p["avg"])
        hourly = defaultdict(list)
        for p in timeline:
            hourly[p["t"][:2]].append(p["avg"])
        hourly_avg = {h: statistics.mean(v) for h, v in hourly.items() if len(v) >= 2 and statistics.mean(v) > 0}
        quiet_hour = min(hourly_avg, key=hourly_avg.get) if hourly_avg else None
        busy_hour = max(hourly_avg, key=hourly_avg.get) if hourly_avg else None
        temps = [p["temp"] for p in timeline if p["temp"] is not None]
        # rain: sum each distinct hourly forecast once (samples within the same hour share it)
        rain_by_hour = {}
        for p in timeline:
            if p["rain"] is not None:
                rain_by_hour[p["t"][:2]] = p["rain"]
        winds = [p["wind"] for p in timeline if p["wind"] is not None]

        result[park] = {
            "timeline": timeline,
            "rides": ride_stats,
            "avg_wait": round(statistics.mean(avgs), 1) if avgs else 0,
            "peak_wait": peak["avg"], "peak_time": peak["t"],
            "quiet_hour": quiet_hour, "busy_hour": busy_hour,
            "busiest_ride": ride_stats[0]["ride"] if ride_stats and ride_stats[0]["avg"] > 0 else None,
            "rides_with_downtime": sum(1 for r in ride_stats if r["down_min"] > 0),
            "total_downtime_min": sum(r["down_min"] for r in ride_stats),
            "temp_min": min(temps) if temps else None, "temp_max": max(temps) if temps else None,
            "rain_mm": round(sum(rain_by_hour.values()), 1) if rain_by_hour else None,
            "wind_max": max(winds) if winds else None,
            "first": timeline[0]["t"], "last": timeline[-1]["t"],
            "last_ts": ts_sorted[-1], "first_ts": ts_sorted[0],
            "avail": avail,
            "never": [{"ride": n, "land": l} for n, l in never],
            "now": sorted(({"ride": r["ride"], "land": r["land"], "open": r["is_open"] == "1",
                            "wait": int(r["wait_minutes"]),
                            "state": "open" if r["is_open"] == "1" else
                                     (("done" if done_for_day.get((r["ride"], r["land"])) else "down")
                                      if (r["ride"], r["land"]) in opened_today else "notyet")}
                           for r in samples[ts_sorted[-1]]),
                          key=lambda r: (not r["open"], -r["wait"], r["ride"])),
        }
    return result


# ---------- HTML ----------

# Public address of the site (custom domain on GitHub Pages, served from the domain root)
SITE_URL = "https://themeparkclock.co.uk"
BASE = "/"

_ICON_SVG = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "icon.svg"), encoding="utf-8").read().strip()
ICON_LINKS = ('<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,' + urllib.parse.quote(_ICON_SVG) + '">'
              '<link rel="apple-touch-icon" href="' + BASE + 'icon-180.png">'
              # Installable web app: opens full screen from the home screen
              '<link rel="manifest" href="' + BASE + 'manifest.webmanifest">'
              '<meta name="apple-mobile-web-app-capable" content="yes">'
              '<meta name="mobile-web-app-capable" content="yes">'
              '<meta name="apple-mobile-web-app-title" content="Park Clock">'
              '<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">')

MANIFEST = {
    "name": "Theme Park Clock", "short_name": "Park Clock",
    "description": "Live queue times, ride availability and the best days to visit visitor attractions in the UK, Europe, the Americas, Asia and Australia.",
    "id": BASE, "start_url": BASE, "scope": BASE,
    "display": "standalone", "orientation": "any", "lang": "en-GB",
    "background_color": "#f1f5f9", "theme_color": "#0b1f3a",
    "icons": [
        {"src": "icon-180.png", "sizes": "180x180", "type": "image/png"},
        {"src": "icon-192.png", "sizes": "192x192", "type": "image/png"},
        {"src": "icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
        {"src": "favicon.svg", "sizes": "any", "type": "image/svg+xml"},
    ],
}

FONTS = ('<link rel="preconnect" href="https://fonts.googleapis.com">'
         '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
         '<link href="https://fonts.googleapis.com/css2?family=Outfit:wght@400;500;600;700;800&display=swap" rel="stylesheet">')

CSS = """
.msheet{position:fixed;left:8px;right:8px;bottom:8px;z-index:120;background:var(--card);border:1px solid var(--line);border-radius:16px;box-shadow:0 18px 50px rgba(27,23,54,.35);padding:14px 16px;max-height:72vh;overflow:auto;display:none}
.msheet.on{display:block}.msheet-x{position:absolute;top:8px;right:8px;width:30px;height:30px;border-radius:50%;border:1px solid var(--line);background:var(--soft);color:var(--ink);font:inherit;font-size:14px;cursor:pointer}
.msheet h4{margin:0 36px 8px 0}
@media(min-width:701px){.msheet.wide{left:50%;right:auto;transform:translateX(-50%);width:min(760px,94vw);bottom:24px}}
.poprank{list-style:none;margin:8px 0 0;padding:0}.poprank li{display:grid;grid-template-columns:28px minmax(0,1fr) 90px 30px;gap:8px;align-items:center;padding:6px 6px;border-bottom:1px dashed var(--line);font-size:14px}
.poprank li.me{background:var(--soft);border-radius:8px;font-weight:700}.poprank .pr-r{color:var(--mute);font-weight:700;text-align:right}.poprank a{color:inherit;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.poprank .pr-b{height:8px;border-radius:4px;background:var(--line);overflow:hidden}.poprank .pr-b i{display:block;height:100%;background:var(--accent)}.poprank b{text-align:right}
.tile .acc2{display:block;margin-top:4px;padding-top:4px;border-top:1px dashed var(--line)}.tile.tapme{cursor:pointer}.tile.tapme:hover{border-color:var(--accent)}
html.touch .kpi .pop{display:none!important}html.touch .kpi:hover,html.touch .kpi:focus-within{transform:none}
html.touch .tilepop .tp-x{display:block}
html.touch .tilepop,html.touch .fcpop{pointer-events:auto}html.touch .tilepop.on::before,html.touch .fcpop.on::before{content:'✕';position:absolute;top:8px;right:10px;width:28px;height:28px;border-radius:50%;border:1px solid var(--line);background:var(--soft);display:grid;place-items:center;font-size:13px;color:var(--ink)}html.touch .tilepop h4,html.touch .fcpop .fcm-t{padding-right:34px}

@media (hover:none),(pointer:coarse),(max-width:640px){
 .tilepop,.fcpop,.maptip{position:fixed!important;left:8px!important;right:8px!important;top:auto!important;bottom:8px!important;width:auto!important;max-width:none!important;max-height:72vh;overflow:auto;z-index:100}
}
@media(max-width:640px){html,body{overflow-x:hidden;max-width:100%}.hm-wrap .hm{--hmn:minmax(0,108px);min-width:0;gap:2px}.hm-wrap .hm-n{font-size:11.5px}.hm-wrap .hm-t{font-size:9.5px}.fc7-d{min-width:0;overflow:hidden;padding:6px 2px}.fc7-w{font-size:9px!important;letter-spacing:0}.mini .olbl{display:none}}

.mybar{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin:0 0 10px;padding:8px 12px;background:var(--soft);border:1px solid var(--line);border-radius:12px}
.mybar .sub{margin:0;font-size:12.5px}.mybtns{display:flex;gap:6px}
.rk{display:inline-flex;gap:3px;margin-left:6px;vertical-align:1px;opacity:0;transition:opacity .15s}
a.ride:hover .rk,a.ride.is-fav .rk,a.ride.is-ridden .rk{opacity:1}@media(hover:none){.rk{opacity:.85}}
.rk i{font-style:normal;font-size:11px;line-height:1;width:18px;height:18px;display:grid;place-items:center;border-radius:6px;background:var(--card);border:1px solid var(--line);color:var(--mute);cursor:pointer}
.rk i:hover{color:var(--ink)}a.ride.is-fav .kf{background:#ffb02e;border-color:#ffb02e;color:#fff}a.ride.is-ridden .kr{background:var(--quiet);border-color:var(--quiet);color:#fff}
a.ride.is-ridden{opacity:.55}a.ride.is-ridden .rn{text-decoration:line-through}


.trend{font-size:11px;font-weight:700;margin-left:4px;opacity:.85}.trend.up{color:var(--vbusy)}.trend.dn{color:var(--quiet)}\n.chip.ghost{background:transparent!important;border:1.5px dashed currentColor;padding:1px 7px}.chip.ghost.tx-none{color:var(--mute)}.chip.ghost.tx-quiet{color:var(--quiet)}.chip.ghost.tx-moderate{color:var(--moderate)}.chip.ghost.tx-busy{color:var(--busy)}.chip.ghost.tx-vbusy{color:var(--vbusy)}\n.fcw{display:grid;grid-template-columns:var(--hmn,minmax(150px,220px)) repeat(7,minmax(40px,1fr));gap:4px;align-items:center;min-width:420px}\n.fcw .fc-c{height:34px;border-radius:8px;display:flex;flex-direction:column;align-items:center;justify-content:center;font-size:13px;font-weight:800;color:#0f1e33;line-height:1.1;cursor:default}\n.fcw .fc-c small{font-size:10px;font-weight:600;opacity:.75}.fcw .fc-c.bg-none{background:var(--line);color:var(--mute)}\n.fcw .hm-t{text-align:center;font-size:11.5px;font-weight:700;color:var(--mute)}\n.fcd.sel{outline:2.5px solid var(--accent,#1166b3);outline-offset:1px}.hm-t.fcd{text-decoration:underline dotted}\n.afc-day:not(:empty){margin-top:14px;padding-top:12px;border-top:1px solid var(--line)}.afc-dh{display:flex;align-items:center;gap:6px;flex-wrap:wrap}.afc-dh button{margin-left:auto}\n.fcw.fch.fcw-r{max-height:none;overflow:visible}.afc-dh span{color:var(--mute)}\n.fcw.fch{grid-template-columns:var(--hmn,minmax(150px,220px)) repeat(var(--nh),minmax(44px,1fr));min-width:0}\n.fcw .hm-n,.fcw .hm-c0{position:sticky;left:0;z-index:5;background:var(--card);padding-right:6px;align-self:stretch;display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;line-height:34px;box-shadow:3px 0 0 var(--card)}.fcw-r .hm-n{line-height:26px}@media(max-width:640px){.fcw .hm-n{line-height:30px}.fcw-r .hm-n{line-height:24px}}.fcw .hm-n.hl{color:var(--accent);font-weight:800}.fcw .fc-c.hl{outline:2px solid var(--ink);outline-offset:-2px}\n@media(max-width:700px){.msheet.wide{left:0;right:0;bottom:0;border-radius:18px 18px 0 0;max-height:82vh;padding-bottom:calc(14px + env(safe-area-inset-bottom,0px))}}.msheet .afc-dh{padding-right:36px}\n.fcw-r{margin-top:4px;max-height:420px;overflow:auto}.fcw-r .fc-c{height:24px;font-size:11.5px;font-weight:700}.fcw-r .hm-n{font-size:13px;color:inherit;text-decoration:none;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}\n@media(max-width:640px){.fcw{grid-template-columns:84px repeat(7,minmax(0,1fr));min-width:0;gap:3px}.fcw .hm-n{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.fcw .hm-t{font-size:9.5px}.fcw .fc-c{height:30px;font-size:11.5px}.fcw .fc-c small{display:none}.fcw-r .fc-c{height:22px;font-size:10px}.fcw.fch{grid-template-columns:96px repeat(var(--nh),40px);width:max-content}.fcw .hm-n{font-size:11.5px}}
.hm-wrap{overflow-x:auto;margin-top:12px}.hm{display:grid;gap:3px;align-items:center;min-width:520px}
.hm-n{font-size:13px;font-weight:600;color:var(--ink);text-decoration:none;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;padding-right:8px}.hm-n:hover{color:var(--accent)}
.hm-down{background:repeating-linear-gradient(45deg,#3a3656,#3a3656 4px,#5a5678 4px,#5a5678 8px)}.bg-none{background:var(--none)}
.hm-t{font-size:11px;color:var(--mute);white-space:nowrap;overflow:visible;height:14px}

.cols2{display:grid;grid-template-columns:1fr 1fr;gap:18px}.cols2>.card{margin:0 0 18px}@media(max-width:900px){.cols2{grid-template-columns:1fr}}

.bg-quiet{background:var(--quiet)}.bg-vbusy{background:var(--vbusy)}.bg-busy{background:var(--busy)}.bg-moderate{background:var(--moderate)}
details.card>summary{cursor:pointer}

:root{
  --bg:#f1f5f9;--card:#ffffff;--ink:#0f1e33;--mute:#5b6b80;--line:#dde6ef;--soft:#f5f8fb;--sea1:#e8f1f8;--sea2:#cfe0ee;--gland:#ffffff;--offdot:#a9a6b8;
  --accent:#1166b3;--accent2:#14b8a6;--accent3:#5eead4;--rain:#3ba7f0;--warm:#ff8a3d;
  --quiet:#18b07b;--moderate:#e7b416;--busy:#f2762e;--vbusy:#e5384f;--none:#a19dbb;
  --shadow:0 1px 2px rgba(27,23,54,.04),0 8px 24px rgba(27,23,54,.06);
}
@media (prefers-color-scheme:dark){:root{
  --bg:#0a1424;--card:#111f35;--ink:#e8f0f8;--mute:#9aaabf;--line:#1f3250;--soft:#152742;--sea1:#14284a;--sea2:#0a1628;--gland:#2a4166;--offdot:#6f6a8a;
  --accent:#4da3ff;--accent2:#2dd4bf;--accent3:#5eead4;--rain:#4fb4f5;--warm:#ff9d5c;
  --shadow:0 1px 2px rgba(0,0,0,.3),0 8px 24px rgba(0,0,0,.35);
}}
*{box-sizing:border-box}
body{margin:0;font:15px/1.55 Outfit,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--ink);-webkit-font-smoothing:antialiased}
a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}
.wrap{max-width:1120px;margin:0 auto;padding:0 20px}

/* hero */
.hero{position:relative;overflow:hidden;color:#fff;padding:34px 0 64px;
  background:radial-gradient(1200px 400px at 10% -20%,rgba(255,255,255,.18),transparent 60%),
             linear-gradient(120deg,#0b1f3a 0%,#123a6b 45%,#0f6e8c 78%,#0e9aa7 100%)}
.hero>.wrap{position:relative;z-index:1;padding-top:env(safe-area-inset-top,0px)}
.hero-art{position:absolute;right:max(0px,calc(50% - 600px));bottom:34px;width:min(560px,60vw);opacity:.55;pointer-events:none}.hero-art svg{display:block;width:100%;height:auto}
@media(max-width:700px){.hero-art{width:88vw;right:-14vw;opacity:.16;bottom:40px}}
.hero:after{content:"";position:absolute;inset:auto -10% -60px -10%;height:120px;background:var(--bg);border-radius:50% 50% 0 0/100% 100% 0 0}
.repm{display:inline-grid;place-items:center;width:20px;height:20px;border-radius:50%;font-size:11.5px;font-weight:800;vertical-align:1px;margin-left:4px;color:#0f1e33;background:var(--soft)}
.repm.rep-A{background:#22c55e;color:#fff}.repm.rep-B{background:#84cc16}.repm.rep-C{background:#facc15}.repm.rep-D{background:#fb923c}.repm.rep-E{background:#f97316;color:#fff}.repm.rep-F,.repm.rep-G{background:#ef4444;color:#fff}
.repb{display:inline-flex;align-items:center;gap:6px;vertical-align:middle;font-size:14px;font-weight:600;letter-spacing:0;padding:4px 12px;border-radius:999px;background:rgba(255,255,255,.16);border:1px solid rgba(255,255,255,.35);color:#fff;cursor:help;white-space:nowrap}
.repb b{display:inline-grid;place-items:center;width:24px;height:24px;border-radius:50%;font-size:14px;font-weight:800;color:#0f1e33;background:#fff}
.rep-A b{background:#22c55e;color:#fff}.rep-B b{background:#84cc16;color:#0f1e33}.rep-C b{background:#facc15}.rep-D b{background:#fb923c}.rep-E b{background:#f97316;color:#fff}.rep-F b,.rep-G b{background:#ef4444;color:#fff}
.hero .eyebrow{display:inline-flex;align-items:center;gap:8px;font-size:13px;font-weight:600;letter-spacing:.08em;text-transform:uppercase;
  background:rgba(255,255,255,.16);border:1px solid rgba(255,255,255,.25);padding:5px 12px;border-radius:999px;backdrop-filter:blur(4px)}
.hero h1{font-size:clamp(28px,4.4vw,46px);line-height:1.08;margin:14px 0 8px;font-weight:800;letter-spacing:-.02em}
.hero p.lead{margin:0;font-size:17px;opacity:.92;max-width:640px}
.pills{display:flex;gap:8px;flex-wrap:wrap;margin-top:18px;position:relative;z-index:1}
.pill{display:inline-block;padding:7px 14px;border-radius:999px;font-size:14px;font-weight:600;color:#fff;
  background:rgba(255,255,255,.16);border:1px solid rgba(255,255,255,.28)}
.pill:hover{background:rgba(255,255,255,.28);text-decoration:none}
.lleg{display:flex;flex-wrap:wrap;gap:6px 14px;justify-content:center;margin-top:8px;font-size:12.5px;color:var(--mute)}.lleg span{display:inline-flex;align-items:center;gap:6px}
.an-short{margin:10px 0 0;font-size:12.5px;color:var(--mute)}
.pill.solid{background:#fff;color:#0b1f3a;border-color:#fff}

main.wrap{position:relative;margin-top:-34px;z-index:2}
h2.section{font-size:22px;font-weight:700;margin:34px 0 14px;letter-spacing:-.01em}
.card{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:22px;margin:18px 0;box-shadow:var(--shadow)}
.card h2{margin:0;font-size:22px;font-weight:700;letter-spacing:-.01em}
.sub{color:var(--mute);font-size:13.5px}
.park-head{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:16px}

/* busyness badges */
.badge{display:inline-flex;align-items:center;gap:6px;font-size:13px;font-weight:700;padding:5px 11px;border-radius:999px;color:#fff;white-space:nowrap}
.badge:before{content:"";width:7px;height:7px;border-radius:50%;background:#fff;opacity:.9}
.lv-quiet{background:var(--quiet)}.lv-moderate{background:var(--moderate)}.lv-busy{background:var(--busy)}.lv-vbusy{background:var(--vbusy)}.lv-none{background:var(--none)}
.tx-quiet{color:var(--quiet)}.tx-moderate{color:var(--moderate)}.tx-busy{color:var(--busy)}.tx-vbusy{color:var(--vbusy)}.tx-none{color:var(--none)}

/* stat tiles */
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin-bottom:18px}
.tile{background:var(--soft);border:1px solid var(--line);border-radius:14px;padding:12px 14px}
.tile .k{font-size:12px;color:var(--mute);font-weight:600;text-transform:uppercase;letter-spacing:.06em;display:flex;align-items:center;gap:6px}
.tile .k .ic{font-size:15px}
.tile .v{font-size:24px;font-weight:700;margin-top:4px;line-height:1.15}
.tile .s{font-size:12.5px;color:var(--mute);margin-top:2px}
.chart{position:relative;height:300px}

/* ride leaderboard */
.cols{display:grid;grid-template-columns:1fr;gap:22px;margin-top:20px}
@media(min-width:860px){.cols{grid-template-columns:1fr 1fr}}
.cols h3{margin:0 0 10px;font-size:15px;font-weight:700}
.lb{list-style:none;margin:0;padding:0}
.lb li{display:grid;grid-template-columns:22px 1fr auto;align-items:center;gap:10px;padding:7px 0;border-bottom:1px dashed var(--line)}
.lb li:last-child{border-bottom:0}
.lb .rank{font-weight:700;color:var(--mute);font-size:13px}
.lb .name{font-weight:600;font-size:14px;line-height:1.25}
.lb .name small{display:block;color:var(--mute);font-weight:400;font-size:12px}
.lb .bar{height:6px;border-radius:6px;background:var(--line);margin-top:5px;overflow:hidden}
.lb .bar i{display:block;height:100%;border-radius:6px}
.lb .val{font-weight:700;font-variant-numeric:tabular-nums;font-size:15px}
.empty{color:var(--mute);font-size:14px;padding:6px 0}

table{width:100%;border-collapse:collapse;font-size:14px;margin-top:10px}
th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line)}
th{color:var(--mute);font-weight:600;font-size:12px;text-transform:uppercase;letter-spacing:.05em}
tbody tr:hover{background:var(--soft)}
td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}
.chip{display:inline-block;white-space:nowrap;min-width:44px;text-align:center;padding:2px 8px;border-radius:8px;font-weight:700;color:#fff;font-size:13px}
details{margin-top:18px}
details summary{cursor:pointer;color:var(--accent);font-weight:600;list-style:none}
details summary::-webkit-details-marker{display:none}
details summary:before{content:"▸ ";}
details[open] summary:before{content:"▾ ";}
.tablewrap{overflow-x:auto}
.closed td{color:var(--mute)}

/* index: park grid */
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:16px}
.pcard{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:18px;box-shadow:var(--shadow);display:flex;flex-direction:column;gap:6px;color:inherit;transition:transform .15s ease,box-shadow .15s ease;position:relative;overflow:hidden}
a.pcard:hover{transform:translateY(-2px);text-decoration:none;box-shadow:0 12px 30px rgba(27,23,54,.12)}
.pcard .stripe{position:absolute;left:0;top:0;right:0;height:4px}
.pcard .name{font-weight:700;font-size:17px;line-height:1.2}
.pcard .big{font-size:38px;font-weight:800;letter-spacing:-.02em;line-height:1}
.pcard .big small{font-size:15px;font-weight:600;color:var(--mute);margin-left:4px}
.pcard .meta{font-size:13px;color:var(--mute)}
.pcard .spark{height:46px;margin-top:4px}
.pcard.off{opacity:.75;box-shadow:none}
.pcard.off .big{color:var(--none);font-size:20px}

.btn{font:inherit;font-weight:600;padding:10px 18px;border-radius:12px;border:0;color:#fff;cursor:pointer;
  background:linear-gradient(120deg,var(--accent),var(--accent2));box-shadow:0 6px 16px rgba(17,102,179,.3)}
.btn:hover{filter:brightness(1.08)}
.legend{display:flex;gap:14px;flex-wrap:wrap;font-size:13px;color:var(--mute);margin:6px 0 14px}
.legend span{display:inline-flex;align-items:center;gap:6px}
.legend i{width:10px;height:10px;border-radius:50%;display:inline-block}
.daylinks{display:flex;gap:8px;flex-wrap:wrap}
.daylinks a{padding:6px 12px;border-radius:999px;background:var(--soft);border:1px solid var(--line);font-size:13.5px;font-weight:600}
.daylinks a:hover{text-decoration:none;border-color:var(--accent)}

/* park layout: summary tiles across the top; live queues (multi-column) and chart on the left; leaderboards on the right */
.park-tiles{grid-template-columns:repeat(auto-fit,minmax(170px,1fr))}
@media(min-width:1100px){.park-tiles{grid-template-columns:repeat(4,minmax(0,1fr))}}
.tile[data-tip]{cursor:help}.tile[data-tip]:hover{border-color:var(--accent)}
.tilepop{position:absolute;z-index:60;width:340px;max-width:calc(100vw - 16px);background:var(--card);border:1px solid var(--line);border-radius:14px;box-shadow:0 18px 50px rgba(27,23,54,.25);padding:12px 14px;display:none;pointer-events:none}
.tilepop.on{display:block}.tilepop .tp-foot{display:flex;flex-wrap:wrap;gap:4px 12px;font-size:12.5px;color:var(--mute);margin-top:8px}.tilepop .tp-foot b{color:var(--ink)}.tilepop h4{margin:0;font-size:15px}.tilepop .tp-sub{font-size:12px;color:var(--mute);margin:2px 0 8px}.tilepop .tp-chart{height:180px}
@media(max-width:640px){.park-tiles{grid-template-columns:repeat(2,minmax(0,1fr))!important;gap:8px}.park-tiles .tile{padding:10px 11px}
  .park-tiles .tile .v{font-size:19px}.tile.pick .v{font-size:15px}.park-tiles .tile .k{font-size:10.5px;letter-spacing:.03em}
  .now .rides{grid-template-columns:1fr;gap:6px}.rides .ride{padding:8px 9px;gap:6px;min-width:0}.rides .rn{font-size:13px;min-width:0;overflow-wrap:anywhere}.rides .w{flex:none}}
@media(max-width:380px){.now .rides{grid-template-columns:1fr}}
.tile.pick{background:linear-gradient(135deg,color-mix(in srgb,var(--accent) 12%,var(--soft)),var(--soft))}
.tile.pick .v{font-size:17px;line-height:1.25}
.park-body{display:grid;grid-template-columns:1fr;gap:20px}
.park-main{min-width:0}
.park-top{display:grid;grid-template-columns:1fr;gap:20px;margin-bottom:6px}.park-topmain{min-width:0}
.park-top>.minimap{background:var(--soft);border:1px solid var(--line);border-radius:14px;margin:0}
.park-top>.minimap svg.mini{height:150px}.park-top .facts{padding:10px 14px!important}.park-top .facts h3{margin-bottom:4px!important}.park-top .facts dl{gap:2px 10px!important;font-size:13px!important}
@media(min-width:1000px){.park-top.has-right{grid-template-columns:minmax(0,1fr) 320px}}
@media(max-width:999px){.park-top{display:flex;flex-direction:column;gap:14px}.park-topmain{display:contents}.park-top>.minimap{order:-2}.park-topmain>.fc7wrap{order:-1;margin:0}}
@media(max-width:999px){.park-body{display:flex;flex-direction:column}.park-main,.park-side{display:contents}.park-main>*{order:1}.park-side>*{order:3}.park-main>.chart{order:2}}
.park-side .lbcard{background:var(--soft);border:1px solid var(--line);border-radius:14px;padding:14px 16px;margin-bottom:14px}
.park-side h3{margin:0 0 8px;font-size:15px;font-weight:700}
@media(min-width:1000px){
  .park-body{grid-template-columns:minmax(0,1fr) 320px}
  .park-side{position:sticky;top:16px;align-self:start}
}
.park-main .chart{margin-top:18px}
/* right now */
.now{margin:0;padding:16px;border-radius:14px;background:var(--soft);border:1px solid var(--line)}
.now-head{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:12px}
.now-head h3{margin:0;font-size:16px;font-weight:700;display:flex;align-items:center;gap:8px}
.live{width:9px;height:9px;border-radius:50%;background:var(--quiet);box-shadow:0 0 0 0 var(--quiet);animation:pulse 2s infinite}
.live.stale{background:var(--none);animation:none}
@keyframes pulse{0%{box-shadow:0 0 0 0 rgba(24,176,123,.6)}70%{box-shadow:0 0 0 9px rgba(24,176,123,0)}100%{box-shadow:0 0 0 0 rgba(24,176,123,0)}}
.now input{font:inherit;font-size:14px;padding:7px 12px;border-radius:10px;border:1px solid var(--line);background:var(--card);color:var(--ink);min-width:190px}
.rides{display:grid;grid-template-columns:repeat(auto-fill,minmax(205px,1fr));gap:8px}
a.ride{color:inherit;text-decoration:none}a.ride:hover{border-color:var(--accent);text-decoration:none}
.area-h{grid-column:1/-1;display:flex;align-items:baseline;gap:10px;margin:10px 0 0;padding-bottom:4px;border-bottom:2px solid var(--line);font-weight:700;font-size:15px}.area-h:first-child{margin-top:0}.area-h span{font-weight:500;font-size:12.5px;color:var(--mute)}
.ride{display:flex;justify-content:space-between;align-items:center;gap:10px;background:var(--card);border:1px solid var(--line);border-radius:12px;padding:9px 12px}
.ride .rthumb{width:40px;height:40px;border-radius:8px;object-fit:cover;flex:none}.ride .rthumb+.rn{flex:1;min-width:0}
.ride .rn{font-weight:600;font-size:14px;line-height:1.25}
.ride .rn small{display:block;color:var(--mute);font-weight:400;font-size:12px}
.ride .w{font-weight:800;font-size:18px;min-width:56px;text-align:center;padding:4px 8px;border-radius:10px;color:#fff;font-variant-numeric:tabular-nums;white-space:nowrap}
.ride .w small{font-size:11px;font-weight:600;margin-left:2px}
.ride.shut{opacity:.6}.ride.shut .w{background:var(--none)}
.ride .w.tag{font-size:11.5px;font-weight:700;line-height:1.2;max-width:96px;white-space:normal}

footer{color:var(--mute);font-size:13px;border-top:1px solid var(--line);margin-top:40px;padding:18px 0 30px}
footer p{margin:6px 0}
.srcs{list-style:none;margin:6px 0 10px;padding:0}.srcs li{margin:3px 0}.srcs b{color:var(--ink);font-weight:600}
.linkb{background:none;border:0;padding:0;font:inherit;color:var(--accent,#1166b3);font-weight:700;cursor:pointer;text-align:left}
.installed .instb,.installed .instline{display:none!important}
.inststeps{margin:0 0 6px;padding-left:22px;font-size:15px;line-height:1.5}.inststeps li{margin:6px 0}
.shico{display:inline-block;border:1.5px solid currentColor;border-radius:4px;padding:0 4px;font-size:12px;line-height:16px}
button.pill{font-family:inherit;cursor:pointer}
.instchip{font-size:12px;font-weight:700;letter-spacing:.02em;color:#fff;background:rgba(20,184,166,.9);border:0;padding:4px 10px;border-radius:999px;cursor:pointer;font-family:inherit}
.ytline{font-weight:600;color:var(--ink,#0f172a)}.ytline a{color:#c4302b;font-weight:700}.ytline .yti{color:#c4302b}
"""

YOUTUBE_URL = "https://www.youtube.com/@themeparkclock"
YT_LINE = ('<p class="ytline"><span class="yti" aria-hidden="true">▶</span> See our latest analysis on YouTube. '
           f'<a href="{YOUTUBE_URL}" target="_blank" rel="noopener">Click here</a>.</p>')

INSTALL_LINE = ('<p class="instline"><button type="button" class="instb linkb"><span aria-hidden="true">📲</span> '
                'Add Theme Park Clock to your Home Screen</button></p>')
# "Add to Home Screen": Android/desktop Chrome get the browser's own install prompt; iPhone/iPad get the steps
# (Safari has no install API). Hidden once the site is opened from the home screen.
INSTALL_JS = r"""<script>(function(){
var standalone=matchMedia('(display-mode: standalone)').matches||navigator.standalone===true;
if(standalone){document.documentElement.classList.add('installed');return;}
var dp=null;addEventListener('beforeinstallprompt',function(e){e.preventDefault();dp=e;});
addEventListener('appinstalled',function(){document.documentElement.classList.add('installed');});
var ua=navigator.userAgent,ios=/iPhone|iPad|iPod/.test(ua)||(navigator.platform==='MacIntel'&&navigator.maxTouchPoints>1);
function steps(){
 var h='<h3 style="margin:2px 30px 10px 0">📲 Add to your Home Screen</h3>';
 if(ios)h+='<ol class="inststeps"><li>Tap the <b>Share</b> button <span class="shico" aria-hidden="true">⬆︎</span> in the browser bar.</li><li>Scroll down and tap <b>Add to Home Screen</b>.</li><li>Tap <b>Add</b>. Theme Park Clock then opens full screen like an app.</li></ol>';
 else if(/Android/.test(ua))h+='<ol class="inststeps"><li>Tap the browser menu <b>⋮</b> (top right).</li><li>Tap <b>Install app</b> or <b>Add to Home screen</b>.</li><li>Tap <b>Install</b> or <b>Add</b>.</li></ol>';
 else h+='<ol class="inststeps"><li>In Chrome or Edge, click the <b>install</b> icon at the right of the address bar, or open the menu and choose <b>Install Theme Park Clock</b>.</li><li>On your phone, open this site and use <b>Add to Home Screen</b>.</li></ol>';
 return h;}
document.addEventListener('click',function(e){var b=e.target.closest('.instb');if(!b)return;e.preventDefault();
 if(dp){dp.prompt();dp.userChoice.finally(function(){dp=null;});return;}
 if(window.openSheet)openSheet(steps());});
})();</script>"""

# Every source the site uses, listed in every footer (Daz, 22 Dec: "It's important to recognise sources"). Queue-Times' terms
# need the linked words "Powered by Queue-Times.com"; the CC BY, CC BY-SA and OpenStreetMap licences need a credit too.
SOURCES = [
    ("Weather", '<a href="https://www.met.no/en/free-meteorological-data/Licensing-and-crediting" rel="noopener">MET Norway</a> '
                '(The Norwegian Meteorological Institute), CC BY 4.0'),
    ("Ride capacities", '<a href="https://en.wikipedia.org/" rel="noopener">Wikipedia</a>, '
                        '<a href="https://creativecommons.org/licenses/by-sa/4.0/" rel="noopener">CC BY-SA 4.0</a>'),
    ("Ride photos", '<a href="https://commons.wikimedia.org/" rel="noopener">Wikimedia Commons</a>, photographers credited on each ride page'),
    ("Visitor numbers", '<a href="https://www.wikidata.org/" rel="noopener">Wikidata</a>, '
                        '<a href="https://en.wikipedia.org/" rel="noopener">Wikipedia</a> and the TEA Theme Index'),
    ("Official website links", '<a href="https://www.wikidata.org/" rel="noopener">Wikidata</a>'),
    ("Drive times", '<a href="https://project-osrm.org/" rel="noopener">OSRM</a>, using data © '
                    '<a href="https://www.openstreetmap.org/copyright" rel="noopener">OpenStreetMap contributors</a>'),
    ("Maps", '<a href="https://www.naturalearthdata.com/" rel="noopener">Natural Earth</a>'),
]
ATTRIBUTION = (
    '<p><strong><a href="https://queue-times.com/" rel="noopener">Powered by Queue-Times.com</a> and '
    '<a href="https://www.themeparks.wiki/" rel="noopener">ThemeParks.wiki</a></strong></p>'
    '<ul class="srcs" aria-label="Our other sources">' + "".join(f"<li><b>{k}:</b> {v}</li>" for k, v in SOURCES) + '</ul>'
    '<p class="disclaim">Independent site, not affiliated with any attraction. Queues are the times each attraction posts, and forecasts '
    'are guidance only. Always check official sources before you travel.</p>'
    f'<p><a href="{BASE}privacy.html">Privacy</a> · <a href="{BASE}terms.html">Terms</a></p>'
)

LEVELS = [(15, "quiet", "Quiet"), (25, "moderate", "Moderate"), (40, "busy", "Busy"), (10 ** 9, "vbusy", "Very busy")]


def ride_level(wait, ravg):
    """Band a ride's wait against the worst queue we've seen on that ride (red), working back in quarters,
    so a 90-minute coaster and a 15-minute carousel are each judged on their own scale.
    Falls back to the park-wide bands until we've seen the ride reach 10 minutes."""
    if not wait:
        return "quiet"
    if not ravg or ravg < 10:
        return level(wait)[0]
    x = wait / ravg
    return "quiet" if x <= 0.25 else "moderate" if x <= 0.5 else "busy" if x <= 0.75 else "vbusy"


def level(avg):
    """Busyness band for an average posted wait in minutes."""
    if avg is None:
        return "none", "No data"
    for limit, cls, name in LEVELS:
        if avg < limit:
            return cls, name
    return "none", "No data"


def legend_html():
    return ('<div class="legend">' + "".join(
        f'<span><i class="lv-{c}"></i>{n}</span>' for _, c, n in LEVELS) +
        '<span class="sub">based on average posted wait</span></div>')


def esc(s):
    return html.escape(str(s)) if s is not None else ""


def fmt(v, unit="", dp=0, dash="–"):
    if v is None:
        return dash
    return f"{v:.{dp}f}{unit}"


def nice_date(d, long=True):
    return date.fromisoformat(d).strftime("%A %-d %B %Y" if long else "%a %-d %b")


BUILD_ID = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
# Always show the latest build: on open, and whenever the app comes back to the screen, compare this
# page's build with docs/version.json and reload if a newer one has been published.
FRESH_JS = ("<script>(function(){var B='" + BUILD_ID + "';function chk(){"
            "fetch('" + BASE + "version.json?t='+Date.now(),{cache:'no-store'}).then(function(r){return r.ok?r.json():null})"
            ".then(function(v){if(!v||!v.build||v.build<=B)return;var k='qt_reload_'+v.build;"
            "if(sessionStorage.getItem(k))return;if(busy){pend=1;return;}sessionStorage.setItem(k,1);location.reload();}).catch(function(){});}var busy=0,pend=0;addEventListener('pointerdown',function(){busy=1;},true);"
            "chk();document.addEventListener('visibilitychange',function(){if(document.visibilityState==='visible'){busy=0;chk();}});"
            "addEventListener('pageshow',function(e){if(e.persisted){busy=0;chk();}});})();</script>")

POP_CLOSE_JS = r'''<script>
function tzNow(z){try{return new Date().toLocaleTimeString('en-GB',{timeZone:z,hour:'2-digit',minute:'2-digit'});}catch(e){return '';}}
setInterval(()=>document.querySelectorAll('[data-tz]').forEach(el=>{el.textContent=tzNow(el.dataset.tz);}),20000);
(function(){
  const TOUCH=matchMedia('(hover:none)').matches||matchMedia('(pointer:coarse)').matches;
  if(TOUCH)document.documentElement.classList.add('touch');
  /* one bottom sheet for phones: the home tiles' detail cards and any "hover for detail" text */
  let sheet=null;
  function openSheet(html,cls){
    if(!sheet){sheet=document.createElement('div');sheet.className='msheet';document.body.appendChild(sheet);
      sheet.addEventListener('click',e=>{if(e.target.closest('.msheet-x'))closeSheet();});}
    sheet.className='msheet'+(cls?' '+cls:'');sheet.innerHTML='<button class="msheet-x" aria-label="Close">✕</button>'+html;sheet.classList.add('on');}
  window.openSheet=openSheet;
  function closeSheet(){if(sheet)sheet.classList.remove('on');}
  window.closeSheet=closeSheet;
  document.addEventListener('click',e=>{
    if(TOUCH){
      const k=e.target.closest('.kpi');
      if(k&&!e.target.closest('a')){const p=k.querySelector('.pop');if(p){e.preventDefault();openSheet(p.innerHTML);return;}}
      const t=!e.target.closest('a,button,.msheet,.tilepop,.maptip,.fcd,.mfc-go')&&e.target.closest('[title]');
      if(t&&t.title&&!t.closest('svg')){openSheet('<p style="margin:2px 30px 0 0;font-size:14.5px">'+t.title.replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]))+'</p>');return;}
    }
    /* phones: a tap on a pop-up card closes it, and never reaches the buttons underneath */
    const pp=TOUCH&&e.target.closest('.tilepop,.fcpop');if(pp){e.preventDefault();e.stopPropagation();pp.classList.remove('on');return;}
    if(e.target.closest('.msheet,.tilepop,.fcpop,.tile[data-tip],.maptip,.dot,.fcd,.mfc-go'))return;
    closeSheet();
    if(typeof hideTip==='function')hideTip();
    document.querySelectorAll('.tilepop.on,.fcpop.on').forEach(p=>p.classList.remove('on'));
    if(!e.target.closest('select,input,textarea,label')&&document.activeElement&&document.activeElement.blur)document.activeElement.blur();  /* blurring a select on iPhone shuts its picker */
  },true);
})();
</script>'''


HERO_ART = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "hero-art.svg"), encoding="utf-8").read()


def head_meta(title, desc="", path=None, index=True, ld=None):
    """What search engines and link previews read (Daz, 23 Dec). path: the page's one preferred address, "" for the home page;
    None where there isn't one (ride.html sets its own once it knows the ride). index=False keeps a page out of search results."""
    out = [f'<title>{esc(title)}</title>']
    if desc:
        out.append(f'<meta name="description" content="{esc(desc)}"><meta property="og:description" content="{esc(desc)}">')
    if not index:
        out.append('<meta name="robots" content="noindex,follow">')
    elif path is not None:
        out.append(f'<link rel="canonical" href="{SITE_URL}/{esc(path)}"><meta property="og:url" content="{SITE_URL}/{esc(path)}">')
    out.append(f'<meta property="og:title" content="{esc(title)}"><meta property="og:type" content="website"><meta property="og:site_name" content="Theme Park Clock">'
               f'<meta property="og:locale" content="en_GB"><meta property="og:image" content="{SITE_URL}/og-image.png">'
               '<meta name="theme-color" content="#0b1f3a"><meta name="twitter:card" content="summary_large_image">')
    if ld:
        out.append('<script type="application/ld+json">' + json.dumps(ld, ensure_ascii=False).replace("</", "<\\/") + '</script>')
    return "".join(out)


def crumbs(name, path):
    """Structured data: Theme Park Clock > this page."""
    return {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": 1, "name": "Theme Park Clock", "item": SITE_URL + "/"},
        {"@type": "ListItem", "position": 2, "name": name, "item": f"{SITE_URL}/{path}"}]}


def write_search_files(info, days, all_metrics):
    """sitemap.xml, robots.txt and the "page not found" page. The sitemap lists only lasting pages, at their preferred addresses.
    lastmod is when a page's readings last changed, and is left out where we can't say."""
    last = {}
    for d in days:
        for slug, m in all_metrics[d].items():
            last[slug] = max(last.get(slug, ""), datetime.fromisoformat(m["last_ts"]).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    newest = max(last.values(), default="")
    urls = [("", newest), ("days/today.html", newest), ("availability/index.html", newest), ("forecast/index.html", newest), ("day.html", "")]
    urls += [(f"parks/{s}.html", last.get(s, "")) for s in sorted(info)]
    uk = datetime.now(ZoneInfo("Europe/London")).date().isoformat()
    for d in days:
        if d < uk:
            urls += [(f"days/{d}.html", ""), (f"availability/{d}.html", "")]
    with open(os.path.join(OUT, "sitemap.xml"), "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                + "".join(f"<url><loc>{SITE_URL}/{esc(u)}</loc>{f'<lastmod>{m}</lastmod>' if m else ''}</url>\n" for u, m in urls) + "</urlset>\n")
    with open(os.path.join(OUT, "robots.txt"), "w", encoding="utf-8") as f:
        f.write(f"User-agent: *\nAllow: /\n\nSitemap: {SITE_URL}/sitemap.xml\n")
    with open(os.path.join(OUT, "404.html"), "w", encoding="utf-8") as f:  # shown at any address, so its links are absolute
        f.write('<!DOCTYPE html><html lang="en-GB" data-404><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                + head_meta("Page not found · Theme Park Clock", index=False) + ICON_LINKS + FONTS + f'<style>{CSS}</style></head><body><main class="wrap" style="padding-top:40px">'
                f'<div class="card"><h1>Page not found</h1><p>That page has moved or no longer exists.</p><p><a href="{BASE}">See live queue times for every attraction →</a></p></div></main>' + USAGE_JS + '</body></html>')


def page(title, hero, body, cfg, script="", body_class="", desc="", path=None, index=True, ld=None):
    built = datetime.now(timezone.utc).strftime("%-d %b %Y, %H:%M UTC")
    return f"""<!DOCTYPE html>
<html lang="en-GB"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
{head_meta(title, desc, path, index, ld)}{ICON_LINKS}{FONTS}<style>{CSS}{HOME_CSS}</style></head>
<body class="{body_class}"><header class="hero"><div class="hero-art" aria-hidden="true">{HERO_ART}</div><div class="wrap">{hero}</div></header>
<main class="wrap">{body}
<footer>{YT_LINE}{INSTALL_LINE}{ATTRIBUTION}<p>{esc(cfg.get('site_title',''))} · updated {built}</p></footer></main>
{HOME_JS}{script}{POP_CLOSE_JS}{INSTALL_JS}{FRESH_JS}{PULL_JS}{USAGE_JS}</body></html>"""


# Shared chart helpers (plain JS, no Python formatting)
CHART_HELPERS = """
/* readings more than 40 minutes apart: nobody was collecting, so leave a hole in the lines: a point every 15 minutes holding
   undefined (null means a ride was closed) */
const holes=P=>{const M=t=>+t.slice(0,2)*60+ +t.slice(3,5),out=[];P.forEach((p,i)=>{
  if(i&&M(p[0])-M(P[i-1][0])>40)for(let t=M(P[i-1][0])+15;t<M(p[0])-7;t+=15)out.push([String(Math.floor(t/60)).padStart(2,'0')+':'+String(t%60).padStart(2,'0'),undefined]);
  out.push(p);});return out;};
/* if the chart library can't load, only the charts go missing: without this the rest of the page's script stopped too */
if(!window.Chart){window.Chart=class{destroy(){}update(){}resize(){}};Chart.defaults={font:{}};}
const css=getComputedStyle(document.documentElement);
const c=n=>css.getPropertyValue(n).trim();
Chart.defaults.font.family="Outfit, system-ui, sans-serif";
Chart.defaults.color=c('--mute');
function fade(ctx,area,col){const g=ctx.createLinearGradient(0,area.top,0,area.bottom);
  g.addColorStop(0,col+'66');g.addColorStop(1,col+'00');return g;}
function hex(col){if(col.startsWith('#'))return col.length===4?'#'+[...col.slice(1)].map(x=>x+x).join(''):col;return '#6d3cf5';}
"""

DAY_CHART_JS = """
for(const [id,tl] of Object.entries(DATA)){
  const acc=hex(c('--accent'));
  new Chart(document.getElementById(id),{
    data:{labels:tl.map(p=>p.t),datasets:[
      {type:'line',label:'Average posted wait (min)',data:tl.map(p=>p.avg),borderColor:acc,borderWidth:3,fill:true,
       backgroundColor:ctx=>ctx.chart.chartArea?fade(ctx.chart.ctx,ctx.chart.chartArea,acc):'transparent',
       pointRadius:0,pointHoverRadius:5,tension:.35,yAxisID:'y',order:1},
      {type:'line',label:'Temperature (°C)',data:tl.map(p=>p.temp),borderColor:c('--warm'),backgroundColor:c('--warm'),
       borderWidth:2,borderDash:[5,5],pointRadius:0,tension:.35,yAxisID:'y2',order:2},
      {type:'bar',label:'Rain next hour (mm)',data:tl.map(p=>p.rain),backgroundColor:c('--rain')+'99',borderRadius:4,yAxisID:'y3',order:3}
    ]},
    options:{maintainAspectRatio:false,interaction:{mode:'index',intersect:false},
      plugins:{legend:{position:'bottom',labels:{usePointStyle:true,pointStyle:'circle',boxWidth:8,padding:16}},
        tooltip:{backgroundColor:'rgba(27,23,54,.92)',padding:12,cornerRadius:10,titleFont:{weight:'700'}}},
      scales:{x:{ticks:{maxTicksLimit:12},grid:{display:false}},
        y:{beginAtZero:true,title:{display:true,text:'minutes'},grid:{color:c('--line')},border:{display:false}},
        y2:{position:'right',title:{display:true,text:'°C'},grid:{display:false},border:{display:false}},
        y3:{display:false,beginAtZero:true,suggestedMax:4}}}
  });
}
"""

SPARK_JS = """
for(const [id,s] of Object.entries(SPARKS)){
  const col=hex(c('--'+s.lv));
  new Chart(document.getElementById(id),{type:'line',
    data:{labels:s.v.map((_,i)=>i),datasets:[{data:s.v,borderColor:col,borderWidth:2,pointRadius:0,tension:.4,fill:true,
      backgroundColor:ctx=>ctx.chart.chartArea?fade(ctx.chart.ctx,ctx.chart.chartArea,col):'transparent'}]},
    options:{maintainAspectRatio:false,animation:false,plugins:{legend:{display:false},tooltip:{enabled:false}},
      scales:{x:{display:false},y:{display:false,beginAtZero:true}}}});
}
"""


def ride_list(rides, key, unit, limit=5):
    rides = [r for r in rides if r[key] > 0]
    rides.sort(key=lambda r: -r[key])
    rides = rides[:limit]
    if not rides:
        return '<div class="empty">Nothing to show for this day.</div>'
    top = max(r[key] for r in rides)
    out = []
    for i, r in enumerate(rides, 1):
        if key == "down_min":
            colour = "var(--vbusy)"
        else:
            colour = f"var(--{level(r[key])[0]})"
        pct = max(4, round(100 * r[key] / top))
        out.append(f'<li><span class="rank">{i}</span><div><div class="name">{esc(r["ride"])}<small>{esc(r["land"])}</small></div>'
                   f'<div class="bar"><i style="width:{pct}%;background:{colour}"></i></div></div>'
                   f'<span class="val">{fmt(r[key], "", 0)}{unit}</span></li>')
    return f'<ol class="lb">{"".join(out)}</ol>'


CLOSED_LABEL = {
    "down": ("Temporary delay", "lv-vbusy", "Ran earlier today, closed now"),
    "allday": ("Closed today", "lv-busy", "Usually running, but has not opened today"),
    "notyet": ("Closed", "", "Not open at the moment"),
    "done": ("Closed for the day", "", "Ran today and has closed for the day"),
    "scheduled": ("Seasonal closure", "", "Scheduled closure: closed for the season or for maintenance"),
}
STATE_ORDER = {"open": 0, "down": 1, "allday": 2, "done": 3, "notyet": 3, "scheduled": 4}


GENERIC_AREAS = {"", "family", "thrill", "thrills", "rides", "attractions", "other", "kids", "family rides", "thrill rides"}


PARK_TZ = {}  # slug -> time zone, filled from config in main()


FIRST_REPORT_MIN = 60  # after this long with nothing since opening, the feed isn't late, it's missing


def first_report_gap(park, m):
    """From the advertised opening until the day's first queue report (Daz, 22 Dec): the attraction is open, but its rides
    have no data yet. Returns "waiting", or "silent" once the report is too late to be on its way, or None when neither applies."""
    adv = advertised_hours().get((park, park_now(park, PARK_TZ.get(park)).date().isoformat()))
    now = datetime.now(timezone.utc)
    if (m and (m.get("open_now") or m.get("frozen"))) or not (adv and adv[3].tzinfo and adv[3] <= now < adv[4]):
        return None
    if m and datetime.fromisoformat(m["last_ts"]) >= adv[3]:
        return None
    return "waiting" if now - adv[3] < timedelta(minutes=FIRST_REPORT_MIN) else "silent"


def new_day_status(park, m):
    """From 02:00 park-local time (Daz, 22 Dec: covers parks open until midnight), a park that isn't open yet shows today's
    plan instead of yesterday's closing: "Opens 10:00" or "Closed today". None when that doesn't apply."""
    if m.get("open_now"):
        return None
    tz = PARK_TZ.get(park)
    now = park_now(park, tz)
    if now.hour < 2:
        return None
    ss = park_schedule_status(park, tz)  # before today's opening, readings since 02:00 are only rides testing
    gap = first_report_gap(park, m)
    if gap:
        return {**ss, "state": gap}
    if not ss.get("known") or ss.get("state") not in ("before", "closed_today"):
        return None
    return ss


def now_html(park, m, is_latest, group=False):
    closed_now = is_latest and not m.get("open_now", True)
    is_latest = is_latest and not closed_now
    nd = new_day_status(park, m) if closed_now else None
    cells = []
    order = sorted(m["now"], key=lambda r: (STATE_ORDER.get(r["state"], 3), -r["wait"], r["ride"]))
    area = ride_area
    real = {area(r) for r in m["now"]} - {""}
    group = group and len(real) >= 2
    last_area = None
    fcs = {r["ride"]: r.get("fc_show") or {} for r in m["rides"]}
    if group:  # areas A-Z (rides with no area last), keeping the open/wait order inside each area
        order.sort(key=lambda r: (area(r) == "", area(r).lower()))
    for r in order:
        if group and area(r) != last_area:
            last_area = area(r)
            n_open = sum(1 for x in m["now"] if area(x) == last_area and x["state"] == "open")
            cells.append(f'<div class="area-h">{esc(last_area or "Other rides")}<span>{n_open} running</span></div>')
        key = esc((r["ride"] + " " + r["land"]).lower())
        href = esc("../ride.html?" + urllib.parse.urlencode({"p": park, "r": r["ride"]}))
        sm = (r.get("kind", "").capitalize() if group else r["land"])
        pop, rk = round(r.get("pop") or 0), r.get("poprank") or 0
        ordn = lambda n: f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"
        popt = (f' · <span class="popr" title="Popularity: {ordn(rk)} most popular of {r.get("poptotal")} rides here (score {pop}/100, '
                f'from its usual queues)">👥 {ordn(rk)}</span>') if rk and pop else ""
        ph = ride_photo(park, r["ride"], {x.get("land") for x in m["now"]} | {area(x) for x in m["now"]}, [x["ride"] for x in m["now"]])
        thumb = f'<img class="rthumb" src="../photos/{esc(ph["f"])}" alt="" loading="lazy">' if ph else ""
        name = f'{thumb}<div class="rn">{esc(r["ride"])}<small>{esc(sm)}{popt}</small></div>'
        if nd and r["state"] != "scheduled":  # a new day: today's planned opening, not yesterday's closing
            label, tip = ((f'Opens {nd["hours"][:5]}', f'Planned opening today {nd["hours"]}') if nd["state"] == "before"
                          else ("No data yet", "Open now, waiting for the first queue report") if nd["state"] == "waiting"
                          else ("No live data", "Advertised open, but the live feeds have sent nothing today") if nd["state"] == "silent"
                          else ("Closed today", "The attraction isn't open today" + (f'; opens {nd["next"]}' if nd.get("next") else "")))
            cells.append(f'<a class="ride shut" href="{href}" data-n="{key}" data-r="{esc(r["ride"])}" title="{esc(tip)}">{name}<span class="w tag"{' data-wo="No data yet"' if nd["state"] == "before" else ""}>{label}</span></a>')
        elif r["state"] == "open" and closed_now:  # the park has closed: every ride is closed for the day
            label, cls, tip = CLOSED_LABEL["done"]
            cells.append(f'<a class="ride shut" href="{href}" data-n="{key}" data-r="{esc(r["ride"])}" title="{esc(tip)}">{name}<span class="w tag {cls}">{label}</span></a>')
        elif r["state"] == "open":
            lv = ride_level(r["wait"], r.get("ravg"))
            w = f'{r["wait"]}<small>min</small>' if r["wait"] > 0 else "Walk on"
            nx = fcs.get(r["ride"], {}).get(f"{(int(m['last'][:2]) + 1) % 24:02d}") if is_latest and r["wait"] else None
            nx = r5(nx) if nx is not None else None
            if nx is not None and abs(nx - r["wait"]) >= 5:
                up = nx > r["wait"]
                name = name.replace("</small></div>", f' · <span class="trend {"up" if up else "dn"}" title="Our forecast for the next hour, adjusted to today\'s queues so far">'
                                    f'{"↑" if up else "↓"} ~{nx} min next hour</span></small></div>')
            fh = fcs.get(r["ride"], {}).get(m["last"][:2]) if group and is_latest else None  # our forecast for this hour, next to the actual queue
            chip = f'<span class="w{"" if r["wait"] > 0 else " tag"} lv-{lv}">{w}</span>'
            if fh is not None:
                chip = f'<span class="wf">{chip}<small>forecast {r5(fh)}</small></span>'
            cells.append(f'<a class="ride" href="{href}" data-n="{key}" data-r="{esc(r["ride"])}">{name}{chip}</a>')
        else:
            label, cls, tip = CLOSED_LABEL.get(r["state"], CLOSED_LABEL["notyet"])
            if r["state"] == "allday" and is_latest:
                label = "Not opened"
            shut = " shut" if r["state"] in ("notyet", "scheduled", "done") else ""
            cells.append(f'<a class="ride{shut}" href="{href}" data-n="{key}" data-r="{esc(r["ride"])}" title="{esc(tip)}">{name}<span class="w tag {cls}">{label}</span></a>')
    counts = defaultdict(int)
    for r in m["now"]:
        counts[r["state"]] += 1
    bits = [f'{counts["open"]} running'] if not closed_now else [f'{counts["open"]} were running at the last reading']
    if nd:  # yesterday's delays and non-openers don't carry into a new day
        bits = [f'{counts["open"] + counts["down"] + counts["allday"] + counts["done"] + counts["notyet"]} rides' + (f'<span data-wo=", first queue report due soon"> open at {nd["hours"][:5]}</span>' if nd["state"] == "before" else
                                                                                                               ", first queue report due soon" if nd["state"] == "waiting" else "")]
    if not nd and counts["down"]:
        bits.append(f'<span class="tx-vbusy">{counts["down"]} with temporary delay</span>')
    if not nd and counts["allday"]:
        bits.append(f'<span class="tx-busy">{counts["allday"]} not opened today</span>')
    if counts["scheduled"]:
        bits.append(f'{counts["scheduled"]} seasonal closure{"s" if counts["scheduled"] != 1 else ""}')
    if group:  # sort buttons on attraction pages (Daz, 22 Dec: 8 most popular first, then "Show all")
        att = {r["ride"]: f'data-rk="{r.get("poprank") or 999}" data-w="{r["wait"] if r["state"] == "open" and not closed_now else 999}" data-off="{int(r["state"] == "scheduled")}" ' for r in order}
        cells = [re.sub(r'data-r="([^"]*)"', lambda x: att.get(html.unescape(x[1]), "") + x[0], c, count=1) for c in cells]
    title = ("Current Queue Times" if is_latest else
             f'<span class="badge lv-none" data-wo="Open now" data-wc="badge lv-quiet">Not yet open today</span> <span data-wo="No data yet">Opens at {nd["hours"][:5]}</span>' if nd and nd["state"] == "before" else
             '<span class="badge lv-quiet">Open now</span> No data yet' if nd and nd["state"] == "waiting" else
             '<span class="badge lv-none">No live data</span>' if nd and nd["state"] == "silent" else
             '<span class="badge lv-none">Closed today</span>' + (f' Opens {esc(nd["next"])}' if nd.get("next") else "") if nd else
             '<span class="badge lv-none">Park closed</span> Closed for the day' if closed_now else "Last reading of the day")
    asof = f'As of {m["last"]} local time<span class="age"></span><br>'
    if nd:  # the last reading was before today's opening
        asof = "" if nd["state"] == "waiting" else f'<span data-wo="">{asof}</span>'
    key_note = ('<span style="font-size:12px">Colours compare each ride with the worst queue we\'ve seen on it: red is near its worst, '
                'green is under a quarter of it. 👥 is the popularity rank (1st = the most popular ride here).</span>')
    sorts = more = ""
    if group:
        sorts = ('<div class="chips nowsort" hidden><button type="button" class="chipbtn on" data-s="pop">Popular</button>'
                 '<button type="button" class="chipbtn" data-s="short">Shortest</button>'
                 + ('<button type="button" class="chipbtn" data-s="area">By area</button>' if last_area is not None else "") + '</div>')
        more = (f'<button type="button" class="showall" hidden>Show all {len(order)} rides</button>'
                f'<details class="sf"><summary>What the colours mean</summary><p class="sub">{key_note}</p></details>')
    return f"""<div class="now"><div class="now-head"><div><h3><span class="live{'' if is_latest else ' stale'}" data-ts="{esc(m['last_ts'])}"></span>{title}</h3>
<div class="sub">{asof}{' · '.join(bits)}{"" if group else "<br>" + key_note}</div></div>
<input type="search" placeholder="Find a ride…" aria-label="Find a ride" data-filter="{esc(park)}"></div>{sorts}
<div class="rides" id="now-{esc(park)}">{''.join(cells)}</div>{more}</div>"""


TIP_JS = r"""
(function(){
  const TD={};document.querySelectorAll('script.tipdata').forEach(s=>{try{TD[s.dataset.sec]=JSON.parse(s.textContent);}catch(e){}});
  const pop=document.createElement('div');pop.className='tilepop';pop.innerHTML='<h4></h4><div class="tp-sub"></div><div class="tp-chart"><canvas></canvas></div>';
  document.body.appendChild(pop);let ch=null,hideT=null;
  const LVc=w=>c('--'+(w<15?'quiet':w<25?'moderate':w<40?'busy':'vbusy'));
  const acc=()=>hex(c('--accent'));
  const base=(y)=>({maintainAspectRatio:false,animation:{duration:250},plugins:{legend:{display:false},tooltip:{backgroundColor:'rgba(27,23,54,.92)'}},
    scales:{x:{grid:{display:false},ticks:{maxTicksLimit:8,font:{size:10}}},y:{beginAtZero:true,grid:{color:c('--line')},border:{display:false},ticks:{font:{size:10}},title:{display:!!y,text:y||''}}}});
  const line=(lab,data,col,y)=>({type:'line',data:{labels:lab,datasets:[{data,borderColor:col,borderWidth:2.5,pointRadius:0,tension:.3,cubicInterpolationMode:'monotone',fill:true,spanGaps:false,
    backgroundColor:x=>x.chart.chartArea?fade(x.chart.ctx,x.chart.chartArea,col):'transparent'}]},options:base(y)});
  const hbar=(rows,unit)=>{const o=base(unit);o.indexAxis='y';o.scales.y.ticks={font:{size:10},callback:function(v){const l=this.getLabelForValue(v);return l.length>22?l.slice(0,21)+'…':l;}};o.scales.y.grid={display:false};o.scales.y.title={display:false};o.scales.x.title={display:true,text:unit,font:{size:10}};
    o.scales.x.grid={color:c('--line')};return {type:'bar',data:{labels:rows.map(r=>r[0]),datasets:[{data:rows.map(r=>r[1]),backgroundColor:rows.map(r=>unit==='min down'?c('--vbusy'):LVc(r[1])),borderRadius:4}]},options:o};};
  function spec(k,d,el){
    const tl=holes(d.tl),lab=tl.map(p=>p[0]);
    if(k==='avg')return ['Average wait through the day','Across every open ride, every 15 minutes',line(lab,tl.map(p=>p[1]),acc(),'min')];
    if(k==='peak'){const cfg=line(lab,tl.map(p=>p[1]),acc(),'min');const i=lab.indexOf(d.peak[0]);
      cfg.data.datasets[0].pointRadius=lab.map((_,j)=>j===i?6:0);cfg.data.datasets[0].pointBackgroundColor=c('--vbusy');
      return ['Peak at '+d.peak[0],'Average wait across the park, with the peak marked',cfg];}
    if(k==='quiet'){const h=Object.keys(d.hourly);const v=h.map(x=>d.hourly[x]);const mn=Math.min(...v.filter(x=>x>0));
      return ['Average wait by hour','Green is the quietest hour',{type:'bar',data:{labels:h.map(x=>x+':00'),datasets:[{data:v,borderRadius:4,
        backgroundColor:v.map(x=>x===mn?c('--quiet'):c('--accent')+'99')}]},options:base('min')}];}
    if(k==='busy'){if(!d.top_avg.length)return null;return ['Busiest rides today','Average posted wait while running',hbar(d.top_avg,'min')];}
    if(k==='down'){if(!d.down.length)return ['No temporary delays','Every ride that opened has stayed running today',null];
      return ['Time in temporary delay','Minutes each ride was down after opening',hbar(d.down,'min down')];}
    if(k==='wx'){const t=tl.map(p=>p[2]),r=tl.map(p=>p[3]);if(!t.some(x=>x!=null))return null;
      const o=base('°C');o.scales.y.beginAtZero=false;o.scales.y2={position:'right',beginAtZero:true,suggestedMax:3,grid:{display:false},ticks:{font:{size:10}},title:{display:true,text:'mm'}};
      return ['Weather through the day','Temperature and rain forecast for the next hour',{data:{labels:lab,datasets:[
        {type:'line',data:t,borderColor:c('--warm'),borderWidth:2.5,pointRadius:0,tension:.3,yAxisID:'y'},
        {type:'bar',data:r,backgroundColor:c('--rain')+'aa',borderRadius:3,yAxisID:'y2'}]},options:o}];}
    if(k==='thrill'||k==='family'){
      /* the ride the tile shows now (the page may have re-picked it for this visitor's favourites and ridden list) */
      const v=el&&el.querySelector('.v'),n=v?v.textContent.replace(/^★\s*/,'').trim():d.picks[k];
      const title=k==='thrill'?'Thrill seekers':'Families';
      if(!n||n==='–')return [title,'A ride is recommended here while the attraction is open and rides are running.',null];
      let sr=d.rides[n]&&d.rides[n].s,fc=null;
      {const RT=window.QT_RT||{};for(const p in RT)if(RT[p][n]){sr=sr||RT[p][n].s;fc=RT[p][n].fc||null;break;}}
      if(!sr||!sr.length)return [n,'No queue readings for it yet today.',null];
      /* actual queue (solid) and the forecast for the whole day (dashed), on one time axis */
      sr=holes(sr);const lab=sr.map(p=>p[0]);
      if(fc){const lastH=+lab[lab.length-1].slice(0,2),firstH=+lab[0].slice(0,2);
        Object.keys(fc).map(Number).filter(h=>h>lastH).sort((a,b)=>a-b).forEach(h=>lab.push(String(h).padStart(2,'0')+':00'));
        Object.keys(fc).map(Number).filter(h=>h<firstH).sort((a,b)=>b-a).forEach(h=>lab.unshift(String(h).padStart(2,'0')+':00'));}
      const off=lab.indexOf(sr[0][0]),act=lab.map((t,i)=>i>=off&&i-off<sr.length?sr[i-off][1]:null);
      const r5=v=>Math.round(v/5+1e-7)*5,nf=t=>{const h=t.slice(0,2);if(fc[h]!=null)return r5(fc[h]);let b=null;Object.keys(fc).forEach(k=>{if(b===null||Math.abs(+k-+h)<Math.abs(+b-+h))b=k;});return b===null?null:r5(fc[b]);};
      const cfg=line(lab,act,acc(),'min');cfg.data.datasets[0].label='Queue (actual)';
      if(fc)cfg.data.datasets.push({type:'line',label:'Queue (forecast)',data:lab.map(nf),borderColor:acc(),borderDash:[5,4],borderWidth:2,pointRadius:0,tension:.3,spanGaps:true,fill:false});
      cfg.options.plugins.tooltip.callbacks={label:x=>x.raw==null?null:x.dataset.label+': '+x.raw+' min'};cfg.options.interaction={mode:'index',intersect:false};
      const sw=(dash,l)=>`<span><svg width="22" height="8" aria-hidden="true"><line x1="1" y1="4" x2="21" y2="4" stroke="${acc()}" stroke-width="3" stroke-linecap="round"${dash?' stroke-dasharray="5 4"':''}/></svg>${l}</span>`;
      return [n,'Its posted wait today. Gaps are times it was not running.'+(fc?' The dashed line is our forecast for the whole day.':''),cfg,
        '<div class="lleg">'+sw(0,'Queue (actual)')+(fc?sw(1,'Queue (forecast)'):'')+'</div>'];}
    return null;}
  function show(el){const d=TD[el.dataset.sec];if(!d)return;const sp=spec(el.dataset.tip,d,el);if(!sp)return;clearTimeout(hideT);
    pop.querySelector('h4').textContent=sp[0];pop.querySelector('.tp-sub').textContent=sp[1];if(sp[3])pop.querySelector('.tp-sub').insertAdjacentHTML('beforeend',sp[3]);
    const box=pop.querySelector('.tp-chart');box.style.display=sp[2]?'':'none';
    pop.classList.add('on');const r=el.getBoundingClientRect(),w=pop.offsetWidth;
    let left=r.left+window.scrollX+r.width/2-w/2;left=Math.max(8,Math.min(left,document.documentElement.clientWidth-w-8));
    pop.style.left=left+'px';pop.style.top=(r.bottom+window.scrollY+8)+'px';
    if(ch){ch.destroy();ch=null;}if(sp[2])ch=new Chart(pop.querySelector('canvas'),sp[2]);}
  function hide(){hideT=setTimeout(()=>{pop.classList.remove('on');if(ch){ch.destroy();ch=null;}},120);}
  /* mouse: hover opens the card. Touch: a tap opens it and a tap anywhere closes it (no mouseleave, which iOS fires
     as soon as the card slides up under the finger, so the card used to flash and vanish) */
  const HOVER=matchMedia('(hover:hover)').matches&&!document.documentElement.classList.contains('touch');
  document.querySelectorAll('.tile[data-tip]').forEach(el=>{
    if(HOVER){el.addEventListener('mouseenter',()=>show(el));el.addEventListener('mouseleave',hide);}
    else el.addEventListener('click',()=>{if(pop.classList.contains('on')&&pop.dataset.k===el.dataset.tip+el.dataset.sec){pop.classList.remove('on');return;}show(el);pop.dataset.k=el.dataset.tip+el.dataset.sec;});});
})();
"""

RIDE_TIP_JS = r"""
(function(){
  const RT={};document.querySelectorAll('script.ridetips').forEach(s=>{try{RT[s.dataset.park]=JSON.parse(s.textContent);}catch(e){}});window.QT_RT=RT;
  const pop=document.createElement('div');pop.className='tilepop';pop.innerHTML='<h4></h4><div class="tp-sub"></div><div class="tp-chart"><canvas></canvas></div><div class="tp-foot"></div>';
  document.body.appendChild(pop);let ch=null,t=null;
  function show(el){const box=el.closest('.rides');if(!box)return;const park=box.id.replace(/^now-/,'');const name=el.querySelector('.rn').firstChild.textContent.trim();
    const d=(RT[park]||{})[name];clearTimeout(t);
    pop.querySelector('h4').textContent=name;
    if(!d){pop.querySelector('.tp-sub').textContent='It has not run today, so there is no queue history yet.';pop.querySelector('.tp-chart').style.display='none';pop.querySelector('.tp-foot').innerHTML='';}
    else{pop.querySelector('.tp-chart').style.display='';
      const A=hex(c('--accent')),sw=(dash,lab)=>`<span><svg width="22" height="8" aria-hidden="true"><line x1="1" y1="4" x2="21" y2="4" stroke="${A}" stroke-width="3" stroke-linecap="round"${dash?' stroke-dasharray="5 4"':''}/></svg>${lab}</span>`;
      pop.querySelector('.tp-sub').innerHTML='Posted wait through today.<div class="lleg">'+sw(0,'Queue (actual)')+(d.fc?sw(1,'Queue (forecast)'):'')+'<span><i style="display:inline-block;width:12px;height:10px;background:'+c('--vbusy')+'55;border-radius:2px;margin-right:5px"></i>Not running</span></div>';
      const avc=d.av==null?'':d.av>=95?'quiet':d.av>=85?'moderate':d.av>=70?'busy':'vbusy';
      pop.querySelector('.tp-foot').innerHTML=`<span>Availability <b class="tx-${avc}">${d.av==null?'–':d.av+'%'}</b></span><span>Temporary delay <b>${d.down} min</b></span><span>Avg <b>${Math.round(d.avg)} min</b> · peak <b>${d.max} min</b></span>`;
      const S=holes(d.s),lab=S.map(p=>p[0]);
      if(d.fc&&lab.length){const lastH=+lab[lab.length-1].slice(0,2),firstH=+lab[0].slice(0,2);  /* stretch the axis over every forecast hour */
        Object.keys(d.fc).map(Number).filter(h=>h>lastH).sort((a,b)=>a-b).forEach(h=>lab.push(String(h).padStart(2,'0')+':00'));
        Object.keys(d.fc).map(Number).filter(h=>h<firstH).sort((a,b)=>b-a).forEach(h=>lab.unshift(String(h).padStart(2,'0')+':00'));}
      const off=lab.indexOf(S[0][0]),w=lab.map((t,i)=>i>=off&&i-off<S.length?S[i-off][1]:null);
      const nf=(F,t,r5=v=>Math.round(v/5+1e-7)*5)=>{if(!F)return null;const h=t.slice(0,2);if(F[h]!=null)return r5(F[h]);const ks=Object.keys(F);if(!ks.length)return null;let b=ks[0];ks.forEach(k=>{if(Math.abs(+k-+h)<Math.abs(+b-+h))b=k;});return r5(F[b]);};const fcl=d.fc?lab.map(t=>nf(d.fc,t)):null;
      const top=Math.max(5,...w.filter(x=>x!=null),...(fcl||[]).filter(x=>x!=null));
      if(ch){ch.destroy();ch=null;}
      ch=new Chart(pop.querySelector('canvas'),{data:{labels:lab,datasets:[
        {type:'line',label:'Posted wait',data:w,borderColor:hex(c('--accent')),borderWidth:2.5,pointRadius:0,tension:.3,cubicInterpolationMode:'monotone',spanGaps:false,fill:true,
         backgroundColor:x=>x.chart.chartArea?fade(x.chart.ctx,x.chart.chartArea,hex(c('--accent'))):'transparent'},
        ...(fcl?[{type:'line',label:'Forecast',data:fcl,borderColor:hex(c('--accent')),borderDash:[5,4],borderWidth:2,pointRadius:0,tension:.3,spanGaps:true,fill:false}]:[]),
        {type:'bar',label:'Not running',data:w.map((v,i)=>v===null&&i>=off&&i-off<S.length?top:null),backgroundColor:c('--vbusy')+'55',barPercentage:1,categoryPercentage:1}]},
        options:{maintainAspectRatio:false,animation:{duration:200},plugins:{legend:{display:false},tooltip:{callbacks:{label:x=>x.dataset.label==='Not running'?'Not running':x.raw==null?null:x.dataset.label+': '+x.raw+' min'}}},
          scales:{x:{grid:{display:false},ticks:{maxTicksLimit:7,font:{size:10}}},y:{beginAtZero:true,max:Math.ceil(top/5)*5,grid:{color:c('--line')},border:{display:false},ticks:{font:{size:10}}}}}});}
    pop.classList.add('on');const r=el.getBoundingClientRect(),pw=pop.offsetWidth;
    let left=r.left+window.scrollX+r.width/2-pw/2;left=Math.max(8,Math.min(left,document.documentElement.clientWidth-pw-8));
    let top=r.bottom+window.scrollY+8;if(r.bottom+pop.offsetHeight+16>window.innerHeight)top=r.top+window.scrollY-pop.offsetHeight-8;
    pop.style.left=left+'px';pop.style.top=top+'px';}
  function hide(){t=setTimeout(()=>{pop.classList.remove('on');if(ch){ch.destroy();ch=null;}},100);}
  if(window.matchMedia('(hover:hover)').matches)document.querySelectorAll('.rides a.ride').forEach(el=>{el.addEventListener('mouseenter',()=>show(el));el.addEventListener('mouseleave',hide);});
})();
"""


NOW_JS = """
document.querySelectorAll('input[data-filter]').forEach(inp=>inp.addEventListener('input',()=>{
  const q=inp.value.trim().toLowerCase();
  document.querySelectorAll('#now-'+inp.dataset.filter+' .ride').forEach(el=>{el.style.display=el.dataset.n.includes(q)?'':'none';});
  document.querySelectorAll('#now-'+inp.dataset.filter+' .area-h').forEach(h=>{let e=h.nextElementSibling,any=false;
    while(e&&!e.classList.contains('area-h')){if(e.style.display!=='none')any=true;e=e.nextElementSibling;}h.style.display=any?'':'none';});
}));
document.querySelectorAll('.live[data-ts]').forEach(dot=>{
  if(dot.classList.contains('stale'))return;
  const mins=Math.round((Date.now()-new Date(dot.dataset.ts))/60000);
  const age=dot.closest('.now').querySelector('.age');
  if(mins>45){dot.classList.add('stale');age.textContent=' · no update for '+(mins>=120?Math.round(mins/60)+' hours':mins+' min')+', the park may be closed';}
  else age.textContent=' · updated '+(mins<=1?'just now':mins+' min ago')+', refreshes every 15 min';
});
"""


def best_pick(m, kind):
    """Same rule as the home page: shortest wait, small bonus when below its usual wait."""
    c = [r for r in m["now"] if r["state"] == "open" and r.get("kind") == kind and not r.get("nopick")]
    if not c:
        return None
    # short queue first; bonus when it's below its usual wait, and for popular rides (up to 15 min for the most popular)
    return min(c, key=lambda r: (r["wait"] - 0.3 * max(0, r.get("typ", 0) - r["wait"]) - 0.15 * r.get("pop", 0), r["wait"]))


def park_section(park, m, cid, is_latest):
    """An attraction's day on its own page: the pieces, for park_page to put in its cards. (Day pages have their own, shorter version: day_page.)"""
    lv, _ = level(m["avg_wait"])
    temp = (f'{fmt(m["temp_min"],"°",0)} – {fmt(m["temp_max"],"°C",0)}'
            if m["temp_min"] is not None else "–")
    fcr = [r for r in m["rides"] if r.get("fc_avg") is not None and r["avg"]]
    fc_sub, pf = "across open rides", None
    if fcr and m["avg_wait"] and statistics.mean(r["avg"] for r in fcr):
        # forecast for the park average: the actual average scaled by forecast ÷ actual on the rides we could forecast
        pf = m["avg_wait"] * statistics.mean(r["fc_avg"] for r in fcr) / statistics.mean(r["avg"] for r in fcr)
        fc_sub = f'across open rides · forecast {r5(pf)} min'

    tiles = [
        ("⏱️", "Average wait", f'<span class="tx-{lv}">{fmt(m["avg_wait"], " min", 0)}</span>', fc_sub),
        ("🔥", "Peak", fmt(m["peak_wait"], " min", 0), f"at {m['peak_time']}"),
        ("🌙", "Quietest hour", f"{m['quiet_hour']}:00" if m["quiet_hour"] else "–",
         f"busiest {m['busy_hour']}:00" if m["busy_hour"] else "needs a few hours of data"),
        ("🎢", "Busiest ride", f'<span style="font-size:17px">{esc(m["busiest_ride"] or "–")}</span>', ""),
        ("🔧", "Temporary delays", str(m["rides_with_downtime"]), f"{m['total_downtime_min']} ride-minutes down"),
        ("🌦️", "Weather", temp, f"rain {fmt(m['rain_mm'],' mm',1)} · wind {fmt(m['wind_max'],' m/s',0)}"),
    ]
    live = is_latest and m.get("open_now", True)
    picks = []
    for kind, icon, title in (("thrill", "⚡", "Thrill seekers: head to"), ("family", "👨‍👩‍👧", "Families: head to")):
        b = best_pick(m, kind) if live else None
        if b:
            usual = f" · usually {r5(b['typ'])} min" if b.get("typ", 0) > b["wait"] + 4 else ""
            picks.append((icon, title, esc(b["ride"]),
                          f'<span class="chip lv-{ride_level(b["wait"], b.get("ravg"))}">{b["wait"]} min</span>{usual}'
                          if b["wait"] else f'<span class="chip lv-quiet">walk on</span>{usual}', True))
        else:
            picks.append((icon, title, "–", "no rides open right now" if live else "shown while the park is open", True))
    tiles = [(ic, k, v, s_, False) for ic, k, v, s_ in tiles] + picks
    keys = ["avg", "peak", "quiet", "busy", "down", "wx", "thrill", "family"]
    tiles_html = "".join(
        f'<div class="tile{" pick" if pk else ""}" data-tip="{key}" data-sec="{cid}"><div class="k"><span class="ic">{ic}</span>{k}</div><div class="v">{v}</div><div class="s">{s_}</div></div>'
        for (ic, k, v, s_, pk), key in zip(tiles, keys) if not pk)
    by_name = {r["ride"]: r for r in m["rides"]}
    pick_names = {}
    for kind in ("thrill", "family"):
        b = best_pick(m, kind) if live else None
        if b and b["ride"] in by_name:
            pick_names[kind] = b["ride"]
    hourly = defaultdict(list)
    for p in m["timeline"]:
        hourly[p["t"][:2]].append(p["avg"])
    tipdata = {
        "tl": [[p["t"], p["avg"], p["temp"], p["rain"], p.get("pct")] for p in m["timeline"]],
        "hourly": {h: round(statistics.mean(v), 1) for h, v in sorted(hourly.items())},
        "peak": [m["peak_time"], m["peak_wait"]],
        "top_max": [[r["ride"], r["max"]] for r in sorted(m["rides"], key=lambda r: -r["max"])[:6] if r["max"]],
        "top_avg": [[r["ride"], r["avg"]] for r in m["rides"][:6] if r["avg"]],
        "down": [[r["ride"], r["down_min"]] for r in sorted(m["rides"], key=lambda r: -r["down_min"]) if r["down_min"]][:8],
        "rides": {n: {"s": by_name[n]["series"], "avg": by_name[n]["avg"]} for n in
                  {*pick_names.values(), *([m["busiest_ride"]] if m["busiest_ride"] in by_name else [])}},
        "picks": pick_names, "busiest": m["busiest_ride"],
    }
    ridetips = {r["ride"]: {"s": r["series"], "av": round(min(100, 100 * r["open_min"] / r["possible_min"])) if r["possible_min"] else None,
                            "down": r["down_min"], "avg": r["avg"], "max": r["max"], **({"fc": r["fc_show"]} if r.get("fc_show") else {})} for r in m["rides"]}
    tiles_html += f'<script type="application/json" class="ridetips" data-park="{esc(park)}">{json.dumps(ridetips).replace("</", "<\\/")}</script>'
    tiles_html += f'<script type="application/json" class="tipdata" data-sec="{cid}">{json.dumps(tipdata).replace("</", "<\\/")}</script>'
    rows = "".join(
        f'<tr><td>{esc(r["ride"])}</td><td>{esc(r["land"])}</td>'
        f'<td class="n"><span class="chip lv-{level(r["avg"])[0] if r["avg"] else "none"}">{fmt(r["avg"],"",0)}</span></td>'
        f'<td class="n">{r["max"]}</td><td class="n">{r["down_min"] or ""}</td></tr>'
        for r in m["rides"])
    every = (f'<details class="sf"><summary>Every ride today ({len(m["rides"])})</summary><div class="tablewrap">'
             '<table><thead><tr><th>Ride</th><th>Area</th><th class="n">Avg wait</th><th class="n">Max</th><th class="n">Down (min)</th></tr></thead>'
             f'<tbody>{rows}</tbody></table></div></details>')
    longest = f'<div class="lbcard"><h3>🎢 Longest average queues today</h3>{ride_list(m["rides"], "avg", " min")}</div>'
    delays = f'<div class="lbcard"><h3>🔧 Most time in temporary delay</h3>{ride_list(m["rides"], "down_min", " min")}</div>'
    now = now_html(park, m, is_latest, True)
    return {"tiles": tiles_html, "now": now, "longest": longest, "delays": delays, "every": every, "weather": temp, "fc": pf}


HISTORY_JS = """
if(HIST.length){
  const el=document.getElementById('hist');
  new Chart(el,{type:'bar',data:{labels:HIST.map(h=>h.l),datasets:[
    {label:'Average posted wait (min)',data:HIST.map(h=>h.avg),backgroundColor:HIST.map(h=>c('--'+h.lv)),borderRadius:6,order:2},
    {type:'line',label:'Peak (min)',data:HIST.map(h=>h.peak),borderColor:hex(c('--accent')),backgroundColor:hex(c('--accent')),pointRadius:3,tension:.3,order:1}]},
    options:{maintainAspectRatio:false,interaction:{mode:'index',intersect:false},
      plugins:{legend:{position:'bottom',labels:{usePointStyle:true,pointStyle:'circle',boxWidth:8,padding:16}},
        tooltip:{backgroundColor:'rgba(27,23,54,.92)',padding:12,cornerRadius:10}},
      scales:{x:{grid:{display:false}},y:{beginAtZero:true,title:{display:true,text:'minutes'},grid:{color:c('--line')},border:{display:false}}},
      onClick:(e,els)=>{if(els.length)location.href='../days/'+HIST[els[0].index].d+'.html#'+SLUG;}}});
}
"""


def mini_map(slug, info, labels):
    """Close-up map around one park, with other tracked parks nearby."""
    mp = load_map()
    p = info.get(slug)
    if not mp or not p:
        return ""
    x, y = project(mp, p["lat"], p["lon"])
    w, h = 130, 150
    vb = f"{x - w / 2:.1f} {y - h / 2:.1f} {w} {h}"
    ctry = country_of(p)
    win = (x - w, y - h, x + w, y + h)
    paths = "".join(f'<path class="land{" home" if name.split("~")[0] == ctry else ""}" d="{d}"/>' for name, d in mp["countries"].items()
                    if (lambda b: b[0] < win[2] and b[2] > win[0] and b[1] < win[3] and b[3] > win[1])(path_bbox(d)))
    near = []
    for s2, q in info.items():
        if s2 == slug:
            continue
        qx, qy = project(mp, q["lat"], q["lon"])
        if abs(qx - x) < w / 2 and abs(qy - y) < h / 2:
            near.append(f'<a href="{esc(s2)}.html"><circle class="odot" cx="{qx}" cy="{qy}" r="2.2"/>'
                        f'<text class="olbl" x="{qx + 3.5}" y="{qy + 1.5}">{esc(labels.get(s2, s2))}</text></a>')
    return f"""<svg class="mini" viewBox="{vb}" preserveAspectRatio="xMidYMid slice" role="img" aria-label="Map showing where {esc(p['label'])} is">
{paths}{''.join(near)}<circle class="mring" cx="{x}" cy="{y}" r="7"/><circle class="mdot" cx="{x}" cy="{y}" r="3.6"/>
<text class="mlbl" x="{x}" y="{y - 7}" text-anchor="middle">{esc(p['label'])}</text></svg>"""


MINI_CSS = """
.chips{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.chipbtn{font:inherit;font-size:13px;font-weight:600;padding:5px 11px;border-radius:999px;border:1px solid var(--line);background:var(--soft);color:var(--ink);cursor:pointer}
.chipbtn:hover{border-color:var(--accent)}.chipbtn.on{background:var(--accent);border-color:var(--accent);color:#fff}
.hero select{font:inherit;font-size:14px;font-weight:600;color:#fff;background:rgba(255,255,255,.16);border:1px solid rgba(255,255,255,.28);border-radius:999px;padding:6px 12px}
.hero select option{color:#0f1e33}
.wide .wrap{max-width:1440px}
.park-wrap{display:grid;grid-template-columns:1fr;gap:18px}
.park-wrap>.card,.park-wrap>div>.card{margin:18px 0 0}
@media(min-width:1240px){.park-wrap{grid-template-columns:280px minmax(0,1fr)}.minimap{position:sticky;top:16px;align-self:start}}
.minimap{padding:0!important;overflow:hidden}
.minimap svg.mini{display:block;width:100%;height:300px;background:color-mix(in srgb,var(--rain) 14%,var(--card))}
.mini .land{fill:var(--line);stroke:var(--card);stroke-width:.4}
.mini .land.home{fill:color-mix(in srgb,var(--accent) 22%,var(--soft))}
.mini .mdot{fill:var(--accent2);stroke:#fff;stroke-width:1.2}
.mini .mring{fill:none;stroke:var(--accent2);stroke-width:1.2;animation:mring 1.6s ease-out infinite;transform-origin:center;transform-box:fill-box}
@keyframes mring{0%{opacity:.9;transform:scale(.5)}100%{opacity:0;transform:scale(1.6)}}
.mini .mlbl{font-size:5.5px;font-weight:800;fill:var(--ink);paint-order:stroke;stroke:var(--card);stroke-width:1.6px}
.mini .odot{fill:var(--mute);stroke:#fff;stroke-width:.7}
.mini .olbl{font-size:3.8px;font-weight:600;fill:var(--mute);paint-order:stroke;stroke:var(--card);stroke-width:1px}
.minimap .facts{padding:14px 16px}
.minimap .facts h3{margin:0 0 6px;font-size:16px}
.minimap .facts dl{display:grid;grid-template-columns:auto 1fr;gap:4px 10px;margin:0;font-size:13.5px}
.lbcard select{font:inherit;font-size:13px;padding:4px 8px;border-radius:8px;border:1px solid var(--line);background:var(--card);color:var(--ink);max-width:100%}
.plan{list-style:none;margin:0;padding:0;display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px}
.plan li{display:grid;grid-template-columns:28px 1fr auto;gap:8px;align-items:center;background:var(--soft);border:1px solid var(--line);border-radius:12px;padding:10px}
.plan .step{width:26px;height:26px;border-radius:50%;background:linear-gradient(120deg,var(--accent),var(--accent2));color:#fff;font-weight:800;display:grid;place-items:center;font-size:13px}
.plan .pn2{font-size:14px;line-height:1.25;min-width:0}.plan .when{text-align:right}
.minimap .facts dt{color:var(--mute)}.minimap .facts dd{margin:0;font-weight:600;text-align:right}
"""


PROFILE_JS = """
/* The visitor's choices for each attraction, on this device only: stars, ridden, left out, the ride they've locked in ('go') and
   the one they last got off ('at'). They all reset once the attraction closes (Daz, 22 Dec): 'x' is when. A choice made in the
   evening is for the next opening day, so it lasts until that day's closing time. */
window.dpEnds=window.dpEnds||{}; /* attraction -> closing time of the day being planned, filled in by the plan */
window.dpFrom=window.dpFrom||{}; /* choices for a later day are kept as "attraction@date" until this time, when the day before it closes; then they become the attraction's own (Daz, 22 Dec: plan tomorrow) */
const Prof={load(){let o;try{o=JSON.parse(localStorage.getItem('qt_profile')||'{}')||{};}catch(e){return {};}
    let old=0;for(const p in o){if(!o[p].x){o[p].x=this.end(p);old=1;}else if(Date.now()>=o[p].x)delete o[p];}
    for(const p in o){const e=window.dpEnds[p];if(e>Date.now()&&o[p].x!==e&&Math.abs(o[p].x-e)<216e5){o[p].x=e;old=1;}} /* the closing time of a day planned ahead can still change */
    for(const k of Object.keys(o)){const v=o[k],i=k.indexOf('@');if(i<0||Date.now()<(v.p||0))continue;const s=k.slice(0,i),m=o[s]||{},all=c=>[...new Set((v[c]||[]).concat(m[c]||[]))]; /* its day is next now */
      o[s]={x:v.x,fav:all('fav'),no:all('no').filter(n=>!(v.fav||[]).includes(n))};delete o[k];old=1;}
    if(old)this.save(o);return o;},
  end(p){if(window.dpEnds[p]>Date.now())return window.dpEnds[p];const d=new Date();if(d.getHours()>=2)d.setDate(d.getDate()+1);d.setHours(2,0,0,0);return +d;}, /* closing time not known: 02:00, when the site's new day starts */
  save(o){try{localStorage.setItem('qt_profile',JSON.stringify(o));}catch(e){}},
  edit(p,f){const o=this.load();f(o[p]=o[p]||{x:this.end(p),...(window.dpFrom[p]?{p:window.dpFrom[p]}:{})});this.save(o);},
  list(p,k){const o=this.load();return (o[p]&&o[p][k])||[];},has(p,k,n){return this.list(p,k).includes(n);},
  toggle(p,k,n){this.edit(p,v=>{const l=v[k]||[],i=l.indexOf(n);if(i<0)l.push(n);else l.splice(i,1);v[k]=l;});},
  clear(p,k){this.edit(p,v=>{v[k]=[];});},
  one(p,k){return (this.load()[p]||{})[k]||null;},
  mark(p,k,n,a){this.edit(p,v=>{if(n)v[k]={n,a};else delete v[k];});}};
const R5=v=>Math.round(v/5+1e-7)*5; /* a queue as visitors see it: 5-minute steps, like posted queues (same as r5 in build.py) */
const FAV_BONUS=10; /* a favourite is worth about 10 minutes of queue */
/* ★ and ✓ buttons for the ride cards (Daz, 22 Dec). Every card on the page is worked out again after a tap. */
const Marks={e:s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])),
  btn(k,p,n,on,t,c,x){return `<button type="button" class="${x||'mk-b'}" data-mk="${k}" data-p="${this.e(p)}" data-n="${this.e(n)}"${x?'':` aria-pressed="${on}"`} title="${t}" aria-label="${this.e(n)}: ${t}">${c}</button>`;},
  row(p,n,ahead){const f=Prof.has(p,'fav',n),r=Prof.has(p,'ridden',n);
    return '<span class="mk">'+this.btn('fav',p,n,f,f?'starred, tap to remove the star':'star it to give it priority','★')+(ahead?'':this.btn('ridden',p,n,r,r?'ridden, tap to undo':'tick it off once ridden','✓'))+this.no(p,n)+'</span>';},
  no(p,n){const x=Prof.has(p,'no',n);return this.btn('no',p,n,x,x?'excluded from your plan, tap to put it back':'exclude it from your plan','✕');},
  changed(){if(window.myRidesChanged)window.myRidesChanged();else if(window.dayPlanAgain)window.dayPlanAgain();
    if(window.rideAgain)window.rideAgain();(window.dplBoxes||[]).forEach(f=>f());}};
document.addEventListener('click',e=>{const b=e.target.closest&&e.target.closest('[data-mk]');if(!b)return;e.preventDefault();
  const {mk,p,n}=b.dataset,box=b.closest('#dayplan,.dpl-box,#rd-best');if(mk.startsWith('clear-'))Prof.clear(p,mk.slice(6));else{Prof.toggle(p,mk,n);
    const o={no:'fav',fav:'no'}[mk];if(o&&Prof.has(p,mk,n)&&Prof.has(p,o,n))Prof.toggle(p,o,n);} /* a ride can't be starred and left out at once */
  const g=Prof.one(p,'go');if(mk==='ridden'&&g&&g.n===n){Prof.mark(p,'go');Prof.mark(p,'at',n);}if(mk==='no'&&g&&g.n===n)Prof.mark(p,'go'); /* the next ride is planned from here */
  Marks.changed();
  if(!b.isConnected){const q=box&&box.isConnected?box:document,t=[...q.querySelectorAll('.mk [data-mk]')].find(x=>x.dataset.mk===mk&&x.dataset.n===n);if(t)t.focus({preventScroll:true});}});
document.addEventListener('click',e=>{const b=e.target.closest&&e.target.closest('[data-go]');if(!b)return;e.preventDefault();
  const el=b.closest('#dayplan,.dpl-box');Prof.mark(b.dataset.p,'go',b.dataset.go,b.dataset.a?+b.dataset.a:null);Marks.changed();
  if(b.dataset.go&&el){const t=el.querySelector('.nx,.dpl-stop');if(t)t.scrollIntoView({block:'center',behavior:'smooth'});}});
/* a tap made on another page or tab counts here too */
window.addEventListener('pageshow',e=>{if(e.persisted)Marks.changed();});window.addEventListener('storage',e=>{if(e.key==='qt_profile'||e.key==='qt_plan')Marks.changed();});
"""

MYRIDES_JS = """
(function(){
  if(typeof PLAN==='undefined'||!PLAN.slug)return;const P=PLAN.slug;
  const cells=[...document.querySelectorAll('a.ride[data-r]')];if(!cells.length)return;
  const now=document.querySelector('.now');
  const bar=document.createElement('div');bar.className='mybar';now.parentNode.insertBefore(bar,now);
  function paint(){
    cells.forEach(a=>{const n=a.dataset.r;a.classList.toggle('is-fav',Prof.has(P,'fav',n));a.classList.toggle('is-ridden',Prof.has(P,'ridden',n));});
    const f=Prof.list(P,'fav').length,r=Prof.list(P,'ridden').length;
    bar.innerHTML=`<span class="sub"><strong>My rides:</strong> tap <b>★</b> to favourite a ride (your plan fits favourites in first) or <b>✓</b> once you've ridden it (it won't be recommended again). Saved on this device only, and reset when the attraction closes.</span>`+
      `<span class="mybtns">${f?`<button class="chipbtn" data-clr="fav">Clear favourites (${f})</button>`:''}${r?`<button class="chipbtn" data-clr="ridden">Clear ridden (${r})</button>`:''}</span>`;
    bar.querySelectorAll('[data-clr]').forEach(b=>b.addEventListener('click',()=>{Prof.clear(P,b.dataset.clr);Marks.changed();}));
  }
  function update(){paint();if(window.dayPlanAgain)window.dayPlanAgain();}
  cells.forEach(a=>{const k=document.createElement('span');k.className='rk';
    k.innerHTML='<i class="kf" title="Favourite: give this ride priority">★</i><i class="kr" title="Ridden: stop recommending it">✓</i>';const rn=a.querySelector('.rn');const sm=rn&&rn.querySelector('small');if(sm)rn.insertBefore(k,sm);else(rn||a).appendChild(k);
    k.addEventListener('click',e=>{e.preventDefault();e.stopPropagation();const w=e.target.closest('i');if(!w)return;
      const kf=w.classList.contains('kf');Prof.toggle(P,kf?'fav':'ridden',a.dataset.r);if(kf&&Prof.has(P,'fav',a.dataset.r)&&Prof.has(P,'no',a.dataset.r))Prof.toggle(P,'no',a.dataset.r);Marks.changed();});});
  window.myRidesChanged=update; /* so a tap shows straight away */
  update();
})();
"""

DRIVE_JS = """
(function(){
  const el=document.getElementById('drive');if(!el||!PARKPOS[0])return;
  function go(h){fetch(`https://router.project-osrm.org/route/v1/driving/${h[1].toFixed(5)},${h[0].toFixed(5)};${PARKPOS[1]},${PARKPOS[0]}?overview=false`)
    .then(r=>r.json()).then(j=>{if(j.code!=='Ok')return;const m=Math.round(j.routes[0].duration/60);
      el.textContent=`About ${m<60?m+' min':Math.floor(m/60)+' h '+String(m%60).padStart(2,'0')} from you (${Math.round(j.routes[0].distance/1609)} mi, typical traffic)`;}).catch(()=>{});}
  if(window.QTGeo)QTGeo.get(go);
})();
"""


_REP = {}

REP_LINE = ("The rating is calculated from ride availability percentages including temporary delays (35%), guest numbers "
            "(annual visitors, 25%), the offering (how many rides, with a good mix of thrill and family rides, 25%) and average "
            "queue times (15%). A is best, G is lowest.")


def reputation(sl, days, all_metrics, cfg):
    """0-100: how good a day out an attraction is, from free data. Weighted parts (re-weighted when one is missing):
    ride availability 35% (share of ride hours running, last 14 days), guest numbers 25% (annual visitors from Wikidata, log scale
    300k to 20m), the offering 25% (ride count and thrill/family mix) and average queues 15% (posted wait, last 14 days).
    A hand-entered guest rating (config "ratings": {slug: stars out of 5}) is blended 50/50 when there is one."""
    if sl not in _REP:
        n = t = 0
        avs, waits = [], []
        for d in days[-14:]:
            m = all_metrics[d].get(sl)
            if not m:
                continue
            rides = [x for x in m["now"] if x.get("kind") != "show" and not x.get("nopick")]
            n, t = max(n, len(rides)), max(t, sum(1 for x in rides if x.get("kind") == "thrill"))
            if (m.get("avail") or {}).get("pct") is not None:
                avs.append(m["avail"]["pct"])
            if m.get("avg_wait"):
                waits.append(m["avg_wait"])
        try:
            with open(os.path.join(OUT, "photos", "photos.json"), encoding="utf-8") as f:
                vis = (json.load(f).get("parks", {}).get(sl) or {}).get("visitors")
        except (OSError, ValueError):
            vis = None
        if not vis and (cfg.get("visitors") or {}).get(sl):
            vis = cfg["visitors"][sl]  # hand-entered published figure where Wikidata has none
        import math
        # Daz's measures (20 Dec): ride availability 35%, guest numbers 25%, the offering (ride count + variety) 25%, average queues 15%
        parts = []
        if vis and vis[0] > 0:
            parts.append((0.25, max(0.0, min(1.0, (math.log10(vis[0]) - 5.48) / (7.3 - 5.48)))))
        if waits:
            parts.append((0.15, min(statistics.mean(waits), 40) / 40))
        if avs:
            parts.append((0.35, max(0.0, min(1.0, (statistics.mean(avs) - 80) / 20))))
        if n:
            mix = max(0.0, 1 - abs(t / n - 0.35) / 0.35)  # about a third thrill rides is the best mix
            parts.append((0.25, 0.6 * min(n, 35) / 35 + 0.4 * mix))
        score = 100 * sum(w * v for w, v in parts) / sum(w for w, _ in parts) if parts else 0
        stars = (cfg.get("ratings") or {}).get(sl)
        if stars:
            score = 0.5 * score + 0.5 * 100 * min(5.0, float(stars)) / 5
        _REP[sl] = (round(score), n, t, stars, vis)
    return _REP[sl]

def rep_letter(sl, days, all_metrics, cfg):
    """Reputation as a letter, A (best) to G."""
    sc = reputation(sl, days, all_metrics, cfg)[0]
    return next(l for l, cut in (("A", 85), ("B", 70), ("C", 55), ("D", 40), ("E", 25), ("F", 10), ("G", -1)) if sc >= cut)


_SITES = None
def official_site(sl, cfg):
    """The attraction's official website (for tickets): config "websites" first, else Wikidata P856 via photos.py."""
    global _SITES
    if (cfg.get("websites") or {}).get(sl):
        return cfg["websites"][sl]
    if _SITES is None:
        try:
            with open(os.path.join(OUT, "photos", "photos.json"), encoding="utf-8") as f:
                _SITES = {k: v.get("website") for k, v in json.load(f).get("parks", {}).items()}
        except (OSError, ValueError):
            _SITES = {}
    return _SITES.get(sl)


def _asset(name):
    with open(os.path.join(ROOT, "assets", name), encoding="utf-8") as f:
        return f.read()


HEAT_CSS, HEAT_JS = _asset("heat.css"), _asset("heat.js")  # the site's one heat map (Daz, 23 Dec)
CARDS_CSS = _asset("cards.css")
CARDS_JS = _asset("cards.js")
PULL_JS = "<script>" + _asset("pull.js") + "</script>"  # pull down to refresh, on every page
# anonymous usage counts for Daz's private dashboard (Daz, 23 Dec), on every page: see usage/README.md
USAGE_JS = "<script>" + _asset("usage.js").replace("FEATURES;", json.dumps([[f[0], f[1], f[3]] for f in json.loads(_asset("usage_features.json"))], separators=(",", ":")) + ";", 1) + "</script>"


_WEEK_WEATHER = None


def weather_days(info):
    """{date: [kind of weather, highest temperature]} for the days MET Norway forecasts (about nine), from collect.py."""
    global _WEEK_WEATHER
    if _WEEK_WEATHER is None:
        try:
            with open(os.path.join(DATA, "cache", "met_cache.json"), encoding="utf-8") as f:
                _WEEK_WEATHER = json.load(f)
        except (OSError, ValueError):
            _WEEK_WEATHER = {}
    if (info or {}).get("lat") is None or info.get("lon") is None:
        return {}
    return _WEEK_WEATHER.get(f"{info['lat']:.4f},{info['lon']:.4f}", {}).get("days") or {}


def crowd_extras(slug, days, all_metrics, info, fc):
    """Add the weather (wx) and expected ride availability (av) to each open day of the crowd forecast (Daz, 22 Dec)."""
    weather, (wk, wf) = weather_days(info), week_ahead(slug, days, all_metrics, n=35)
    # with no recorded days there is only a starting guess, which isn't worth showing
    # every day uses the whole attraction's figure; the days ahead also learn from today so far
    avail = {x["date"]: wf["pct"] for x in wk if x["state"] == "open"} if wf["n"] else {}
    today = fc["days"][0]["d"]
    af = avail_forecast(slug, today, days, all_metrics)  # today's figure leaves today's own readings out
    if af["n"]:
        avail[today] = af["pct"]
    for x in fc["days"]:
        if x["open"] is False:
            continue
        if x["d"] in weather:
            x["wx"] = weather[x["d"]]
        if avail.get(x["d"]) is not None:
            x["av"] = round(avail[x["d"]])


def now_badge(slug, m):
    """The attraction's status right now: (badge class, words, whether it turns to "Open now" at the advertised opening).
    m = its latest recorded day, or None. Shared by the attraction pages and "Today in full", so they always agree."""
    gap = first_report_gap(slug, m)
    if m and m.get("open_now") or gap == "waiting":
        return "lv-quiet", "Open now", False
    if gap == "silent" or m and m.get("frozen"):
        return "lv-none", "No live data", False
    nd = new_day_status(slug, m) if m else None
    return "lv-none", "Not yet open today" if nd and nd["state"] == "before" else "Closed today" if nd else "Park closed", True


def heat_list(slug, day, rides):
    """A list of rides, each with its averages and the standard heat map (assets/heat.js), filled in when the fold around it is opened.
    rides: {"n": name, "u": its page, ...} as HeatMap.ride takes them; the hours come from write_ride_heat's file for the day."""
    data = json.dumps(rides, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    url = f"../days/{day}/{heat_file(country_of(park_info().get(slug, {})) or 'Other')}?v={BUILD_ID}"
    return (f'<div class="hx-l" data-p="{esc(slug)}" data-u="{esc(url)}"><script type="application/json">{data}</script>'
            '<div class="hx-b0"><p class="sub">Loading…</p></div></div>')


def ride_url(slug, ride):
    return "../ride.html?" + urllib.parse.urlencode({"p": slug, "r": ride})


def ride_maps(slug, m, day):
    """Queues through the day on the attraction page: every ride that ran, by area where we know them, longest average queue first."""
    area = {x["ride"]: ride_area(x) for x in m["now"]}
    grouped = len({area.get(r["ride"], "") for r in m["rides"]} - {""}) >= 2
    key = lambda r: ((area.get(r["ride"], "") == "", area.get(r["ride"], "").lower()) if grouped else (False, ""), -(r["avg"] or 0), r["ride"])
    return heat_list(slug, day, [{"n": r["ride"], "u": ride_url(slug, r["ride"]), "q": round(r["avg"] or 0), **({"g": area.get(r["ride"], "")} if grouped else {})}
                                 for r in sorted(m["rides"], key=key)])


def park_page(slug, label, days, all_metrics, info, labels, cfg, fc=None):
    have = [d for d in days if slug in all_metrics[d]]
    others = sorted((s for s in info if s != slug), key=lambda s: labels.get(s, s).lower())
    jump = "".join(f'<option value="{esc(s2)}.html">{esc(labels.get(s2, s2))}</option>' for s2 in others)
    adv_today = park_schedule_status(slug, info.get(slug, {}).get("tz"))
    note = ""  # anything longer than a line goes in a note under the header, to keep the header short (Daz, 22 Dec)
    if have:
        last = have[-1]
        m = all_metrics[last][slug]
        lv, lvname = level(m["avg_wait"])
        when = "today" if last == park_now(slug, info.get(slug, {}).get("tz")).date().isoformat() else f"on {nice_date(last, False)}"
        till = f" until {adv_today['hours'][-5:]}" if adv_today.get("hours") else ""
        lead = f"Open now{till} · {lvname.lower()} today"
        if not m.get("open_now"):
            lead = f"Closed right now · last open {when}"
        _nd = new_day_status(slug, m)
        if _nd:
            lead = (f"Opens at {_nd['hours'][:5]} today, until {_nd['hours'][-5:]}" if _nd["state"] == "before"
                    else f"Open now{till} · no data yet" if _nd["state"] == "waiting"
                    else "Closed today" + (f" · next opening {_nd['next']}" if _nd.get("next") else ""))
        if m.get("frozen") and when == "today":
            lead = "No live data right now"
            note = ("This attraction's feed has been sending the same readings for hours, "
                    "so we can't tell whether it's open. Check the official website before you go.")
    else:  # nothing recorded yet
        lead = ("Closed today" if adv_today.get("state") == "closed_today" else "Closed right now") + (
            f" · next opening {adv_today['next']}" if adv_today.get("next") else "")
    p = info.get(slug, {})
    _ss = park_schedule_status(slug, info.get(slug, {}).get("tz"))
    _today = park_now(slug, info.get(slug, {}).get("tz")).date().isoformat()
    gap = first_report_gap(slug, all_metrics[have[-1]][slug] if have else None)
    if gap == "waiting" and not have:
        lead = f"Open now until {_ss['hours'][-5:]} · no data yet"
    nolive = gap == "silent"
    if nolive:
        lead = f"Advertised open today ({_ss.get('hours')}) · no live data"
        note = ("The live feeds show no rides running so far today. This usually means the park's own app isn't sending updates; "
                "queue times will appear as soon as it does.")
    hero = (f'<div class="ch"><a class="ch-b" href="../index.html" aria-label="All attractions" title="All attractions">←</a>'
            f'<div><h1>{esc(label)}</h1><p class="lead">{esc(lead)}</p></div>'
            f'<a class="ch-b" href="../day.html?p={esc(slug)}" aria-label="Plan my day here" title="Plan my day here">🏠</a></div>')
    # The collector runs every 15 minutes (often later), so a page built just before opening would say "closed" for a
    # while after the gates open. From the advertised opening time the browser says it's opening (Daz, 21 Dec).
    _adv = advertised_hours().get((slug, _today))
    if _adv and _adv[3].tzinfo and not (have and all_metrics[have[-1]][slug].get("open_now")) and not gap:
        _o, _c = int(_adv[3].timestamp() * 1000), int(_adv[4].timestamp() * 1000)
        _early = not have or datetime.fromisoformat(all_metrics[have[-1]][slug]["last_ts"]) < _adv[3]  # nothing since opening
        _tail = "no data yet" if _early else "live queues within about 15 minutes"
        # data-wo: what an element says from the opening time until the first report; data-wc: its class then
        hero += ('<script>(function(){const o=' + str(_o) + ',c=' + str(_c) + ';'
                 'function go(){const n=Date.now();if(n<o||n>=c)return;'
                 'const l=document.querySelector(".hero .lead");if(l)l.textContent="Open now until ' + _adv[1] + ' · ' + _tail + '";'
                 'const b=document.getElementById("pstat");if(b){b.className="badge lv-quiet";b.textContent="Open now";}'
                 'document.querySelectorAll("[data-wo]").forEach(e=>{e.textContent=e.dataset.wo;if(e.dataset.wc)e.className=e.dataset.wc;});}'
                 'const w=o-Date.now();if(w>0&&w<864e5)setTimeout(go,w+500);'
                 'document.addEventListener("DOMContentLoaded",go);})();</script>')
    _cls, _txt, _flips = now_badge(slug, all_metrics[have[-1]][slug] if have else None)
    _id = ' id="pstat"' if _flips else ""
    status = f'<span class="badge {_cls}" style="font-size:11px"{_id}>{_txt}</span>'
    facts = [("Country", esc(country_of(p)) if p else "–"),
             ("Days recorded", str(len(have))), ]
    if have:
        facts.append(("Last recorded", nice_date(have[-1], False)))
    # advertised opening hours (ThemeParks.wiki), in the park's local time
    ss = park_schedule_status(slug, p.get("tz"))
    if p.get("tz"):
        facts.insert(0, ("🕘 Local time", f'<span data-tz="{esc(p["tz"])}">{park_now(slug, p["tz"]).strftime("%H:%M")}</span>'))  # shown next to the opening hours (Daz, 22 Dec)
    hours_html = ""
    if ss.get("known"):
        facts.insert(0, ("📅 Today's hours", esc(ss["hours"]) if ss.get("hours") else "Closed today"))
        if ss.get("state") != "open" and ss.get("next"):
            facts.insert(1, ("Next opening", esc(ss["next"])))
        sched = published(slug)[0]
        try:
            from zoneinfo import ZoneInfo
            d0 = park_now(slug, p.get("tz")).date()
        except Exception:
            d0 = date.today()
        rows_h = []
        for i in range(7):
            d = d0 + timedelta(days=i)
            x = sched.get(d.isoformat())
            if x:
                v = f'{datetime.fromisoformat(x["open"]).strftime("%H:%M")}–{datetime.fromisoformat(x["close"]).strftime("%H:%M")}'
            else:
                v = '<span class="sub">Closed</span>' if day_known(slug, d) == "closed" else '<span class="sub">Not announced</span>'
            rows_h.append(f'<dt>{"Today" if i == 0 else d.strftime("%a %-d %b")}</dt><dd>{v}</dd>')
        hours_html = ('<details class="sf"><summary>Opening hours this week</summary><dl class="pc-dl">' + "".join(rows_h) + '</dl>'
                      '<p class="sub" style="margin:4px 0 0;font-size:12px">Advertised hours, local time.</p></details>')
    dl = "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in facts)
    site = official_site(slug, cfg)
    # the map shows as soon as the card is opened (Daz, 22 Dec)
    info_body = (f'<dl class="pc-dl">{dl}</dl>'
                 f'<div class="pc-map">{mini_map(slug, info, labels)}</div>'
                 f'<p class="sub" style="margin:10px 0 0"><a href="https://www.google.com/maps/dir/?api=1&destination={p.get("lat", 0)},{p.get("lon", 0)}&travelmode=driving" target="_blank" rel="noopener">🚗 Drive time with live traffic →</a> '
                 f'<span id="drive" class="sub"></span><br><a href="https://www.openstreetmap.org/?mlat={p.get("lat", 0)}&mlon={p.get("lon", 0)}#map=14/{p.get("lat", 0)}/{p.get("lon", 0)}" rel="noopener">Open in OpenStreetMap →</a></p>'
                 f'{hours_html}'
                 + (f'<a class="sfl" href="{esc(site)}" target="_blank" rel="noopener">🎟️ Tickets (official site)<span>→</span></a>' if site else ""))
    # status and local time show on the closed card (Daz, 22 Dec)
    lt = f'Local time <span data-tz="{esc(p["tz"])}">{park_now(slug, p["tz"]).strftime("%H:%M")}</span>' if p.get("tz") else ""
    frozen = have and all_metrics[have[-1]][slug].get("frozen")
    info_sub = " · ".join(x for x in (lt, f'today {esc(ss["hours"])}' if ss.get("hours") and not frozen else
                                      f'opens {esc(ss["next"])}' if ss.get("next") else "") if x) or "Hours, map and tickets"
    more_sel = f'<select class="pc-go" aria-label="Go to another attraction" onchange="if(this.value)location.href=this.value"><option value="">🎢 Go to another attraction</option>{jump}</select>'
    # small crowd forecast card, always open; a tap opens the month, or ride availability from a percentage (Daz, 22 Dec)
    crowd = ('<section class="card pc-crowd" id="forecast"><div class="fc7-h"><span>📅 Crowd forecast</span><button type="button" class="fc7-m">See the month ›</button></div>'
             '<div class="fc7" id="fc7"></div></section>') if fc else ""
    if fc:
        crowd_extras(slug, days, all_metrics, info.get(slug), fc)

    def fold(cid, icon, title, sub, inner):
        return (f'<details class="card pc" id="{cid}"><summary><span class="pc-i" aria-hidden="true">{icon}</span><span class="pc-t"><b>{title}</b>'
                f'<small>{sub}</small></span><span class="pc-a" aria-hidden="true"></span></summary><div class="pc-b">{inner}</div></details>')

    def sub_fold(title, inner):
        return f'<details class="sf"><summary>{title}</summary>{inner}</details>'
    # the full plan is on Your day, which opens on this attraction (Daz, 22 Dec); it is still worked out here, unseen,
    # for the best times and the recommended ride on the Queue times card
    plan_card = (f'<a class="card pc-day" href="../day.html?p={esc(slug)}"><span class="pc-i" aria-hidden="true">🗓️</span><span class="pc-t"><b>Plan my day</b>'
                 '<small>What to ride and when, in one plan for the day</small></span><span class="pc-a" aria-hidden="true"></span></a>'
                 '<div id="plan" hidden><div class="dpl-box" id="dayplan"></div></div>')
    body, charts, hist = ([f'<p class="pc-note">{esc(note)}</p>'] if note else []), {}, []
    plan_data = {"slug": slug}
    if have:
        last = have[-1]
        charts["c0"] = all_metrics[last][slug]["timeline"]
        title = "Today" if last == park_now(slug, info.get(slug, {}).get("tz")).date().isoformat() else esc(nice_date(last))
        lm = all_metrics[last][slug]
        live_now = bool(lm.get("open_now"))
        sec = park_section(slug, lm, "c0", True)
        when_l = "today" if title == "Today" else f"on {nice_date(last, False)}"
        openr = [r for r in lm["now"] if r["state"] == "open"]
        big = max(openr, key=lambda r: r["wait"], default=None)
        q_sub = f'Average {when_l} {fmt(lm["avg_wait"], " min", 0)}' + (f', forecast {r5(sec["fc"])}' if sec["fc"] else "")
        if live_now and big and big["wait"]:
            q_sub += f'<br>Longest: {esc(big["ride"])}, {big["wait"]} min'
        elif lm.get("busiest_ride"):
            q_sub += f'<br>Busiest: {esc(lm["busiest_ride"])}'
        nd = new_day_status(slug, lm)
        waiting = bool(nd) and nd["state"] == "waiting"
        if nd and nd["state"] == "before":
            q_sub = f'<span data-wo="No data yet">{q_sub}</span>'
        elif waiting:
            q_sub = "No data yet"
        early = bool(nd) and title == "Today"  # only rides testing before the gates open: no averages yet
        if early:
            q_sub = (f'<span data-wo="No data yet">Rides open at {nd["hours"][:5]}</span>' if nd["state"] == "before" else
                     {"waiting": "No data yet", "silent": "No live data"}.get(nd["state"], "Closed today"))
        body.append(fold("info", "ℹ️", f"Park information {status}", info_sub, info_body + more_sel))
        td = fc["days"][0] if fc else {}
        if title == "Today" and live_now and td.get("open"):  # what we forecast for today, next to how it's going
            crowd = crowd.replace("</section>", f'<div class="pc-fa">Today: <b>{level(lm["avg_wait"])[1].lower()}</b> so far, forecast <b>{esc({"quiet": "quiet", "moderate": "moderate", "busy": "busy", "vbusy": "very busy"}.get(td["lv"], ""))}</b></div></section>')
        act = lm["avail"]["pct"]
        a_sub = "Ride availability forecast"
        if act is not None and not early:
            a_sub = f"Today’s availability is: <b>{act:.0f}%</b>" if title == "Today" else f"Availability {when_l} was: <b>{act:.0f}%</b>"
        # ride by ride availability has no section of its own: it opens from the crowd forecast (Daz, 22 Dec)
        av_card = avail_fc_card(slug, days, all_metrics, shown={x["d"]: x["av"] for x in fc["days"] if "av" in x} if fc else None)
        if av_card:
            row = f'<button type="button" class="fc7-r" data-av><span>🛠️ {a_sub}</span><span aria-hidden="true">›</span></button>'
            crowd = crowd.replace("</section>", row + "</section>") if crowd else f'<section class="card pc-crowd" id="forecast">{row}</section>'
            crowd += f'<div id="avail" hidden>{av_card}</div>'
        body.append(crowd)
        # order (Daz, 22 Dec): queue times with each ride's best time, plan my day, past days
        body.append(fold("queues", "⏱️", "Queue times", q_sub, sec["now"] + (sub_fold("Queues through the day" + ("" if title == "Today" else f", {nice_date(last, False)}"), ride_maps(slug, lm, last)) if len(lm["timeline"]) > 1 and lm["rides"] and not early else "")
                         + sub_fold(f"Averages, weather and delays {when_l}",
                         f'<div class="tiles park-tiles">{sec["tiles"]}</div><div class="chart"><canvas id="c0"></canvas></div>{sec["longest"]}{sec["delays"]}'
                         + popularity_card(popularity(slug, days, all_metrics), bool(ride_capacities(slug, days, all_metrics)))) + sec["every"]))
        # one list: what to ride now and the best times for the most popular rides (Daz, 22 Dec)
        body.append(plan_card)
        rows = []
        for d in reversed(have):
            m = all_metrics[d][slug]
            lv, _ = level(m["avg_wait"])
            rows.append(f'<tr><td><a href="../days/{d}.html#{esc(slug)}">{nice_date(d, False)}</a></td>'
                        f'<td class="n"><span class="chip lv-{lv}">{fmt(m["avg_wait"],"",0)}</span></td>'
                        f'<td class="n">{fmt(m["peak_wait"],"",0)}</td>'
                        f'<td class="n">{m["quiet_hour"] + ":00" if m["quiet_hour"] else "–"}</td>'
                        f'<td>{esc(m["busiest_ride"] or "–")}</td><td class="n">{m["rides_with_downtime"]}</td>'
                        f'<td class="n"><a href="../availability/{d}.html#{esc(slug)}"><span class="chip lv-{avail_level(m["avail"]["pct"])}">{fmt(m["avail"]["pct"],"%",0)}</span></a></td>'
                        f'<td class="n">{fmt(m["temp_max"],"°",0)}</td><td class="n">{fmt(m["rain_mm"],"",1)}</td></tr>')
        for d in have[-60:]:
            m = all_metrics[d][slug]
            hist.append({"d": d, "l": date.fromisoformat(d).strftime("%-d %b"), "avg": m["avg_wait"],
                         "peak": m["peak_wait"], "lv": level(m["avg_wait"])[0]})
        davg = [all_metrics[d][slug]["avg_wait"] for d in have if all_metrics[d][slug]["avg_wait"]]
        p_sub = f'{len(have)} day{"s" if len(have) != 1 else ""} recorded' + (f', average queue {statistics.mean(davg):.0f} min' if davg else "")
        body.append(fold("history", "📊", "Past days", p_sub, f"""<div class="sub">Average posted wait for every day we have recorded. Click a bar or a date to open that day.</div>{legend_html()}
<div class="chart" style="height:240px"><canvas id="hist"></canvas></div>
<div class="tablewrap"><table><thead><tr><th>Day</th><th class="n">Avg wait</th><th class="n">Peak</th><th class="n">Quietest</th>
<th>Busiest ride</th><th class="n">Temporary delays</th><th class="n">Rides available</th><th class="n">Max temp</th><th class="n">Rain mm</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table></div>"""))
    else:
        body.append(fold("info", "ℹ️", f"Park information {status}", info_sub, info_body + more_sel))
        body.append(crowd)
        body.append('<section class="card"><h2>⏱️ Queue times</h2><p class="sub">No queue times recorded yet. '
                    'This page fills in once the park is next open.</p></section>')
        body.append(plan_card)
    script = (f'<script src="{CHART_JS}"></script><script>const DATA={json.dumps(charts)};const HIST={json.dumps(hist)};'
              f'const SLUG={json.dumps(slug)};const PARKPOS={json.dumps([p.get("lat"), p.get("lon")])};'
              f'const PLAN={json.dumps(plan_data)};const FC1={json.dumps(fc)};'
              + CHART_HELPERS + DAY_CHART_JS + HISTORY_JS + NOW_JS + TIP_JS + RIDE_TIP_JS + DRIVE_JS + PROFILE_JS + MYRIDES_JS + FORECAST_JS +
              DPL_JS + "dayPlan(" + json.dumps(day_plan(slug, p, days, all_metrics, cfg), ensure_ascii=False).replace("</", "<\\/") + ",'../',SLUG);" +
              CARDS_JS + '</script>')
    n = len(all_metrics[have[-1]][slug]["rides"]) if have else 0
    desc = (f"Live {label} queue times{f' for {n} rides' if n > 4 else ''}, checked about every 15 minutes, with opening hours, "
            "the best time for each ride and a crowd forecast for the week ahead.")
    return page(f"{label} queue times today: live waits and forecast", hero, f"<style>{MINI_CSS}{FORECAST_CSS}{DPL_CSS}{CARDS_CSS}</style>" + "".join(body), cfg, script,
                body_class="cards", desc=desc, path=f"parks/{slug}.html", ld=crumbs(f"{label} queue times", f"parks/{slug}.html"))




def avail_level(pct):
    if pct is None:
        return "none"
    return "quiet" if pct >= 95 else "moderate" if pct >= 85 else "busy" if pct >= 70 else "vbusy"


FC_PRIOR, FC_K, FC_DECAY = 93.0, 3.0, 0.85  # starting guess (%), its weight in days, and how fast older days fade


def _wmean(vals):
    """Weighted mean, newest last, each older day counting FC_DECAY times less."""
    w = [FC_DECAY ** (len(vals) - 1 - i) for i in range(len(vals))]
    return (sum(v * x for v, x in zip(vals, w)) / sum(w), sum(w)) if vals else (None, 0.0)


def avail_forecast(slug, before, days, all_metrics, lookback=30):
    """Expected availability for an attraction and each of its rides, using only days before `before`.

    Each ride's recent availability (planned closures excluded, unplanned all-day closures as 0%), recent days
    weighted most, pulled towards the attraction's own figure while there's little history; the attraction's
    figure is pulled towards FC_PRIOR the same way. So a forecast for a past day can be checked against what happened.
    """
    hist = [d for d in days if d < before and slug in all_metrics[d] and not no_figure(all_metrics[d][slug]["avail"])][-lookback:]
    pm, pw = _wmean([all_metrics[d][slug]["avail"]["pct"] for d in hist if all_metrics[d][slug]["avail"]["pct"] is not None])
    pf = (pm * pw + FC_PRIOR * FC_K) / (pw + FC_K) if pw else FC_PRIOR
    per = defaultdict(dict)
    perh = defaultdict(lambda: defaultdict(dict))  # ride -> "HH" -> {day index: % of readings running}
    for i, d in enumerate(hist):
        a = all_metrics[d][slug]["avail"]
        for r in all_metrics[d][slug]["rides"]:
            pos = max(r["open_min"], r["possible_min"])
            if pos:
                per[r["ride"]][i] = 100 * r["open_min"] / pos
        for r in a.get("unplanned", []):
            per[r["ride"]][i] = 0.0
        seen = set()
        for r in all_metrics[d][slug]["rides"]:
            cf, cnt = r.get("closed_from"), defaultdict(lambda: [0, 0])
            for t, w in r.get("series") or []:
                if cf and t >= cf:
                    continue  # closed for the day while the attraction wound down: not a delay
                cnt[t[:2]][0] += 1
                cnt[t[:2]][1] += w is not None
            for hh, (n_, o_) in cnt.items():
                perh[r["ride"]][hh][i] = 100 * o_ / n_
                seen.add(hh)
        for r in a.get("unplanned", []):
            for hh in seen:
                perh[r["ride"]][hh][i] = 0.0
    rides = {}
    for name, byday in per.items():
        m, w = _wmean([byday[i] for i in sorted(byday)])
        rides[name] = (m * w + pf * FC_K) / (w + FC_K)
    hourly = {}
    for name, byh in perh.items():
        base = rides.get(name, pf)
        hourly[name] = {}
        for hh, byday in byh.items():
            m, w = _wmean([byday[i] for i in sorted(byday)])
            hourly[name][hh] = (m * w + base * FC_K) / (w + FC_K)
    expect = set()
    for d in hist[-LOOKBACK_DAYS:]:
        expect |= {r["ride"] for r in all_metrics[d][slug]["rides"]}
    hours = statistics.mean(all_metrics[d][slug]["avail"]["park_hours"] for d in hist) if hist else None
    return {"pct": pf, "n": len(hist), "rides": rides, "expect": expect, "hours": hours, "hourly": hourly}


def week_ahead(slug, days, all_metrics, n=7, start=None):
    """Availability forecast for n days from the attraction's own date today (or `start`), with the advertised schedule deciding open, closed or not announced."""
    start = start or park_now(slug, PARK_TZ.get(slug)).date()
    fc = avail_forecast(slug, (start + timedelta(days=1)).isoformat(), days, all_metrics)  # today so far counts too
    e = tpw().get(slug, {})
    live = {norm(k): v for k, v in e.get("live", {}).items()}
    rides = {k: v for k, v in fc["rides"].items() if k in fc["expect"] and live.get(norm(k)) != "REFURBISHMENT"}
    out = []
    for i in range(n):
        d = (start + timedelta(days=i)).isoformat()
        adv = advertised_hours().get((slug, d))
        oc = (adv[0], adv[1]) if adv else None
        if adv:
            st, h = "open", adv[2]
        elif (known := day_known(slug, d)) in ("closed", "tbc"):
            st, h = known, None
        else:
            st, h = "open", fc["hours"]
        pct = statistics.mean(rides.values()) if rides else fc["pct"]
        lost = sum((100 - v) / 100 for v in rides.values()) * h if (st == "open" and h) else None
        risk = sorted((v, k) for k, v in rides.items() if v < 99)[:3]
        out.append({"date": d, "state": st, "pct": pct if st == "open" else None, "lost_h": lost, "risk": risk, "hours": h, "oc": oc})
    return out, fc


AFC_JS = r"""
function initAfc(root,F){if(!root)return;const box=root.querySelector('.afc-day');
const hc=v=>v>=97?'quiet':v>=92?'moderate':v>=85?'busy':'vbusy',e=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const phone=()=>matchMedia('(max-width:700px)').matches&&typeof openSheet==='function';
function clear(){box.innerHTML='';root.querySelectorAll('.fcd.sel').forEach(x=>x.classList.remove('sel'));}
function show(i,ride){const d=F.days[i];if(!d||!d.h.length){clear();return;}
 root.querySelectorAll('.fcd').forEach(x=>x.classList.toggle('sel',+x.dataset.i===i&&(!ride||x.dataset.r===ride||!x.dataset.r)));
 const head='<div class="hm-c0"></div>'+d.h.map(h=>`<div class="hm-t">${h}</div>`).join(''),tot={};
 const rows=F.rides.map(([n,base,href,hr])=>`<a class="hm-n${n===ride?' hl':''}" href="${e(href)}" title="${e(n)}">${e(n)}</a>`+d.h.map(h=>{const v=hr[h]!=null?hr[h]:base;(tot[h]=tot[h]||[]).push(v);
   return `<div class="fc-c fc-p bd-${hc(v)}${n===ride?' hl':''}">${v}%</div>`;}).join('')).join('');
 const all='<div class="hm-n"><b>All rides</b></div>'+d.h.map(h=>{const a=tot[h]||[],v=a.length?Math.round(a.reduce((x,y)=>x+y,0)/a.length):null;
   return v==null?'<div class="fc-c bg-none"></div>':`<div class="fc-c fc-p bd-${hc(v)}">${v}%</div>`;}).join('');
 const html=`<div class="afc-dh"><b>${e(d.l)}, hour by hour</b>${d.oc?`<span>open ${e(d.oc)}</span>`:''}</div>
 <div class="sub" style="margin:2px 0 8px">Expected % of each hour each ride is running, from the same hour on recent days.${ride?' <b>'+e(ride)+'</b> is highlighted.':''}</div>
 <div class="hm-wrap"><div class="fcw fch" style="--nh:${d.h.length}">${head}${all}</div><div class="fcw fch fcw-r" style="--nh:${d.h.length}">${rows}</div></div>`;
 let host;
 if(phone()){box.innerHTML='';openSheet(html,'wide');host=document.querySelector('.msheet');}
 else{box.innerHTML=html;box.querySelector('.afc-dh').insertAdjacentHTML('beforeend','<button type="button" class="chipbtn afc-x" aria-label="Close">✕</button>');
   box.querySelector('.afc-x').onclick=clear;box.scrollIntoView({behavior:'smooth',block:'nearest'});host=box;}
 const hl=host&&host.querySelector('.hm-n.hl');if(hl){const sc=host.classList.contains('msheet')?host:null;if(sc)sc.scrollTop=Math.max(0,hl.offsetTop-sc.clientHeight/2);}}
root.querySelectorAll('.fcd').forEach(x=>{x.style.cursor='pointer';x.addEventListener('click',ev=>{ev.preventDefault();show(+x.dataset.i,x.dataset.r||null);});});}
"""


def avail_fc_card(slug, days, all_metrics, parts=False, link_prefix="../", shown=None):
    """Park page: the next 7 days' availability forecast as a ride-by-day heatmap. Tapping a day opens that day
    hour by hour (each ride's expected % running in each hour of the advertised opening hours)."""
    wk, fc = week_ahead(slug, days, all_metrics)
    if not fc["n"]:
        return ""
    for x in wk:  # the same figure for each day as the crowd forecast shows
        if x["pct"] is not None:
            x["pct"] = (shown or {}).get(x["date"], x["pct"])
    hc = lambda v: "quiet" if v >= 97 else "moderate" if v >= 92 else "busy" if v >= 85 else "vbusy"
    cells, heads = "", ""
    for i, x in enumerate(wk):
        d = date.fromisoformat(x["date"])
        op = x["state"] == "open"
        heads += f'<div class="hm-t{" fcd" if op else ""}"{f" data-i={i}" if op else ""}>{"Today" if i == 0 else d.strftime("%a<br>%-d")}</div>'
        if x["state"] == "closed":
            cells += '<div class="fc-c bg-none" title="Closed">–</div>'
        elif x["state"] == "tbc":
            cells += '<div class="fc-c bg-none" title="Hours not announced yet">TBC</div>'
        else:
            risk = ", ".join(f"{k} ({v:.0f}%)" for v, k in x["risk"]) or "none stand out"
            tip = f'{d.strftime("%a %-d %b")} · forecast {x["pct"]:.0f}% of ride time running' + (
                f' · about {x["lost_h"]:.1f} ride-hours lost' if x["lost_h"] is not None else "") + f' · most likely delays: {risk}. Tap for hour by hour.'
            lh = f'<small>{x["lost_h"]:.0f}h lost</small>' if x["lost_h"] is not None else ""
            cells += f'<div class="fc-c fcd fc-p bd-{hc(x["pct"])}" data-i="{i}" title="{esc(tip)}">{x["pct"]:.0f}%{lh}</div>'
    live = {norm(k): v for k, v in tpw().get(slug, {}).get("live", {}).items()}
    rides = sorted((v, k) for k, v in fc["rides"].items() if k in fc["expect"] and live.get(norm(k)) != "REFURBISHMENT")
    rlink = lambda n: link_prefix + "ride.html?" + urllib.parse.urlencode({"p": slug, "r": n})
    rows = ""
    for v, k in rides:
        rows += f'<a class="hm-n" href="{esc(rlink(k))}" title="{esc(k)}">{esc(k)}</a>'
        for i, x in enumerate(wk):
            d = date.fromisoformat(x["date"])
            if x["state"] != "open":
                rows += f'<div class="fc-c bg-none" title="{"Closed" if x["state"] == "closed" else "Hours not announced yet"}"></div>'
                continue
            eh = f' · about {x["hours"] * v / 100:.1f} of {x["hours"]:.1f} hours' if x["hours"] else ""
            rows += f'<div class="fc-c fcd fc-p bd-{hc(v)}" data-i="{i}" data-r="{esc(k)}" title="{esc(k)} · {d.strftime("%a %-d %b")} · expected running {v:.0f}%{eh}. Tap for hour by hour.">{v:.0f}%</div>'
    # data for the hour-by-hour view
    seen_h = sorted({hh for byh in fc["hourly"].values() for hh in byh})
    def span(x):
        if x["oc"]:
            o, c = int(x["oc"][0][:2]), int(x["oc"][1][:2]) + (1 if x["oc"][1][3:] != "00" else 0)
            return [f"{h:02d}" for h in range(o, max(c, o + 1))], f'{x["oc"][0]}–{x["oc"][1]}'
        return seen_h, ""
    dd = []
    for i, x in enumerate(wk):
        hs, lab = span(x) if x["state"] == "open" else ([], "")
        dd.append({"l": date.fromisoformat(x["date"]).strftime("%A %-d %B"), "h": hs, "oc": lab})
    data = {"days": dd, "rides": [[k, round(v), rlink(k), {hh: round(p) for hh, p in fc["hourly"].get(k, {}).items()}] for v, k in rides]}
    few = "" if fc["n"] >= 3 else " Still learning: only a few days recorded so far."
    html = f"""<section class="card" id="avail-fc"><h2>Ride availability forecast, next 7 days</h2>
<div class="sub">The share of opening hours we expect each ride to be running, from how the rides have behaved recently (recent days count most). Planned closures excluded. Least reliable rides first; grey days are closed or not announced yet. <b>Tap a day</b> to see it hour by hour, or a ride for its 30-day forecast.{few}</div>
<div class="hm-wrap"><div class="fcw"><div></div>{heads}<div class="hm-n"><b>All rides</b></div>{cells}</div>
<div class="fcw fcw-r">{rows}</div></div>
<div class="legend" style="margin-top:8px"><span><i class="bg-quiet"></i>97%+</span><span><i class="bg-moderate"></i>92–96%</span><span><i class="bg-busy"></i>85–91%</span><span><i class="bg-vbusy"></i>under 85%</span></div>
<div class="afc-day"></div><p class="an-short">💜 Here to help you plan, not to criticise. Parks want every ride running, and most pauses come down to weather or safety checks.</p></section>"""
    if parts:
        return html, data
    return html + "<script>" + AFC_JS + "initAfc(document.getElementById('avail-fc')," + json.dumps(data, ensure_ascii=False).replace("</", "<\\/") + ");</script>"


def hrs(h):
    return "–" if h is None else f"{h:.1f} h"


AVAIL_NOTE = ('<div class="card availnote"><span class="an-i">💜</span><div><b>Here to help you plan, not to point fingers.</b> '
              'Theme parks want every ride running for as long as possible, and nobody wants an attraction closed. Rides pause for all sorts of '
              'reasons outside a park\'s control, from wind and rain to safety checks that keep everyone safe. We show availability so you can '
              'plan your day, pick the right rides at the right time and get the most from your visit. It isn\'t a score for the parks.</div></div>'
              '<style>.availnote{display:flex;gap:12px;align-items:flex-start;background:color-mix(in srgb,var(--accent) 9%,var(--card));'
              'border:1px solid color-mix(in srgb,var(--accent) 28%,var(--line));font-size:14.5px;line-height:1.5}.availnote .an-i{font-size:22px;line-height:1}</style>')


AVAIL_HOW = ('<details class="card"><summary><strong>How this is worked out</strong></summary><p class="sub">Availability is the share of the time an '
             'attraction\'s rides should have been running that they really were. We use its published opening hours, or the first to the last '
             'reading with a ride running where it publishes none. <strong>Temporary delays</strong>: time a ride was closed between its first and last '
             'opening of the day. <strong>Closed all day</strong>: a ride that ran on one of the last '
             f'{LOOKBACK_DAYS} open days but not on this one. <strong>Opened late or closed early</strong>: the time before a ride first opened or after it last closed. '
             '<strong>Planned closures</strong>: a ride that hasn\'t run on any of those days, or that is being refurbished, is left out. '
             'Readings are taken every 15 minutes, so short stoppages can be missed.</p></details>')


def avail_week(slug, last, days, all_metrics, ahead=False):
    """For an attraction's card on the availability pages: its 7 days up to `last`, day by day and together, each ride's 7 days and,
    with ahead, our forecast for the 7 days after. Returns (card fields, {ride: %}). Planned closures are never counted."""
    d0, uk = date.fromisoformat(last), datetime.now(ZoneInfo("Europe/London")).date()
    wk, act, pos, per = [], 0, 0, defaultdict(lambda: [0, 0])
    for i in range(6, -1, -1):
        d = (d0 - timedelta(days=i)).isoformat()
        m = (all_metrics.get(d) or {}).get(slug)
        a = m["avail"] if m else {}
        there = d in all_metrics and i  # its own page isn't linked
        wk.append([d, None if a.get("pct") is None else round(a["pct"]), ("index" if d >= uk.isoformat() else d) if there else 0])
        if not m or no_figure(a):
            continue
        act, pos = act + a["actual_h"], pos + a["possible_h"]
        for r in m["rides"]:
            per[r["ride"]][0] += r["open_min"]
            per[r["ride"]][1] += max(r["open_min"], r["possible_min"])
        for r in a.get("unplanned", []):
            per[r["ride"]][1] += a["park_hours"] * 60
    w = min(100.0, 100 * act / pos) if pos else None
    out = {"wk": wk, "w": None if w is None else round(w), "wl": avail_level(w)}
    if ahead:
        nx, fc = week_ahead(slug, days, all_metrics, n=FORECAST_DAYS, start=d0 + timedelta(days=1))
        if fc["n"]:
            out["nx"] = [[x["date"], "TBC" if x["state"] == "tbc" else None if x["state"] != "open" else round(fc["pct"]),  # as in crowd_extras
                          f'forecast-{x["date"]}' if 0 < (date.fromisoformat(x["date"]) - uk).days <= FORECAST_DAYS else 0] for x in nx]
    return out, {k: round(min(100.0, 100 * o / p)) for k, (o, p) in per.items() if p}


def avail_card(card, slug, m, day, days, all_metrics, live):
    """A day page's card with what the availability pages show in place of the queues: our forecast, the last 7 days, the time lost
    and why, and for each ride its running time, delays and last 7 days (assets/days.js, AVAIL)."""
    a, af = m["avail"], avail_forecast(slug, day, days, all_metrics)
    keep = {k: card[k] for k in ("s", "l", "c", "o", "now", "av", "avl", "ht", "d", "y", "down")}
    if a.get("stale"):  # the feed never stops, so there is nothing to work a figure out from
        return {**{k: card[k] for k in ("s", "l", "c")}, "r": [], "no": "Its live feed doesn't show when rides close"}
    if a.get("thin"):
        return {**{k: card[k] for k in ("s", "l", "c")}, "r": [], "no": "Too few readings that day for a fair figure"}
    week, r7 = avail_week(slug, day, days, all_metrics, ahead=live)
    rides = []
    for r in m["rides"]:
        on = [w is not None for _, w in r.get("series") or []]
        now_down = m.get("open_now") and any(on) and not on[-1] and not r.get("closed_from")
        rides.append([r["ride"], r["open_min"], r["down_min"], r7.get(r["ride"]), 2 if now_down else 0])
    shut = [r["ride"] for r in a["unplanned"]]
    rides += [[n, 0, 0, r7.get(n), 1] for n in shut]
    f = af["pct"] if af["n"] else None
    return {**keep, **week, "f": None if f is None else round(f), "fl": avail_level(f), "n": len(m["rides"]), "hh": [a["actual_h"], a["possible_h"]],
            "lost": [hrs(a["down_h"]), 0, hrs(a["edge_h"]) if a["edge_h"] else 0], "shut": sorted(shut, key=str.lower),
            "off": sorted((r["ride"] for r in a["scheduled"]), key=str.lower), "learn": int(a.get("history_days", 0) < 3),
            "r": sorted(rides, key=lambda r: r[0])}


def avail_ahead(card, slug, days, all_metrics):
    """The same for a card holding a forecast: a day to come, or today before the attraction opens."""
    if card.get("no"):
        return card
    seen = [d for d in days if slug in all_metrics[d]]
    week, r7 = avail_week(slug, seen[-1], days, all_metrics) if seen else ({"wk": []}, {})
    risk = sorted((v, k) for k, v in avail_forecast(slug, "9999", days, all_metrics)["rides"].items() if v < 99 and k in {r[0] for r in card["r"]})[:3]
    drop = {"avg", "lv", "lvn", "peak", "why", "pl"}
    return {**{k: v for k, v in card.items() if k not in drop}, "w": week.get("w"), "wl": week.get("wl"), "wk": week["wk"] if card.get("fc") else [],
            "risk": [k for _, k in risk], "r": [[r[0], 0, 0, r7.get(r[0]), 0] for r in card["r"]]}


WEEKDAY_PRIOR = [0.85, 0.8, 0.8, 0.85, 0.95, 1.25, 1.15]  # Mon..Sun, typical theme park pattern
# Crowd multipliers for holidays, checked by replaying 19-25 Dec 2026. The peak-day one is a cautious guess until a peak has been recorded.
HOLIDAY_LEVEL, HOLIDAY_FLAT = 1.15, 0.75  # with schools off, weekdays are nearly as busy as weekends
PUBLIC_HOLIDAY, PEAK_DAY, CHRISTMAS_EVE, CHRISTMAS_DAY = 1.25, 1.1, 0.78, 0.95


def schools_off(iso, country, cfg):
    """The share (0 to 1) of the country's children on school holiday that day, from config.json."""
    return max((x[2] if len(x) > 2 else 1 for x in cfg.get("school_holidays", {}).get(country, []) if x[0] <= iso <= x[1]), default=0)


def day_factor(d, country, cfg, weekday_f=None):
    """Crowd multiplier for one date from the calendar alone, with the reasons behind it. expected_factor() adds the weather."""
    wf = weekday_f or WEEKDAY_PRIOR
    f, why = wf[d.weekday()], []
    if d.weekday() >= 5:
        why.append(d.strftime("%A"))
    iso = d.isoformat()
    off = schools_off(iso, country, cfg)
    if off:
        school = HOLIDAY_FLAT * HOLIDAY_LEVEL + (1 - HOLIDAY_FLAT) * f * (1.25 if d.weekday() < 5 else 1.1)
        f = (1 - off) * f + off * school
    if d.month == 12 and d.day == 25:
        return f * CHRISTMAS_DAY, why + ["Christmas Day"]
    if iso in cfg.get("public_holidays", {}).get(country, []):
        f = max(f, PUBLIC_HOLIDAY)  # busy like a Saturday, not busier than one
        why.append("Public holiday")
    peak = next((x[2] for x in cfg.get("peak_days", {}).get(country, []) if x[0] <= iso <= x[1]), None)
    if peak:
        f *= PEAK_DAY
        why.append(peak)
    elif off:
        why.append("School holidays" if off >= 0.75 else "School holidays in some areas")
    if d.month == 12 and d.day == 24:
        f *= CHRISTMAS_EVE
        why.append("Christmas Eve, usually quieter")
    return f, why


# How weather moves queues (Daz, 26 Dec). These starting values came from comparing wet, cold and windy days with ordinary ones at the
# same attractions, 19-25 Dec 2026 ("hot" is a guess: no hot day has been recorded). weather_effects() moves them towards what our own readings show.
WEATHER_PRIOR = {"light": 0.97, "wet": 0.85, "soaked": 0.75, "cold": 0.85, "windy": 0.9, "hot": 0.95}
WEATHER_TRUST = 8  # days of evidence (one per country and date) the starting values count for
WEATHER_WHY = {"wet": "quieter because of rain", "soaked": "much quieter because of heavy rain", "cold": "quieter because of the cold",
               "windy": "quieter because of strong winds", "hot": "quieter because of the heat"}
RAIN_AT = [(1, None), (2.5, "light"), (7, "wet"), (14, "soaked")]  # mm between 09:00 and 18:00; in between, the effect slides from one to the next
DRY, COLD, HOT, WINDY = (0.0, None, None), 3, 32, 12  # mm, highest °C, strongest wind in m/s


def day_weather(m):
    """(mm of rain between 09:00 and 18:00, highest temperature, strongest wind) as recorded on one of an attraction's days."""
    if "wx_day" not in m:
        rain = {p["t"][:2]: p["rain"] for p in m["timeline"] if p["rain"] is not None and 9 <= int(p["t"][:2]) < 18}
        m["wx_day"] = (sum(rain.values()), m["temp_max"], m["wind_max"])
    return m["wx_day"]


def weather_kinds(w):
    """What stands out about a day's weather, as keys of WEATHER_PRIOR."""
    mm, temp, wind = w
    out = [k for lo, hi, k in ((1, 4, "light"), (4, 10, "wet"), (10, 9e9, "soaked")) if lo < (mm or 0) <= hi]
    if temp is not None and temp < COLD:
        out.append("cold")
    if temp is not None and temp >= HOT:
        out.append("hot")
    if wind is not None and wind > WINDY:
        out.append("windy")
    return out


def weather_factor(w, effects):
    """Crowd multiplier for a day's weather, with the reasons worth showing."""
    mm, kinds, f = w[0] or 0, weather_kinds(w), 1.0
    lo_mm, lo = 1, 1.0
    for at, k in RAIN_AT[1:]:
        hi = effects[k]
        if mm <= lo_mm:
            break
        f = lo + (hi - lo) * min(1, (mm - lo_mm) / (at - lo_mm))
        lo_mm, lo = at, hi
    for k in kinds:
        if k in ("cold", "hot", "windy"):
            f *= effects[k]
    return f, [WEATHER_WHY[k] for k in kinds if k in WEATHER_WHY]


_WX_EFFECTS = {}


def weather_effects(before, all_metrics, cfg):
    """{kind of weather: crowd multiplier}, learned only from days before `before`, so a forecast never knows its own day.

    Each day with one notable kind of weather is compared with the same attraction's ordinary days in the 45 days before or
    after it, calendar effects taken out, and with attractions in the country that had ordinary weather that same day, where there are
    at least three. Attractions in one country share a storm, so together they count as one day of evidence."""
    if (id(all_metrics), before) in _WX_EFFECTS:
        return _WX_EFFECTS[id(all_metrics), before]
    info, by = park_info(), defaultdict(list)
    for d in sorted(all_metrics):
        if d < before:
            for slug, m in all_metrics[d].items():
                if m["avg_wait"] and m["avg_wait"] >= 2 and len(m["timeline"]) >= 8 and not m["avail"].get("thin"):
                    dt, c = date.fromisoformat(d), country_of(info.get(slug, {}))
                    by[slug].append((dt, c, math.log(m["avg_wait"] / day_factor(dt, c, cfg)[0]), weather_kinds(day_weather(m))))
    found, calm_day = defaultdict(lambda: defaultdict(list)), defaultdict(list)
    for rows in by.values():
        if len({round(math.exp(v), 1) for _, _, v, _ in rows}) < 3:
            continue  # a feed stuck on one number
        for dt, c, v, kinds in rows:
            if len(kinds) <= 1:
                calm = [x for d2, _, x, k2 in rows if not k2 and abs((d2 - dt).days) <= 45]
                if len(calm) >= 3:
                    (found[kinds[0]][c, dt] if kinds else calm_day[c, dt]).append(max(-1.2, min(1.2, v - statistics.median(calm))))
    out = {}
    for k, prior in WEATHER_PRIOR.items():
        ev = [statistics.mean(v) - (statistics.median(calm_day[key]) if len(calm_day[key]) >= 3 else 0) for key, v in found[k].items()]
        out[k] = math.exp((WEATHER_TRUST * math.log(prior) + sum(ev)) / (WEATHER_TRUST + len(ev)))
    out["wet"] = min(out["wet"], out["light"])  # more rain never means longer queues than less rain
    out["soaked"] = min(out["soaked"], out["wet"])
    _WX_EFFECTS[id(all_metrics), before] = out
    return out


def expected_weather(slug, d, info):
    """((mm, highest temperature, strongest wind) forecast for a date, how far to trust it from 0 to 1). A day that has begun keeps
    the forecast it started with (collect.py saves it), so forecasts are checked against what we could have known that morning."""
    weather_days(info)
    if (info or {}).get("lat") is None or info.get("lon") is None:
        return DRY, 0
    w = ((_WEEK_WEATHER or {}).get(f"{info['lat']:.4f},{info['lon']:.4f}", {}).get("crowd") or {}).get(d.isoformat())
    ahead = (d - park_now(slug, info.get("tz")).date()).days
    return (tuple(w), 1 if ahead <= 2 else max(0.4, 1 - 0.1 * (ahead - 2))) if w else (DRY, 0)


def expected_factor(d, slug, info, all_metrics, cfg, weekday_f=None):
    """Crowd multiplier for a date at one attraction, with the reasons: weekday, holidays and the weather forecast."""
    f, why = day_factor(d, country_of(info or {}), cfg, weekday_f)
    w, trust = expected_weather(slug, d, info)
    if not trust:
        return f, why
    today = park_now(slug, (info or {}).get("tz")).date()
    wf, more = weather_factor(w, weather_effects(min(d, today).isoformat(), all_metrics, cfg))
    return f * wf ** trust, why + more


def forecast_park(slug, country, days, all_metrics, cfg, horizon=45):
    """Predicted crowd level for the next `horizon` days.

    Starts from the park's own recorded average wait with holiday, weekday and weather effects taken out, then applies
    each future day's weekday, holiday and (as far as it's forecast) weather effects. Once 14+ ordinary days are recorded,
    the weekday pattern is learned from the park's own data. Closed days come from the advertised schedule.
    "wait" is exact, for rankings and the crowd level; "show", "fam" and "thr" are in 5-minute steps, for display.
    """
    seen = [d for d in days if slug in all_metrics[d]]
    seen = [d for d in seen if not all_metrics[d][slug]["avail"].get("thin")] or seen  # a few readings aren't a day's average
    hist = [(date.fromisoformat(d), all_metrics[d][slug]["avg_wait"]) for d in seen]
    wf = list(WEEKDAY_PRIOR)
    plain = [(d, w) for d, w in hist if not schools_off(d.isoformat(), country, cfg)
             and d.isoformat() not in cfg.get("public_holidays", {}).get(country, [])]  # holidays would hide the weekday pattern
    if len(plain) >= 14:
        by = defaultdict(list)
        for d, w in plain:
            by[d.weekday()].append(w)
        mean_all = statistics.mean(w for _, w in plain) or 1
        for wd, v in by.items():
            if len(v) >= 2:
                wf[wd] = 0.5 * WEEKDAY_PRIOR[wd] + 0.5 * statistics.mean(v) / mean_all * statistics.mean(WEEKDAY_PRIOR)
    p_info = park_info().get(slug, {})
    effects = weather_effects(park_now(slug, p_info.get("tz")).date().isoformat(), all_metrics, cfg)
    base = statistics.mean(w / (day_factor(d, country, cfg, wf)[0] * weather_factor(day_weather(all_metrics[d.isoformat()][slug]), effects)[0])
                           for d, w in hist) if hist else None
    known = base is not None
    base = base or 18.0
    # family / thrill split: how each type's average compares with the whole park on recorded days
    ratio = {"family": [], "thrill": []}
    for d in days:
        m = all_metrics[d].get(slug)
        if not m or not m["avg_wait"]:
            continue
        kinds = {r["ride"]: r.get("kind") for r in m["now"]}
        for k in ratio:
            v = [r["avg"] for r in m["rides"] if kinds.get(r["ride"]) == k and r["avg"] > 0]
            if v:
                ratio[k].append(statistics.mean(v) / m["avg_wait"])
    kr = {"family": statistics.mean(ratio["family"]) if ratio["family"] else 0.8,
          "thrill": statistics.mean(ratio["thrill"]) if ratio["thrill"] else 1.4}
    has_kind = {k: bool(v) or not known for k, v in ratio.items()}
    sched, last = published(slug)
    has_sched = bool(last)
    out = []
    start = date.today()
    for i in range(horizon):
        d = start + timedelta(days=i)
        f, why = expected_factor(d, slug, p_info, all_metrics, cfg, wf)
        x = sched.get(d.isoformat())
        # past the last published date: not announced yet, so no forecast (seasonal parks are usually shut then)
        known = day_known(slug, d)
        tbc, is_open = known == "tbc", {"open": True, "closed": False, "tbc": False}.get(known)
        hours = None
        if x:
            hours = f'{datetime.fromisoformat(x["open"]).strftime("%H:%M")}–{datetime.fromisoformat(x["close"]).strftime("%H:%M")}'
        w = round(base * f, 1)
        out.append({"d": d.isoformat(), "open": is_open, "tbc": tbc, "hours": hours, "wait": w if is_open is not False else None, "show": r5(w) if is_open is not False else None,
                    "fam": r5(w * kr["family"]) if is_open is not False and has_kind["family"] else None,
                    "thr": r5(w * kr["thrill"]) if is_open is not False and has_kind["thrill"] else None,
                    "lv": level(w)[0] if is_open is not False else "none", "f": round(f, 2), "why": why})
    return {"days": out, "learned": len(hist), "has_history": known, "has_schedule": has_sched}


FORECAST_JS = """
const LVN={quiet:'Quiet',moderate:'Moderate',busy:'Busy',vbusy:'Very busy',none:'Closed'};
const WXN={sun:['☀️','Sunny'],fair:['🌤️','Mostly sunny'],partly:['⛅','Sunny spells'],cloudy:['☁️','Cloudy'],rain:['🌧️','Rain'],sleet:['🌨️','Sleet'],snow:['❄️','Snow'],storm:['⛈️','Thunderstorms'],fog:['🌫️','Fog']};
function cal(f,link){
  const first=new Date(f.days[0].d+'T12:00:00');const pad=(first.getDay()+6)%7;
  let h='<div class="cal">'+['Mon','Tue','Wed','Thu','Fri','Sat','Sun'].map(x=>`<div class="cal-h">${x}</div>`).join('')+'<div class="cal-pad"></div>'.repeat(pad);
  for(const x of f.days){const dt=new Date(x.d+'T12:00:00');const lbl=dt.toLocaleDateString('en-GB',{day:'numeric',month:'short'});
    const kk=x.open===false?'':(x.fam!=null?`<div class="cal-k">👨‍👩‍👧 Family ~${x.fam} min</div>`:'')+(x.thr!=null?`<div class="cal-k">⚡ Thrill ~${x.thr} min</div>`:'');
    const st=x.open===false?`<div class="cal-w">${x.tbc?'Hours not announced':'Closed'}</div>`:kk?`<div class="cal-w">${LVN[x.lv]}</div>${kk}`:`<div class="cal-w">~${x.show} min</div><div class="cal-l">${LVN[x.lv]}</div>`;
    h+=`<div class="cal-d lv-bg-${x.open===false?'none':x.lv}" title="${x.why.join(', ')||'Normal day'}${x.hours?' · open '+x.hours:''}${x.tbc?' · opening hours not announced yet':''}"><div class="cal-n"><span>${lbl}</span>${x.hours?`<span class="cal-o">${x.hours}</span>`:''}</div>${st}</div>`;}
  h+='</div><ul class="cal-list">';
  for(const x of f.days){const dt=new Date(x.d+'T12:00:00');
    if(x.tbc){const more=f.days.some(y=>y.d>x.d&&!y.tbc);h+=`<li class="cl-tbc"><div class="cl-d"><b>${more?'':'From '}${dt.toLocaleDateString('en-GB',{weekday:'short',day:'numeric',month:'short'})}</b></div><div class="cl-k"></div><span class="chip lv-none">Hours not announced yet</span></li>`;if(more)continue;break;}
    const st=x.open===false?'Closed':LVN[x.lv];
    const kk=x.open===false?'':[x.fam!=null?`👨‍👩‍👧 ~${x.fam} min`:'',x.thr!=null?`⚡ ~${x.thr} min`:''].filter(Boolean).join(' · ');
    h+=`<li><div class="cl-d"><b>${dt.toLocaleDateString('en-GB',{weekday:'short',day:'numeric',month:'short'})}</b>${x.hours?`<span>${x.hours}</span>`:''}</div>`+
       `<div class="cl-k">${kk}</div><span class="chip lv-${x.open===false?'none':x.lv}">${st}</span></li>`;}
  return h+'</ul>';
}
function monthCal(f,y,m){
  const by={};f.days.forEach(x=>by[x.d]=x);const today=f.days[0].d;
  const first=new Date(y,m,1,12),n=new Date(y,m+1,0,12).getDate(),pad=(first.getDay()+6)%7;
  let h=`<div class="fcm-t">${first.toLocaleDateString('en-GB',{month:'long',year:'numeric'})}</div><div class="cal cal-sm">`+['M','T','W','T','F','S','S'].map(x=>`<div class="cal-h">${x}</div>`).join('')+'<div class="cal-pad"></div>'.repeat(pad);
  for(let d=1;d<=n;d++){const iso=`${y}-${String(m+1).padStart(2,'0')}-${String(d).padStart(2,'0')}`,x=by[iso];
    if(!x){h+=`<div class="cal-d lv-bg-none cal-off"><div class="cal-n">${d}</div><div class="cal-l">${iso<today?'':'–'}</div></div>`;continue;}
    h+=`<div class="cal-d lv-bg-${x.open===false?'none':x.lv}${iso===today?' cal-today':''}" title="${new Date(iso+'T12:00:00').toLocaleDateString('en-GB',{weekday:'long',day:'numeric',month:'long'})}${x.hours?' · open '+x.hours:x.open===false?(x.tbc?' · hours not announced':' · closed'):''}"><div class="cal-n">${d}</div><div class="cal-l">${x.open===false?(x.tbc?'TBC':'Closed'):'~'+x.show+'m'}</div></div>`;}
  return h+'</div><div class="fcm-k"><span class="chip lv-quiet">Quiet</span><span class="chip lv-moderate">Moderate</span><span class="chip lv-busy">Busy</span><span class="chip lv-vbusy">Very busy</span></div>';
}
(function(){
  const box=document.getElementById('fc7');if(!box||typeof FC1==='undefined'||!FC1)return;
  const wk=FC1.days.slice(0,7);
  box.innerHTML=wk.map((x,i)=>{const dt=new Date(x.d+'T12:00:00');
    return `<div class="fc7-d lv-bg-${x.open===false?'none':x.lv}" data-d="${x.d}">`+
      `<div class="fc7-w">${i===0?'Today':dt.toLocaleDateString('en-GB',{weekday:'short'})}</div><div class="fc7-n">${dt.getDate()}</div>`+
      `<div class="fc7-l">${x.open===false?(x.tbc?'TBC':'Closed'):LVN[x.lv]}</div>${x.wx?`<div class="fc7-s" role="img" aria-label="${WXN[x.wx[0]][1]}">${WXN[x.wx[0]][0]}</div>`:''}${x.av!=null?`<button type="button" class="fc7-a" data-av aria-label="Ride availability ${x.av}%, see each ride"><i aria-hidden="true">🛠️</i>${x.av}%</button>`:''}</div>`;}).join('');
  return;
  const pop=document.createElement('div');pop.className='fcpop';document.body.appendChild(pop);let t=null;
  function show(el){clearTimeout(t);const d=new Date((el.dataset.d||wk[0].d)+'T12:00:00');pop.innerHTML=monthCal(FC1,d.getFullYear(),d.getMonth());
    pop.classList.add('on');const r=box.getBoundingClientRect(),w=pop.offsetWidth;
    let left=r.left+window.scrollX;left=Math.max(8,Math.min(left,document.documentElement.clientWidth-w-8));
    pop.style.left=left+'px';pop.style.top=(r.bottom+window.scrollY+8)+'px';}
  box.querySelectorAll('.fc7-d').forEach(el=>el.addEventListener('mouseenter',()=>show(el)));
  box.addEventListener('mouseleave',()=>{t=setTimeout(()=>pop.classList.remove('on'),120);});
})();
function bestDays(f,n){return f.days.filter(x=>x.open!==false).slice().sort((a,b)=>a.f-b.f||a.d.localeCompare(b.d)).slice(0,n);}
function bestList(f,n){return '<ol class="bestdays">'+bestDays(f,n).map(x=>{const dt=new Date(x.d+'T12:00:00');
  return `<li><strong>${dt.toLocaleDateString('en-GB',{weekday:'short',day:'numeric',month:'short'})}</strong>${x.hours?` <span class="sub">${x.hours}</span>`:''} <span class="chip lv-${x.lv}">${x.fam!=null||x.thr!=null?LVN[x.lv]:'~'+x.show+' min'}</span>`+
    (x.fam!=null||x.thr!=null?`<div class="sub" style="margin:2px 0 0">${x.fam!=null?'Family rides ~'+x.fam+' min':''}${x.fam!=null&&x.thr!=null?' · ':''}${x.thr!=null?'Thrill rides ~'+x.thr+' min':''}</div>`:'')+
    `<span class="sub">${x.why.length?x.why.join(', '):''}</span></li>`;}).join('')+'</ol>';}
"""

FORECAST_CSS = """
.cal-list{display:none;list-style:none;margin:0;padding:0}
.cal-list li{display:grid;grid-template-columns:auto 1fr auto;gap:8px;align-items:center;padding:8px 2px;border-bottom:1px solid var(--line);font-size:13.5px}
.cal-list .cl-d b{display:block}.cal-list .cl-d span{font-size:12px;color:var(--mute)}.cal-list .cl-k{font-size:12.5px;color:var(--mute);text-align:right}
.cal-list .chip{white-space:nowrap}.chip.lv-none{background:var(--soft);color:var(--mute);border:1px solid var(--line)}
@media(max-width:640px){.cal:not(.cal-sm){display:none}.cal-list{display:block}}

.fc7wrap{margin-top:12px;background:var(--soft);border:1px solid var(--line);border-radius:14px;padding:10px 12px}
.fc7-h{display:flex;justify-content:space-between;align-items:baseline;gap:10px;font-weight:700;font-size:14px;margin-bottom:8px}.fc7-h small{font-weight:500;color:var(--mute);font-size:12px}
.fc7{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:6px}
.fc7-d{border-radius:10px;padding:6px 4px;text-align:center;color:#fff}
@media(max-width:640px){.fc7{gap:4px}.fc7-l{display:none}.fc7-n{font-size:16px}.fc7-w{font-size:10px!important}.fc7-h{flex-wrap:wrap}.cal{gap:3px}.cal-d{min-height:56px;padding:4px}.cal-k{display:none}.cal-n .cal-o{display:none}.cal-w{font-size:12px}.cal-h{font-size:10px}}
.fc7-w{font-size:11px;font-weight:700;text-transform:uppercase;opacity:.95}.fc7-n{font-size:18px;font-weight:800;line-height:1.1}.fc7-l{font-size:11px;opacity:.92}
.fcpop{position:absolute;z-index:60;width:360px;max-width:calc(100vw - 16px);background:var(--card);border:1px solid var(--line);border-radius:14px;box-shadow:0 18px 50px rgba(27,23,54,.25);padding:12px 14px;display:none;pointer-events:none}
.fcpop.on{display:block}.fcm-t{font-weight:700;font-size:15px;margin-bottom:8px}
.cal-sm{gap:4px}.cal-sm .cal-d{min-height:40px;padding:4px 5px;border-radius:7px}.cal-sm .cal-n{font-size:11px}.cal-sm .cal-l{font-size:10.5px;font-weight:700}
.cal-off{opacity:.55}.cal-today{outline:2px solid var(--ink);outline-offset:1px}.fcm-k{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}.fcm-k .chip{font-size:11px}
.cal{overflow:hidden;display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:6px}
.cal-h{font-size:12px;font-weight:700;color:var(--mute);text-align:center;text-transform:uppercase;letter-spacing:.05em}
.cal-d{min-width:0;overflow:hidden;overflow-wrap:anywhere;border-radius:10px;padding:7px 8px;min-height:74px;color:#fff;cursor:default}
.cal-k{font-size:11px;font-weight:600;opacity:.95;margin-top:1px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.cal-sm .cal-k{display:none}.cal-n{font-size:12px;font-weight:700;opacity:.95;display:flex;justify-content:space-between;gap:4px;white-space:nowrap}.cal-n .cal-o{font-weight:600;opacity:.9;font-size:10.5px;overflow:hidden;text-overflow:ellipsis}.cal-w{font-size:16px;font-weight:800;margin-top:2px}.cal-l,.cal-o{font-size:11px;opacity:.9}
.lv-bg-quiet{background:var(--quiet)}.lv-bg-moderate{background:var(--moderate)}.lv-bg-busy{background:var(--busy)}.lv-bg-vbusy{background:var(--vbusy)}
.lv-bg-none{background:var(--soft);color:var(--mute);border:1px dashed var(--line)}
.bestdays{margin:0;padding-left:20px}.bestdays li{margin:6px 0;font-size:14.5px}.bestdays .chip{margin:0 6px}
.fc-grid{display:grid;grid-template-columns:1fr;gap:18px}@media(min-width:1000px){.fc-grid{grid-template-columns:minmax(0,2fr) minmax(0,1fr)}}
"""


def forecast_page(fcs, info, labels, cfg):
    opts = "".join(f'<option value="{esc(sl)}">{esc(labels.get(sl, sl))} ({esc(country_of(info[sl]))})</option>'
                   for sl in sorted(fcs, key=lambda x: (country_of(info[x]), labels.get(x, x).lower())))
    hero = ('<span class="eyebrow">📅 Crowd forecast</span><h1>When is the best time to visit?</h1>'
            '<p class="lead">Predicted crowd levels for the next 30 days, based on the queues we record, the day of the week, '
            'school and public holidays, and each park\'s published opening days.</p>'
            f'<div class="pills"><a class="pill" href="../index.html">← Home</a><select id="fcpark" aria-label="Choose a visitor attraction">{opts}</select></div>')
    body = ('<div class="fc-grid"><section class="card"><div class="park-head"><div><h2 id="fctitle"></h2><div class="sub" id="fcsub"></div></div>'
            f'</div>{legend_html()}<div id="fccal"></div></section>'
            '<section class="card"><h2>⭐ Best days to go</h2><div class="sub">Quietest predicted open days in the next 30 days.</div><div id="fcbest"></div></section></div>'
            '<section class="card"><h2>Every attraction: best day in the next 2 weeks</h2><div class="tablewrap"><table><thead><tr><th>Attraction</th><th>Best day</th>'
            '<th class="n">Predicted wait</th><th>Next weekend</th></tr></thead><tbody id="fcall"></tbody></table></div></section>'
            '<div class="card"><h2>How the forecast works</h2><p class="sub">We don\'t have gate numbers, so the forecast predicts how busy each park feels, '
            'measured as the average posted queue across its rides. It starts from the waits we have recorded at that park, then adjusts for the day of the week, '
            'school holidays, public holidays and peak dates in that country (editable in config.json), and the weather forecast for about the next nine days. Closed days come from the park\'s published calendar. '
            'With only a few days recorded the weekday pattern is a typical one; after two weeks it is learned from the park itself, and it keeps improving '
            'as more days are recorded.</p></div>')
    js = FORECAST_JS + """
const sel=document.getElementById('fcpark');
function show(sl){const f=FC[sl];if(!f)return;sel.value=sl;history.replaceState(null,'','#'+sl);
  document.getElementById('fctitle').innerHTML=`<a href="../parks/${sl}.html" style="color:inherit">${f.label}</a>`;
  document.getElementById('fcsub').textContent=(f.has_history?`Based on ${f.learned} day${f.learned==1?'':'s'} of recorded queues`:'No queues recorded here yet, so this uses a typical park')+
    (f.has_schedule?'':' · opening days not published, so every day is shown');
  document.getElementById('fccal').innerHTML=cal(f);document.getElementById('fcbest').innerHTML=bestList(f,5);}
sel.addEventListener('change',()=>show(sel.value));
document.getElementById('fcall').innerHTML=Object.entries(FC).sort((a,b)=>a[1].label.localeCompare(b[1].label)).map(([sl,f])=>{
  const two={...f,days:f.days.slice(0,14)};const b=bestDays(two,1)[0];
  const we=f.days.find(x=>new Date(x.d+'T12:00:00').getDay()===6);
  const fmt=x=>new Date(x.d+'T12:00:00').toLocaleDateString('en-GB',{weekday:'short',day:'numeric',month:'short'});
  return `<tr><td><a href="#${sl}" onclick="show('${sl}');window.scrollTo({top:0,behavior:'smooth'});return false">${f.label}</a></td>`+
    `<td>${b?fmt(b):'Closed'}</td><td class="n">${b?`<span class="chip lv-${b.lv}">~${b.show} min</span>`:'–'}</td>`+
    `<td>${we?(we.open===false?`<span class="sub">${we.tbc?'TBC':'Closed'}</span>`:`<span class="chip lv-${we.lv}">${LVN[we.lv]}</span>`):'–'}</td></tr>`;}).join('');
const h=location.hash.slice(1);show(FC[h]?h:sel.value);
"""
    script = f'<script>const FC={json.dumps(fcs)};' + js + '</script>'
    return page("Theme park crowd forecast: the best days to visit", hero, f"<style>{FORECAST_CSS}{MINI_CSS}</style>" + body, cfg, script,
                desc=f"Crowd forecasts for {len(fcs)} theme parks in the UK, Europe, the Americas, Asia and Australia. Pick a park to see its quietest and busiest days before you book.",
                path="forecast/index.html")


DAYS_CSS = _asset("days.css")
DAYS_JS = HEAT_JS + _asset("days.js")


def avg_step(v):
    """A forecast averaged over a park's rides, in 5-minute steps, with 1 standing for "under 5": at a quiet park (Paultons, 22 Dec)
    averages of 1 or 2 minutes would otherwise read as no queue at all. assets/heat.js shows it as <5."""
    return None if v is None else r5(v) or (1 if v >= 0.5 else 0)


_HEAT = {}  # each attraction's day is needed by its dated page, the today page and the ride files


def day_heat(slug, m, day, days, all_metrics):
    """An attraction's queue and ride availability, hour by hour, actual and forecast (Daz, 22 Dec), averaged over its rides.
    None where nothing was recorded, or where fewer than half the rides have a forecast. Hours gone keep the morning's
    forecast, compared over the rides that ran; hours to come use the same forecast as the attraction pages.
    "r" has the same four rows for each ride, for write_ride_heat."""
    if (slug, day, id(m)) in _HEAT:
        return _HEAT[slug, day, id(m)]
    _HEAT[slug, day, id(m)] = None
    adv = advertised_hours().get((slug, day))
    first, last = (adv[0], adv[1] if adv[4].date() == adv[3].date() else "24:00") if adv else ("00:00", "24:00")
    inside = lambda h: f"{h}:59" >= first and f"{h}:00" < last
    rides = m["rides"]
    act_q, fc_q = defaultdict(list), defaultdict(list)
    for r in rides:
        for h, v in r.get("hourly", {}).items():
            if inside(h):
                act_q[h].append((v, r.get("fc_show", {}).get(h)))
        for h, v in r.get("fc_show", {}).items():
            if inside(h):
                fc_q[h].append(v)
    if not act_q:  # nothing ran inside the advertised hours: no comparison to make
        return None
    # availability: the share of each hour's readings with the ride running; a ride that unexpectedly never opened counts as 0
    act_a, ran_a = defaultdict(list), {}
    for r in rides:
        n = defaultdict(lambda: [0, 0])
        for t, w in r.get("series") or []:
            if first <= t <= last and inside(t[:2]) and not (r.get("closed_from") and t >= r["closed_from"]):
                n[t[:2]][0] += 1
                n[t[:2]][1] += w is not None
        for h, (k, on) in n.items():
            act_a[h].append(100 * on / k)
        ran_a[r["ride"]] = {h: round(100 * on / k) for h, (k, on) in n.items()}
    dead = {r["ride"] for r in m["avail"].get("unplanned", [])}
    for h in act_a:
        act_a[h] += [0.0] * len(dead)
    af = avail_forecast(slug, day, days, all_metrics)
    off = {r["ride"] for r in m["avail"].get("scheduled", [])}
    expect = af["expect"] - off
    fc_a = defaultdict(list)
    for name in expect:
        for h, v in af["hourly"].get(name, {}).items():
            if inside(h):
                fc_a[h].append(v)
    newest = max(act_q)
    hours = set(act_q) | {h for h, v in fc_q.items() if 2 * len(v) >= len(rides) and (adv or h < newest)}
    if adv:
        hours |= {f"{h:02d}" for h in range(24) if inside(f"{h:02d}")}
    out = []
    for h in sorted(hours):
        ran = act_q.get(h, [])
        both = [f for _, f in ran if f is not None]
        exp = both if ran else fc_q.get(h, [])
        enough = exp and 2 * len(exp) >= (len(ran) or len(rides))
        fa = fc_a.get(h, [])
        out.append([h, round(statistics.mean(v for v, _ in ran)) if ran else None, avg_step(statistics.mean(exp)) if enough else None,
                    round(statistics.mean(act_a[h])) if act_a.get(h) else None,
                    round(statistics.mean(fa)) if fa and 2 * len(fa) >= len(expect) else None])
    whole = lambda d, h: None if d.get(h) is None else round(d[h])
    per, a = {}, m["avail"]
    owed = lambda r: max(r["open_min"], round(a["park_hours"] * 60) if a.get("advertised") else r["possible_min"])  # as on the ride pages
    # queue, forecast queue, % of the hour running and forecast %, by hour; then the day's averages: forecast queue, availability
    # (against the whole day, so closing early counts, as in the park's total) and forecast availability
    for r in rides:
        q, fq, fa = r.get("hourly", {}), r.get("fc_show", {}), af["hourly"].get(r["ride"], {})
        hs = [x[0] for x in out]
        per[r["ride"]] = [[whole(q, h) for h in hs], [None if fq.get(h) is None else r5(fq[h]) for h in hs], [ran_a[r["ride"]].get(h) for h in hs], [whole(fa, h) for h in hs],
                          None if r.get("fc_avg") is None else r5(r["fc_avg"]), round(100 * r["open_min"] / owed(r)) if owed(r) and not no_figure(a) else None,
                          whole(af["rides"], r["ride"])]
    _HEAT[slug, day, id(m)] = {"h": out, "f": round(af["pct"]) if af["n"] else None, "r": per}
    return _HEAT[slug, day, id(m)]


def heat_file(country):
    return re.sub(r"[^a-z]+", "-", country.lower()).strip("-") + ".json"


def write_ride_heat(day, metrics, days, all_metrics):
    """docs/days/<day>/<country>.json: every ride's heat maps, fetched when a visitor opens a park's list of rides (Daz, 22 Dec),
    so the day page itself stays small. {park: {"h": hours, "r": {ride: day_heat's figures + its worst queue, for the colours}}}"""
    info, by = park_info(), defaultdict(dict)
    for slug, m in metrics.items():
        ht = day_heat(slug, m, day, days, all_metrics)
        if ht:
            worst = {r["ride"]: r.get("ravg") for r in m["now"]}
            by[country_of(info.get(slug, {})) or "Other"][slug] = {
                "h": [x[0] for x in ht["h"]], "r": {n: rows + [worst.get(n) or 0] for n, rows in ht["r"].items()}}
    folder = os.path.join(OUT, "days", day)
    os.makedirs(folder, exist_ok=True)
    for c, d in by.items():
        with open(os.path.join(folder, heat_file(c)), "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, separators=(",", ":"))


def write_ride_order(days, all_metrics):
    """docs/days/order/<country>.json: {park: {ride: [popularity rank or 0, area]}}, for the ride list's A to Z, popularity and area
    choices (Daz, 23 Dec). One set for every day page, so days gone by needn't be rewritten when a rank moves."""
    info, by = park_info(), defaultdict(dict)
    for slug, p in info.items():
        have = [d for d in days if slug in all_metrics[d]]
        if not have:
            continue
        rank = {n: v[1] for n, v in popularity(slug, days, all_metrics).items() if v[0] > 0}
        area = {r["ride"]: ride_area(r) for r in all_metrics[have[-1]][slug]["now"]}
        known = set(area.values())
        for d in reversed(have[-LOOKBACK_DAYS:-1]):  # rides that have since dropped out of the feeds
            for r in all_metrics[d][slug]["now"]:
                area.setdefault(r["ride"], ride_area(r) if ride_area(r) in known else "")
        by[country_of(p) or "Other"][slug] = {n: [rank.get(n, 0), area.get(n, "")] for n in sorted(area.keys() | rank.keys())}
    folder = os.path.join(OUT, "days", "order")
    os.makedirs(folder, exist_ok=True)
    for c, d in by.items():
        with open(os.path.join(folder, heat_file(c)), "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, separators=(",", ":"))


def card_now(slug, days, all_metrics):
    """now_badge for a card on "Today in full": [class, words] and, if it is still to open, today's opening and closing times (ms)."""
    last = next((all_metrics[d][slug] for d in reversed(days) if slug in all_metrics[d]), None)
    cls, txt, flips = now_badge(slug, last)
    adv = advertised_hours().get((slug, park_now(slug, PARK_TZ.get(slug)).date().isoformat()))
    return [cls, txt] + ([int(adv[3].timestamp() * 1000), int(adv[4].timestamp() * 1000)] if flips and adv and adv[3].tzinfo else [])


def card_hours(slug, day, live):
    """That day's opening hours, in the attraction's local time. If it hasn't opened yet today, today's hours, next to its status."""
    if live:
        day = max(day, park_now(slug, PARK_TZ.get(slug)).date().isoformat())
    adv = advertised_hours().get((slug, day))
    if adv:
        return f"{adv[0]} to {adv[1]}"
    if any(p == slug for p, _ in advertised_hours()):  # it publishes hours, but none for this day
        return "No hours published today" if live else "Hours not recorded"
    return "Hours not published"


def day_page(day, metrics, labels, cfg, prev_day, next_day, days, all_metrics, own=None, ahead=(), avail=False):
    """A day at a glance (Daz, 22 Dec): only the attractions in the country picked on the main page's map, one folded card each.
    #<country> or #<attraction> in the address says what to show; with neither, the last pick on this device, else a list of countries.
    Live queues, best times and the ride heat maps are on the attraction pages, so they aren't repeated here.
    own: for the "today" page (today_page), {park: its own local day}; ahead: its forecast cards, for attractions yet to open.
    avail: the same page about ride availability (Daz, 23 Dec: "the same thing" there), in docs/availability."""
    info = park_info()
    today = day >= datetime.now(ZoneInfo("Europe/London")).date().isoformat()  # the UK's today, even once Asia has started tomorrow
    parks = []
    for slug, m in sorted(metrics.items(), key=lambda x: -x[1]["avg_wait"]):
        rides = sorted(m["rides"], key=lambda r: (-r["avg"], r["ride"]))  # every ride that opened, as counted by the availability figure
        parks.append({
            "s": slug, "l": labels.get(slug, slug), "c": country_of(info.get(slug, {})) or "Other",
            "avg": round(m["avg_wait"]), "lv": level(m["avg_wait"])[0], "lvn": level(m["avg_wait"])[1],
            "o": card_hours(slug, own[slug] if own else day, bool(own)), "now": card_now(slug, days, all_metrics) if own else None,
            "peak": [round(m["peak_wait"]), m["peak_time"]],
            "down": [m["rides_with_downtime"], m["total_downtime_min"]],
            "wx": [round(m["temp_min"]), round(m["temp_max"]), round(m["rain_mm"] or 0, 1)] if m["temp_min"] is not None else None,
            "av": round(m["avail"]["pct"]) if m["avail"]["pct"] is not None else None, "avl": avail_level(m["avail"]["pct"]),
            "ht": {k: v for k, v in (day_heat(slug, m, own[slug] if own else day, days, all_metrics) or {}).items() if k != "r"} or None,
            "d": f'{own[slug] if own else day}/{heat_file(country_of(info.get(slug, {})) or "Other")}',  # its rides' heat maps
            "y": nice_date(own[slug], False) if own and own[slug] != day else 0,  # on the today page: its day, where it isn't the UK's
            "r": [[r["ride"], round(r["avg"])] for r in rides]})
        if avail:
            parks[-1] = avail_card(parks[-1], slug, m, own[slug] if own else day, days, all_metrics, bool(own))
    parks += [avail_ahead(c, c["s"], days, all_metrics) for c in ahead] if avail else ahead
    foot = f'<a class="dnav" href="../days/{"today" if own is not None else day}.html">📊 Queue times for this day →</a>' if avail else \
        f'<a class="dnav" href="../availability/{"index" if own is not None else day}.html">🛠️ Ride availability for this day →</a>'
    return day_shell(day, parks, prev_day, next_day, cfg, today, foot, avail=avail, title=f"Today, {nice_date(day).rsplit(' ', 1)[0]}" if own is not None else None)


def day_shell(day, parks, prev_day, next_day, cfg, today, foot, forecast=False, title=None, avail=False):
    """The page around the cards, the same for days gone, today and forecasts. assets/days.js draws the cards from `parks`."""
    home, what = ("index", "readings") if avail else ("today", "queue times")
    nav = (step_link(prev_day, True, home, "pill dnav") if prev_day else "") + \
          (step_link(next_day, False, home, "pill dnav") if next_day else "")
    hero = (f'<div class="ch"><a class="ch-b" href="../index.html" aria-label="Main page" title="Main page">←</a>'
            f'<div><h1>{"🛠️ Ride availability<br>" if avail else ""}{esc(f"Today, {nice_date(day, False)}" if avail and title else title or nice_date(day))}</h1><p class="lead" id="dlead">{len(parks)} attractions with {what}</p></div></div>'
            f'<div class="pills">{nav}</div>')
    body = (f'<style>{CARDS_CSS}{DPL_CSS}{DAYS_CSS}</style>'
            '<a class="card dsel" href="../index.html#mapcard"><span class="pc-i">🗺️</span><span class="pc-t"><b id="dname">All countries</b>'
            '<small>Click here to change</small></span><span class="pc-a"></span></a>'
            '<div id="dlist"></div>'
            f'<p class="dav">{foot}</p>' + (AVAIL_NOTE + AVAIL_HOW if avail else "")) if parks else \
        f'<style>{CARDS_CSS}{DPL_CSS}{DAYS_CSS}</style><div class="card"><p class="sub">No visitor attractions were open on this day.</p></div>'
    data = json.dumps(parks, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    script = (f'<script>const PARKS={data},LATEST={int(today)},FCAST={int(forecast)},AVAIL={int(avail)},'
              f'BUILT={json.dumps(BUILD_ID)},CNAME={json.dumps(CHIP_NAME)},FAR={json.dumps(sorted(FAR_COUNTRIES))};{DAYS_JS}</script>') if parks else ""
    if forecast:  # these addresses last a week, so they stay out of search results
        return page(f"Theme park {'ride availability' if avail else 'queue'} forecast, {nice_date(day)}", hero, body, cfg, script, "cards days", index=False)
    if avail:
        when = "today" if title else f"on {nice_date(day)}"
        return page("Theme park ride availability and closures " + ("today" if title else nice_date(day).split(" ", 1)[1]), hero, body, cfg, script, "cards days",
                    desc=f"Which theme park rides were running {when}: ride availability, temporary delays and closures at each attraction, with planned closures left out.",
                    path=f"availability/{'index' if title else day}.html")
    return page("Theme park queue times today: every attraction in full" if title else f"Theme park queue times, {nice_date(day)}", hero, body, cfg, script, "cards days",
                desc=("Today's average and peak queues, opening hours and ride availability at every theme park we follow, against our forecast." if title else
                      f"Average and peak queue times, weather and ride availability at {len(parks)} theme parks on {nice_date(day)}, ride by ride."),
                path=f"days/{'today' if title else day}.html")


FORECAST_DAYS = 7  # days after today with a forecast page: what the crowd forecast on the attraction pages covers


def forecast_day(slug, p, day, fc, days, all_metrics, cfg):
    """One attraction on a day to come: (its card, its rides' heat maps or None), from the same forecasts as its own page and
    the reels: fc (forecast_park with crowd_extras) for the day, qfc_for and week_ahead for the hours and rides."""
    card = {"s": slug, "l": p["label"], "c": country_of(p) or "Other", "r": []}
    x = next((x for x in fc["days"] if x["d"] == day), None)
    seen = [d for d in days if slug in all_metrics[d]]
    recent = bool(seen) and (date.fromisoformat(day) - date.fromisoformat(seen[-1])).days <= LOOKBACK_DAYS
    if not x or x["open"] is False:
        return {**card, "no": "Opening hours not announced yet" if x and x["tbc"] else "Closed this day"}, None
    if not fc["has_history"] or x["open"] is None and not recent:
        return {**card, "no": "Not enough recent readings for a forecast"}, None
    wk, af = week_ahead(slug, days, all_metrics)
    live = {norm(k): v for k, v in tpw().get(slug, {}).get("live", {}).items()}
    qf = qfc_for(slug, day, days, all_metrics, cfg)
    adv = advertised_hours().get((slug, day))
    if adv:
        a, b = int(adv[0][:2]), int(adv[1][:2]) + (1 if adv[1][3:] != "00" else 0)
        hours = [f"{h % 24:02d}" for h in range(a, max(b + (24 if adv[4].date() > adv[3].date() else 0), a + 1))]
    else:
        hours = sorted({h for v in qf.values() for h in v})
        if len(hours) > 16:  # a feed that never stops says nothing about when the attraction is open
            hours = []
    expect = [n for n in af["rides"] if n in af["expect"] and live.get(norm(n)) != "REFURBISHMENT"]
    worst = {r["ride"]: r.get("ravg") for d in seen[-LOOKBACK_DAYS:] for r in all_metrics[d][slug]["now"]}
    mean = lambda v: statistics.mean(v) if v else None
    step = lambda v: None if v is None else r5(v)
    whole = lambda v: None if v is None else round(v)
    rides, avgs = {}, {}
    for n in expect:
        q, a = qf.get(n, {}), af["hourly"].get(n, {})
        avgs[n] = mean([q[h] for h in hours if h in q] or list(q.values()))
        rides[n] = [[], [step(q.get(h)) for h in hours], [], [whole(a.get(h)) for h in hours], step(avgs[n]), None, whole(af["rides"][n]), worst.get(n) or 0]
    row = []
    for h in hours:  # averaged over the rides, blank where fewer than half have a forecast
        q = [qf[n][h] for n in expect if h in qf.get(n, {})]
        a = [af["hourly"][n][h] for n in expect if h in af["hourly"].get(n, {})]
        row.append([h, None, avg_step(mean(q)) if 2 * len(q) >= len(expect) else None, None, whole(mean(a)) if 2 * len(a) >= len(expect) else None])
    peak = max((v for v in row if v[2] is not None), key=lambda v: v[2], default=None)
    av = x.get("av")
    if adv and adv[4].tzinfo and adv[4] > park_now(slug, p.get("tz")):
        card["pl"] = 1  # Your daily plan can plan any day whose hours are announced (Daz, 22 and 24 Dec)
    card.update({"avg": x["show"], "lv": x["lv"], "lvn": level(x["wait"])[1], "o": f"{adv[0]} to {adv[1]}" if adv else "Hours not published, check it's open",
                 "av": av, "avl": avail_level(av), "peak": [peak[2], f"{peak[0]}:00"] if peak and peak[2] >= 5 else None, "why": x["why"], "wx": x.get("wx"),
                 "ht": {"h": row} if any(v[2] is not None or v[4] is not None for v in row) else None,
                 "d": f"forecast-{day}/{heat_file(card['c'])}",
                 "r": [[n, step(avgs[n])] for n in sorted(expect, key=lambda n: (-(avgs[n] or 0), n))]})
    return card, {"h": hours, "r": rides}


def write_forecast_days(days, all_metrics, fcs, labels, cfg):
    """docs/days/forecast-<date>.html, the same in docs/availability, and the rides' files both use, for the week after the UK's today (Daz, 22 Dec: "go to the future day ...
    see forecast with no actual for each park and ride"). They have names of their own because <date>.html may already hold
    readings from Asia. Once a day arrives, its forecast address leads to the today page for a week, then goes."""
    folder, uk = os.path.join(OUT, "days"), datetime.now(ZoneInfo("Europe/London")).date()
    avail_folder = os.path.join(OUT, "availability")
    dates = [(uk + timedelta(days=i)).isoformat() for i in range(1, FORECAST_DAYS + 1)]
    for f in glob.glob(os.path.join(folder, "forecast-????-??-??.html")) + glob.glob(os.path.join(avail_folder, "forecast-????-??-??.html")):
        d, (to, name) = os.path.basename(f)[9:19], ("today.html", "Today in full") if os.path.dirname(f) == folder else ("index.html", "Ride availability today")
        if d not in dates:
            shutil.rmtree(f[:-5], ignore_errors=True)
            if d < (uk - timedelta(days=7)).isoformat() or d > dates[-1]:
                os.remove(f)
            else:
                with open(f, "w", encoding="utf-8") as out:
                    out.write('<!doctype html><meta charset="utf-8"><meta name="robots" content="noindex"><title>' + name + '</title><script>location.replace("' + to + '"+location.hash)</script>'
                              f'<meta http-equiv="refresh" content="1;url={to}"><a href="{to}">{name}</a>')
    info = park_info()
    for i, d in enumerate(dates):
        cards, by = [], defaultdict(dict)
        for slug, p in info.items():
            card, heat_ = forecast_day(slug, {**p, "label": labels.get(slug, p["label"])}, d, fcs[slug], days, all_metrics, cfg)
            cards.append(card)
            if heat_:
                by[card["c"]][slug] = heat_
        os.makedirs(os.path.join(folder, f"forecast-{d}"), exist_ok=True)
        for c, v in by.items():
            with open(os.path.join(folder, f"forecast-{d}", heat_file(c)), "w", encoding="utf-8") as f:
                json.dump(v, f, ensure_ascii=False, separators=(",", ":"))
        steps = f"forecast-{dates[i - 1]}" if i else "today", f"forecast-{dates[i + 1]}" if i + 1 < len(dates) else None
        with open(os.path.join(folder, f"forecast-{d}.html"), "w", encoding="utf-8") as f:
            f.write(day_shell(d, cards, *steps, cfg, False, f'<a class="dnav" href="../availability/forecast-{d}.html">🛠️ Ride availability forecast for this day →</a>'
                              '<br><br><a href="../forecast/index.html">📅 Crowd forecast for later days →</a>', forecast=True))
        with open(os.path.join(avail_folder, f"forecast-{d}.html"), "w", encoding="utf-8") as f:
            f.write(day_shell(d, [avail_ahead(c, c["s"], days, all_metrics) for c in cards], *steps, cfg, False,
                              f'<a class="dnav" href="../days/forecast-{d}.html">📊 Queue forecast for this day →</a>', forecast=True, avail=True))


def today_page(days, all_metrics, labels, cfg, fcs):
    """days/today.html, "Today in full": every attraction on its own local day (Daz, 22 Dec). Those that haven't opened yet
    are listed last with today's forecast and no actual figures (Daz, 23 Dec: at 2am LEGOLAND showed yesterday's queues under
    today's date, "which can't exist"); ones closed today are left out. Their rides' files are in docs/days/today/.
    Returns two pages: this one, and the same about ride availability (availability/index.html)."""
    on, waiting = local_days(days, all_metrics)
    own, ahead, by, info = {}, [], defaultdict(dict), park_info()
    uk = datetime.now(ZoneInfo("Europe/London")).date().isoformat()
    for park in sorted(waiting):
        day, p = park_now(park, PARK_TZ.get(park)).date().isoformat(), info.get(park)
        if not p:
            continue
        card, heat_ = forecast_day(park, {**p, "label": labels.get(park, p["label"])}, day, fcs[park], days, all_metrics, cfg)
        if heat_:
            card.update(fc=1, now=card_now(park, days, all_metrics), y=nice_date(day, False) if day != uk else 0, d=f"today/{heat_file(card['c'])}")
            ahead.append(card)
            by[card["c"]][park] = heat_
    folder = os.path.join(OUT, "days", "today")
    shutil.rmtree(folder, ignore_errors=True)
    os.makedirs(folder)
    for c, v in by.items():
        with open(os.path.join(folder, heat_file(c)), "w", encoding="utf-8") as f:
            json.dump(v, f, ensure_ascii=False, separators=(",", ":"))
    for park in {p for d in days[-3:] for p in all_metrics[d]}:
        now = park_now(park, PARK_TZ.get(park)).date().isoformat()
        d = on.get(park) or (now if park in all_metrics.get(now, {}) and park not in waiting else None)
        if d:
            own[park] = d
    return [day_page(uk, {p: all_metrics[d][p] for p, d in own.items()}, labels, cfg,
                     next((d for d in reversed(days) if d < uk), None),
                     f"forecast-{(date.fromisoformat(uk) + timedelta(days=1)).isoformat()}", days, all_metrics, own, ahead, avail) for avail in (False, True)]


UK_NATIONS = {"England", "Scotland", "Wales", "Northern Ireland", "United Kingdom"}
FLAGS = {"United Kingdom": "🇬🇧", "France": "🇫🇷", "Germany": "🇩🇪", "Italy": "🇮🇹", "Netherlands": "🇳🇱", "Belgium": "🇧🇪",
         "Spain": "🇪🇸", "Denmark": "🇩🇰", "Sweden": "🇸🇪", "Poland": "🇵🇱", "Austria": "🇦🇹", "Switzerland": "🇨🇭"}


def country_of(p):
    c = p.get("country") or ""
    return "United Kingdom" if c in UK_NATIONS else c


CHIP_NAME = {"United Kingdom": "UK", "United States": "USA", "United Arab Emirates": "UAE"}
FAR_COUNTRIES = {"United States", "Canada", "Saudi Arabia", "Japan", "China", "Hong Kong", "South Korea",
                 "United Arab Emirates", "Singapore", "Australia", "Mexico", "Brazil"}  # drawn on their own map panels, listed after Europe


def load_map():
    try:
        with open(os.path.join(ROOT, "assets", "europe_map.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


_PHOTOS = None
_PICKED = None


def picked_photo(slug, ride):
    """(True, photo or None) when ride_photos.json decides this ride's photo, (False, None) when it has no say."""
    global _PICKED
    if _PICKED is None:
        _PICKED = {}
        try:
            with open(os.path.join(ROOT, "ride_photos.json"), encoding="utf-8") as f:
                picks = json.load(f)
            with open(os.path.join(OUT, "photos", "picked.json"), encoding="utf-8") as f:
                files = json.load(f)
        except (OSError, ValueError):
            picks = files = {}
        for s, rides in picks.items():
            if s.startswith("_"):  # "_rejected": files turned down
                continue
            for name, e in rides.items():
                if e is None:
                    _PICKED[(s, norm(name))] = None
                elif e.get("ok") and (files.get(s) or {}).get(e["img"]):
                    _PICKED[(s, norm(name))] = files[s][e["img"]]
    k = (slug, norm(ride))
    return k in _PICKED, _PICKED.get(k)


def ride_photo(slug, ride, lands=(), others=()):
    """A freely licensed photo for this ride (docs/photos, from photos.py), matched by name, or None.
    A hand-picked photo (ride_photos.json) comes first.
    An exact name match always wins. Otherwise the photo's name must appear as whole words in the
    ride's name (or the other way round); the longest such name wins. A loose match is refused when the
    name is one of the park's lands/areas (a photo of the area, not the ride), or when it also fits another
    of the park's rides (e.g. "Nemesis" in both Nemesis Reborn and Nemesis Sub-Terra)."""
    global _PHOTOS
    decided, ph = picked_photo(slug, ride)
    if decided:
        return ph
    if _PHOTOS is None:
        try:
            with open(os.path.join(OUT, "photos", "photos.json"), encoding="utf-8") as f:
                _PHOTOS = json.load(f).get("parks", {})
        except (OSError, ValueError):
            _PHOTOS = {}
    n = norm(ride)
    if len(n) < 3:
        return None
    words = lambda x: " " + " ".join(re.findall(r"[a-z0-9]+", (x or "").lower().replace("’", "'").replace("'", ""))) + " "
    w = words(ride)
    land_n = {norm(l) for l in lands if l}
    other_w = [words(o) for o in others if o and norm(o) != n]
    best, best_len = None, 0
    for ph in (_PHOTOS.get(slug) or {}).get("rides", []):
        for name in ph.get("names", []):
            m = norm(name)
            if not m:
                continue
            if m == n:
                return ph
            if len(m) < 6 or len(n) < 6 or m in land_n:
                continue
            mw = words(name)
            if not (mw in w or w in mw):
                continue
            if mw in w and any(mw in o for o in other_w):
                continue
            if len(m) > best_len:
                best, best_len = ph, len(m)
    return best


_ROWS_CACHE = {}


def frozen_feed(slug, day, now):
    """True when the last 2 hours of readings for this park are all identical (same rides, states and waits)."""
    snaps = {}
    for d in ((date.fromisoformat(day) - timedelta(days=1)).isoformat(), day):  # the last 2 hours can start before midnight
        if d not in _ROWS_CACHE:
            by = defaultdict(lambda: defaultdict(list))
            for r in db.queue_rows(d):
                by[r["park"]][r["ts_utc"]].append((r["ride"], r["is_open"], r["wait_minutes"]))
            _ROWS_CACHE[d] = by
        snaps.update(_ROWS_CACHE[d].get(slug) or {})
    recent = [t for t in snaps if (now - datetime.fromisoformat(t)).total_seconds() <= 2 * 3600]
    if len(recent) < 7:
        return False
    return len({tuple(sorted(snaps[t])) for t in recent}) == 1


def today_kind_avgs(m):
    """Today's average queue for thrill and for family rides: each ride's average posted wait so far today,
    averaged over the rides of that kind that have run today (transport, play areas and the like left out)."""
    info = {r["ride"]: r for r in m.get("now", [])}
    out = {}
    for k in ("thrill", "family"):
        vals = [r["avg"] for r in m.get("rides", []) if r.get("open_min", 0) > 0
                and (info.get(r["ride"]) or {}).get("kind", "family") == k and not (info.get(r["ride"]) or {}).get("nopick")
                and r["ride"] in info]
        out[k] = round(statistics.mean(vals)) if vals else None
    return out


def map_panel(lat, lon):
    """Which panel of the map a place is drawn on."""
    if lat < 10 and (lon < -30 or lon >= 95):
        return "South America" if lon < -30 else "Australia" if lat < -10 else "Southeast Asia"
    if lat < 24 and lon < -85:
        return "Mexico"
    return "USA" if lon < -30 else "East Asia" if lon >= 95 else "Middle East" if lon >= 34 and lat < 34 else "Europe"


def project(mp, lat, lon):
    """Same Lambert azimuthal equal-area projections used to draw assets/europe_map.json (one per panel)."""
    import math
    pr = next((p for p in mp.get("panels", []) if p["name"] == map_panel(lat, lon)), None) or mp["proj"]
    l0, p0 = math.radians(pr["lon0"]), math.radians(pr["lat0"])
    l, p = math.radians(lon), math.radians(lat)
    k = math.sqrt(2 / (1 + math.sin(p0) * math.sin(p) + math.cos(p0) * math.cos(p) * math.cos(l - l0)))
    x = k * math.cos(p) * math.sin(l - l0)
    y = k * (math.cos(p0) * math.sin(p) - math.sin(p0) * math.cos(p) * math.cos(l - l0))
    return round(pr.get("ox", 0) + pr["cx"] + pr["scale"] * x, 1), round(pr.get("oy", 0) + pr["cy"] - pr["scale"] * y, 1)


def path_bbox(d):
    import re
    nums = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", d)]
    xs, ys = nums[0::2], nums[1::2]
    return [min(xs), min(ys), max(xs), max(ys)]


DASH_CSS = """
body.dash{min-height:100vh}
.topbar{position:relative;overflow:hidden;color:#fff;background:linear-gradient(120deg,#0b1f3a 0%,#123a6b 45%,#0f6e8c 78%,#0e9aa7 100%)}
.topbar .wrap{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap;padding-top:calc(12px + env(safe-area-inset-top,0px));padding-bottom:12px;max-width:1600px}
.topbar h1{margin:0;font-size:22px;font-weight:800;letter-spacing:-.01em;display:flex;align-items:center;gap:10px}
.topbar h1 small{font-size:12px;font-weight:600;letter-spacing:.08em;text-transform:uppercase;background:rgba(255,255,255,.18);padding:3px 9px;border-radius:999px}
.topbar .pills{margin:0}
.topbar h1{flex-wrap:wrap;row-gap:8px}
.badgerow{display:inline-flex;align-items:center;gap:8px;flex-wrap:wrap}
.brand{display:inline-flex;align-items:center;gap:11px;white-space:nowrap}
.brand img{width:44px;height:44px;border-radius:11px;box-shadow:0 4px 14px rgba(0,0,0,.35),0 0 0 1px rgba(255,255,255,.18)}
.bname{font-size:26px;font-weight:800;letter-spacing:-.02em;line-height:1}.bname b{color:#5eead4;font-weight:800}
.navb{display:inline-flex;align-items:center;gap:6px}.navsel{position:relative;cursor:pointer}
.navsel select{position:absolute;inset:0;width:100%;height:100%;opacity:0;cursor:pointer;font-size:16px}
@media (max-width:700px){.topbar .navrow{display:grid;grid-auto-flow:column;grid-auto-columns:1fr;gap:8px;width:100%}
  .topbar .navrow>*{margin:0;min-width:0}
  .navb{flex-direction:column;justify-content:center;gap:3px;padding:8px 4px;border-radius:14px;text-align:center}
  .navb .ni{font-size:22px;line-height:1}.navb .nl{font-size:11.5px;font-weight:700;line-height:1.15;white-space:normal}.navb .nlsm{font-size:9.5px;letter-spacing:-.02em}
  .topbar .navrow .homechip{flex-direction:column;justify-content:center;gap:3px;padding:8px 4px;border-radius:14px;text-align:center;white-space:normal;overflow:hidden}
  .topbar .navrow .homechip .ni{font-size:22px;line-height:1}.topbar .navrow .homechip .nl{font-size:11.5px;line-height:1.15;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}.topbar .navrow .homechip .hx{display:none}}
@media (max-width:700px){.topbar h1{flex-direction:column;align-items:flex-start}.bname{font-size:25px}.brand img{width:40px;height:40px}}
.topbar select{font:inherit;font-size:14px;font-weight:600;color:#fff;background:rgba(255,255,255,.16);border:1px solid rgba(255,255,255,.28);border-radius:999px;padding:6px 12px}
.topbar select option{color:#0f1e33}
.dash main.wrap{margin-top:0;max-width:1600px;padding-top:14px}
.kpis{display:grid;grid-template-columns:repeat(8,minmax(0,1fr));gap:12px;position:relative;z-index:30}
.kpi:hover,.kpi:focus-within{z-index:31}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:10px 14px;box-shadow:var(--shadow);min-width:0;position:relative;cursor:default;transition:border-color .15s,transform .15s}
.kpi:hover,.kpi:focus-within{border-color:var(--accent);transform:translateY(-1px);outline:none}
.kpi .pop{display:none;position:absolute;top:calc(100% + 8px);left:0;width:min(400px,92vw);z-index:60;background:var(--card);border:1px solid var(--line);
  border-radius:16px;padding:14px 16px;box-shadow:0 18px 50px rgba(27,23,54,.25);max-height:min(62vh,520px);overflow:auto;cursor:auto}
.kpi:hover .pop,.kpi:focus-within .pop{display:block}
.kpi:hover::after{content:'';position:absolute;left:0;right:0;top:100%;height:12px} /* bridge the gap so the card stays open while the mouse moves onto it */
.kpi:nth-child(n+4) .pop{left:auto;right:0}
.pop h4{margin:0 0 8px;font-size:15px;font-weight:700}
.poplist{list-style:none;margin:0;padding:0}
.poplist li{display:flex;justify-content:space-between;align-items:center;gap:12px;padding:7px 0;border-bottom:1px dashed var(--line);font-size:14px}
.poplist li:last-child{border-bottom:0}
.poplist li>span:first-child{min-width:0;overflow-wrap:anywhere}.poplist li>.chip,.poplist li>span:last-child{flex:none;white-space:nowrap}
.poplist .pl{font-weight:600;line-height:1.25}.poplist .pr{flex:none}
.poplist .sub{font-size:12px}
.poplist li.fqh{justify-content:flex-end;padding:0 0 4px;font-size:11.5px;font-weight:700;color:var(--mute);text-transform:uppercase;letter-spacing:.05em}
.kpi .s .fqh{display:block;padding:5px 0 0;font-size:11px;font-weight:700;line-height:1.25;color:var(--mute)}.kpi .s .fqh+.kl{border-top:0;padding-top:2px}
.kpi .k{font-size:11.5px;color:var(--mute);font-weight:600;text-transform:uppercase;letter-spacing:.06em;line-height:1.3}
.kpi .v{font-size:20px;font-weight:800;line-height:1.15;margin-top:3px;overflow-wrap:anywhere}
.kpi .s .estl{display:inline-block;font-size:9.5px;font-weight:800;text-transform:uppercase;letter-spacing:.09em;color:#0f766e;background:rgba(20,184,166,.13);border-radius:999px;padding:2px 8px;margin:5px 0 0}.kpi .s .estl.lv2{color:#1166b3;background:rgba(17,102,179,.11)}.kpi .s .klbox{display:block;width:100%;box-sizing:border-box;background:var(--soft);border:1px solid var(--line);border-radius:10px;padding:2px 8px;margin-top:6px}.kpi .s .kl{display:flex;justify-content:space-between;align-items:center;gap:5px;padding:5px 0;border-top:1px solid var(--line)}.kpi .s .kl:first-child{border-top:0}.kpi .s .kn{display:flex;align-items:center;gap:4px;font-size:11.5px;font-weight:600;color:var(--mute);white-space:nowrap;min-width:0;overflow:hidden}.kpi .s .kn .kt{overflow:hidden}.kpi .s .kn i{flex:none}.kpi .s .kn i{font-style:normal;font-size:13px;width:16px;text-align:center}.kpi .s .kl b{color:var(--ink);font-size:12.5px;font-weight:700;text-align:right;flex:none;white-space:nowrap}.kpi .s .kl b.kw{flex:1 1 auto;white-space:normal;min-width:0;overflow-wrap:break-word;line-height:1.25}@media(min-width:1000px){.kpi .s .kn .kt{display:none}.kpi .s .klbox{padding:2px 8px}}.kpi .s .ko{display:flex;justify-content:space-between;align-items:center;gap:8px;padding:3px 0;border-top:1px dashed var(--line)}.kpi .s .ko:first-child{border-top:0;margin-top:2px}.kpi .s .ko>span:first-child{font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.05em}.kpi .s .ko b{color:var(--ink);white-space:nowrap}.kpi .s .knx1{color:var(--ink);text-overflow:ellipsis}.kpi .s .knx{min-width:0;font-size:12px;font-weight:600;color:var(--ink);line-height:1.25;overflow-wrap:normal;word-break:normal;hyphens:auto}.kpi .s .estl+.klbox{margin-top:5px}.kpi .s .kmore{display:block;white-space:nowrap;margin-top:7px;font-size:12.5px}
.kpi .s{font-size:12.5px;color:var(--mute);line-height:1.35;margin-top:2px}
.panes{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(0,1fr);gap:14px;margin-top:14px}
.pane{background:var(--card);border:1px solid var(--line);border-radius:18px;box-shadow:var(--shadow);display:flex;flex-direction:column;min-height:0;overflow:hidden}
.pane-head{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:12px 16px;border-bottom:1px solid var(--line)}
.pane-head h2{margin:0;font-size:17px;font-weight:700}
.chips{display:flex;gap:6px;flex-wrap:wrap}
.cbar{display:flex;align-items:center;gap:10px;margin:0 0 12px;min-width:0}.cbar-l{flex:none;font-size:12px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:var(--mute)}
.cbar .chips.onerow{flex:1}
.chips.onerow{min-width:0;max-width:100%;flex-wrap:nowrap;overflow-x:auto;gap:4px;scrollbar-width:none}.chips.onerow::-webkit-scrollbar{display:none}
.chips.onerow .chipbtn{padding:4px 9px;font-size:12.5px;white-space:nowrap;flex:0 0 auto}
.chipbtn{font:inherit;font-size:13px;font-weight:600;padding:5px 11px;border-radius:999px;border:1px solid var(--line);background:var(--soft);color:var(--ink);cursor:pointer}
.chipbtn:hover{border-color:var(--accent)}
.chipbtn.on{background:var(--accent);border-color:var(--accent);color:#fff}
.mapbox{position:relative;flex:1;min-height:0;-webkit-user-select:none;user-select:none;-webkit-touch-callout:none;-webkit-tap-highlight-color:transparent;overscroll-behavior:contain}
.mapbox *{-webkit-user-select:none;user-select:none;-webkit-touch-callout:none}
.mapbox svg{width:100%;height:100%;display:block;touch-action:none;cursor:grab}.mapbox svg.drag{cursor:grabbing}
.pframe{fill:none;stroke:var(--line);stroke-width:3;stroke-dasharray:10 8}.pname{fill:var(--mute);paint-order:stroke;stroke:var(--card);stroke-width:6px;font-size:30px;font-weight:700;letter-spacing:.06em;text-transform:uppercase}
.mapctl{position:absolute;right:10px;top:10px;display:flex;flex-direction:column;gap:6px;z-index:5}.mapctl button{width:34px;height:34px;border-radius:10px;border:1px solid var(--line);background:var(--card);color:var(--ink);font:inherit;font-size:18px;font-weight:700;cursor:pointer;box-shadow:0 2px 8px rgba(0,0,0,.08)}
.mapbox .land{fill:var(--gland);stroke:var(--sea2);stroke-width:.6;stroke-linejoin:round}.mapbox .grat{fill:none;stroke:var(--mute);stroke-opacity:.18;stroke-width:.6}.mapbox .rim{fill:none;stroke:var(--line);stroke-width:1.5;pointer-events:none}.mapbox .sea{filter:drop-shadow(0 6px 18px rgba(40,20,120,.18))}
.mapbox .has{fill:color-mix(in srgb,var(--accent) 28%,var(--soft));cursor:pointer;transition:fill .15s}
.mapbox .has:hover{fill:color-mix(in srgb,var(--accent) 45%,var(--soft))}
.mapbox .has.sel{fill:color-mix(in srgb,var(--accent) 60%,var(--soft))}
.mapbox .dot{stroke:#fff;stroke-width:2;cursor:pointer;transition:r .15s}
.mapbox .dot:hover{stroke-width:3}
.mapbox .dot.hl{stroke:var(--ink);stroke-width:3;filter:drop-shadow(0 0 6px rgba(0,0,0,.35))}
.mapbox .ring{fill:none;stroke:var(--accent);stroke-width:3;pointer-events:none;opacity:0}
.mapbox .ring.on{opacity:1;animation:ring 1.2s ease-out infinite}
@keyframes ring{0%{stroke-opacity:.9;stroke-width:4}100%{stroke-opacity:0;stroke-width:1}}
.prow.hl{background:var(--soft);box-shadow:inset 4px 0 0 var(--accent)}
.mapbox .lbl{font-size:11px;font-weight:700;fill:var(--ink);paint-order:stroke;stroke:var(--card);stroke-width:3px;pointer-events:none}
.maptip{position:absolute;z-index:40;width:290px;box-sizing:border-box;overflow:hidden;background:var(--card);border:1px solid var(--line);border-radius:14px;
  box-shadow:0 18px 50px rgba(27,23,54,.25);padding:12px 14px;display:none;cursor:pointer}
.maptip:hover{border-color:var(--accent)}
.maptip.on{display:block}
.maptip h4{margin:0;font-size:15px;font-weight:700;line-height:1.2}
.maptip .poplist li{padding:5px 0;font-size:13.5px}
.maphint{position:absolute;left:12px;bottom:10px;font-size:12px;color:var(--mute);background:var(--card);padding:4px 9px;border-radius:8px;border:1px solid var(--line)}
.tabs{display:flex;gap:4px;background:var(--soft);padding:3px;border-radius:10px;border:1px solid var(--line)}
.tabs button{font:inherit;font-size:13px;font-weight:600;border:0;background:none;color:var(--mute);padding:5px 10px;border-radius:8px;cursor:pointer}
.tabs button.on{background:var(--card);color:var(--ink);box-shadow:var(--shadow)}
.list{flex:1;overflow-y:auto;min-height:0}
.prow{display:grid;grid-template-columns:minmax(0,1fr) 92px minmax(64px,auto);align-items:center;gap:12px;padding:10px 16px;border-bottom:1px solid var(--line);color:inherit}
.prow:hover{background:var(--soft);text-decoration:none}
.prow .pn{font-weight:700;font-size:15px;line-height:1.2;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.prow .pm{font-size:12.5px;color:var(--mute);display:flex;flex-wrap:wrap;gap:2px 12px;margin-top:2px}.prow .pm span{white-space:nowrap}
.prow>.best{grid-column:1/-1;margin-top:-4px}.prow>.prate{grid-column:1/-1;margin-top:-4px;display:flex;align-items:center;gap:6px}.prate .rec-h{display:inline;margin:0;font-size:10.5px;font-weight:700;text-transform:uppercase;letter-spacing:.06em;color:var(--mute)}.prate .repm{margin:0}.prate .sub{font-size:12px}.pv-2{display:flex;gap:14px;justify-content:flex-end}.pv-1{text-align:right}.prow .pv .pv-1 small.pv-k{margin:0 0 3px}.prow .pv small.pv-t{margin:0 0 6px;font-size:9.5px}.prow .pv small.pv-s{display:flex;justify-content:flex-end;gap:8px;margin-top:4px;font-size:12px;font-weight:700;color:var(--ink);white-space:nowrap}.best .rec{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.prow>.best .rec{display:flex;align-items:baseline;gap:0;white-space:normal;overflow:visible;margin:2px 0}.prow>.best .rec strong{flex:1;min-width:0}.prow>.best .rec-w,.prow>.best .rec-i{flex:none}.rec-a{margin-left:10px;font-size:12px;font-weight:600;color:var(--mute);white-space:nowrap}.rec-hk{text-transform:none;letter-spacing:0;font-weight:500}.best .rec-w{display:inline-block;min-width:54px;font-weight:700;font-size:12.5px;color:var(--mute)}
.prow .pv{text-align:right;font-weight:800;font-size:22px;line-height:1}
.prow .pv small{display:block;font-size:11px;font-weight:600;color:var(--mute);margin-top:2px}
.prow .pv small.pv-k{margin:0 0 3px;white-space:nowrap;font-size:10.5px;text-transform:uppercase;letter-spacing:.03em}
.prow.off .pn{color:var(--mute)}
.prow svg{width:92px;height:30px;display:block}
.homelink{color:inherit;text-decoration:none}.homelink:hover{text-decoration:none;opacity:.9}
@media(max-width:640px){.prow{grid-template-columns:minmax(0,1fr) minmax(56px,auto);padding:10px 12px}.prow svg{display:none}
  .prow .pn{white-space:normal}.kpi .v{white-space:normal;font-size:18px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
  .kpi .v:has(.allv){display:block;overflow:visible} /* a whole sentence is never cut short (Daz, 24 Dec) */
  .kpi .s{white-space:normal}}
.sortbar{display:flex;gap:8px;align-items:center;padding:8px 16px;border-bottom:1px solid var(--line);font-size:13px;color:var(--mute);flex-wrap:wrap}
.sortbtns{display:flex;gap:6px;flex-wrap:nowrap;min-width:0}.sortbtns .chipbtn{white-space:nowrap}
@media (max-width:700px){.sortlbl{display:none}.sortbtns{width:100%}.sortbtns .chipbtn{flex:1 1 0;min-width:0;padding:6px 4px;font-size:12.5px;text-align:center}}
.hist td,.hist th{padding:6px 8px}
.best{font-size:12.5px;margin-top:3px;color:var(--ink);line-height:1.35}
.best .rec-h{display:block;font-size:10.5px;font-weight:700;text-transform:uppercase;letter-spacing:.06em;color:var(--mute);margin-bottom:1px}.best .rec{display:block}.best .rec-i{display:inline-block;width:20px}
.maptip .best{white-space:normal;margin:2px 0 4px;padding:6px 8px;border-radius:8px;background:var(--soft)}
.dash footer{margin-top:14px;padding:10px 0 16px;font-size:12px}
@media(min-width:1000px){
  body.dash{height:100vh;display:flex;flex-direction:column;overflow:hidden}
  .dash main.wrap{flex:1;min-height:0;display:flex;flex-direction:column;width:100%}
  .panes{flex:1;min-height:0}
  .dash footer{margin-top:8px;padding:6px 0 8px;border-top:0}
  .dash footer p,.dash .srcs,.dash .srcs li{display:inline;margin:0 8px 0 0}
}
@media(max-width:999px){.kpis{grid-template-columns:repeat(2,minmax(0,1fr))}.panes{grid-template-columns:1fr}.mapbox{height:420px;flex:none}.list{max-height:none}}
"""

DASH_JS = """
const MAPC=getComputedStyle(document.documentElement);const cv=n=>MAPC.getPropertyValue(n).trim();
let country='All', sortBy='near', here=null, tab='parks';
const svg=document.getElementById('map');
/* The globe: d3-geo draws the countries in an orthographic projection. One finger (or the mouse) spins it,
   pinch, the wheel and +/− zoom, and the map owns every touch on it so iOS never scrolls or selects mid-drag. */
const NS='http://www.w3.org/2000/svg',PCS=new Set(PARKS.map(p=>p.country));
const proj=d3.geoOrthographic().clipAngle(90).precision(.6),gpath=d3.geoPath(proj),GRAT=d3.geoGraticule10();
const sea=svg.querySelector('.sea'),rim=svg.querySelector('.rim'),gratEl=svg.querySelector('.grat'),landsEl=document.getElementById('lands');
const FEATS=Object.entries(GLOBE).map(([n,c])=>{const el=document.createElementNS(NS,'path');el.setAttribute('class',PCS.has(n)?'land has':'land');
  if(PCS.has(n))el.dataset.c=n;const t=document.createElementNS(NS,'title');t.textContent=n;el.appendChild(t);landsEl.appendChild(el);
  const g={type:'MultiPolygon',coordinates:c};return {el,g,b:d3.geoBounds(g)};});
const DOTS=[...svg.querySelectorAll('.dot')];
let GW=600,GH=420,GR=200,rot=[40,-40],zoom=1,raf=0;
function gsize(){const r=svg.getBoundingClientRect();GW=r.width||600;GH=r.height||420;svg.setAttribute('viewBox',`0 0 ${GW} ${GH}`);GR=Math.min(GW,GH)/2*.92;}
function draw(){raf=0;const R=GR*zoom;proj.translate([GW/2,GH/2]).scale(R).rotate(rot);
  [sea,rim].forEach(c=>{c.setAttribute('cx',GW/2);c.setAttribute('cy',GH/2);c.setAttribute('r',R);});
  gratEl.setAttribute('d',gpath(GRAT)||'');
  const ctr=[-rot[0],-rot[1]],reach=Math.min(Math.PI/2,Math.asin(Math.min(1,Math.hypot(GW,GH)/2/R))+.2);
  FEATS.forEach(f=>{const b=f.b,lon=(b[0][0]+b[1][0])/2,lat=(b[0][1]+b[1][1])/2,half=Math.max(Math.abs(b[1][0]-b[0][0]),Math.abs(b[1][1]-b[0][1]))*Math.PI/360;
    const far=b[1][0]>=b[0][0]&&d3.geoDistance([lon,lat],ctr)-half>reach;f.el.setAttribute('d',far?'':(gpath(f.g)||''));});
  DOTS.forEach(d=>{const ll=[+d.dataset.lon,+d.dataset.lat],vis=d3.geoDistance(ll,ctr)<Math.PI/2-.02;d.style.display=vis?'':'none';
    if(vis){const q=proj(ll);d.setAttribute('cx',q[0].toFixed(1));d.setAttribute('cy',q[1].toFixed(1));}});
  const hl=svg.querySelector('.dot.hl'),ring=document.getElementById('ring');
  if(hl&&ring){ring.setAttribute('cx',hl.getAttribute('cx'));ring.setAttribute('cy',hl.getAttribute('cy'));ring.style.display=hl.style.display;}}
function redraw(){if(!raf)raf=requestAnimationFrame(draw);}
const ZMAX=60;
function zoomBy(k){zoom=Math.min(ZMAX,Math.max(.9,zoom/k));redraw();}
let anim=0;
function setView(v){if(!v)return;gsize();
  const want=[-v.lon,-v.lat],z=v.span>=150?1:Math.min(ZMAX,Math.max(1,1/Math.sin(Math.min(Math.PI/2,v.span*Math.PI/360))*.92));
  const r0=rot.slice(),z0=zoom,dl=((want[0]-r0[0]+540)%360)-180,t0=performance.now(),T=650;cancelAnimationFrame(anim);
  const step=t=>{const u=Math.min(1,(t-t0)/T),e=u<.5?2*u*u:1-Math.pow(-2*u+2,2)/2;
    rot=[r0[0]+dl*e,r0[1]+(want[1]-r0[1])*e];zoom=Math.exp(Math.log(z0)+(Math.log(z)-Math.log(z0))*e);draw();if(u<1)anim=requestAnimationFrame(step);};
  anim=requestAnimationFrame(step);}
let mapDragged=false;
(function(){const pts=new Map();let start=null;
  svg.addEventListener('pointerdown',e=>{cancelAnimationFrame(anim);pts.set(e.pointerId,{x:e.clientX,y:e.clientY});mapDragged=false;
    start={r:rot.slice(),x:e.clientX,y:e.clientY,d:null};
    if(pts.size===2){const [a,b]=[...pts.values()];start.d=Math.hypot(a.x-b.x,a.y-b.y);}});
  svg.addEventListener('pointermove',e=>{if(!pts.has(e.pointerId)||!start)return;pts.set(e.pointerId,{x:e.clientX,y:e.clientY});
    if(pts.size===2&&start.d){const [a,b]=[...pts.values()];const d=Math.hypot(a.x-b.x,a.y-b.y);if(d>0){zoomBy(start.d/d);start.d=d;}mapDragged=true;return;}
    const dx=e.clientX-start.x,dy=e.clientY-start.y;if(!mapDragged&&Math.hypot(dx,dy)<6)return;
    mapDragged=true;svg.classList.add('drag');if(svg.hasPointerCapture&&!svg.hasPointerCapture(e.pointerId))try{svg.setPointerCapture(e.pointerId);}catch(_){}
    const k=180/Math.PI/(GR*zoom);rot=[start.r[0]+dx*k,Math.max(-80,Math.min(80,start.r[1]-dy*k))];redraw();});
  const end=e=>{pts.delete(e.pointerId);svg.classList.remove('drag');
    if(pts.size===1){const p=[...pts.values()][0];start={r:rot.slice(),x:p.x,y:p.y,d:null};}else if(!pts.size)start=null;};
  const box=svg.closest('.mapbox')||svg;['selectstart','contextmenu','dragstart'].forEach(ev=>box.addEventListener(ev,e=>e.preventDefault()));
  svg.addEventListener('touchstart',e=>{const sel=window.getSelection&&window.getSelection();if(sel&&sel.rangeCount)sel.removeAllRanges();},{passive:true});
  svg.addEventListener('touchmove',e=>{e.preventDefault();},{passive:false});
  svg.addEventListener('pointerup',end);svg.addEventListener('pointercancel',end);
  svg.addEventListener('click',e=>{if(mapDragged){e.stopPropagation();e.preventDefault();mapDragged=false;}},true);
  svg.addEventListener('wheel',e=>{e.preventDefault();cancelAnimationFrame(anim);zoomBy(e.deltaY>0?1.15:1/1.15);},{passive:false});
  document.querySelectorAll('.mapctl button').forEach(b=>b.addEventListener('click',e=>{e.stopPropagation();cancelAnimationFrame(anim);
    if(b.dataset.z==='all')pick('All');else zoomBy(b.dataset.z==='in'?1/1.5:1.5);}));
  addEventListener('resize',()=>{gsize();redraw();});
})();
gsize();draw();
function spark(v,col){if(!v||v.length<2)return '<svg></svg>';const mx=Math.max(...v,1);
  const pts=v.map((y,i)=>`${(i/(v.length-1)*90+1).toFixed(1)},${(28-y/mx*26).toFixed(1)}`).join(' ');
  return `<svg viewBox="0 0 92 30"><polyline points="${pts}" fill="none" stroke="${col}" stroke-width="2" stroke-linejoin="round"/></svg>`;}
function dist(a,b,c,d){const R=6371,r=x=>x*Math.PI/180,dl=r(c-a),dn=r(d-b);
  const h=Math.sin(dl/2)**2+Math.cos(r(a))*Math.cos(r(c))*Math.sin(dn/2)**2;return 2*R*Math.asin(Math.sqrt(h));}
const later=p=>!p.open&&p.oh&&Date.now()<p.oh[0]; /* due to open later today (Daz, 25 Dec: Efteling said "Park closed" just before opening) */
const waiting=p=>!p.open&&p.oh&&Date.now()>=p.oh[0]&&Date.now()<p.oh[1]; /* open, first queue report still to come */
function visible(){return PARKS.filter(p=>country==='All'||p.country===country);}
function renderList(){
  let ps=visible().slice();
  if(here) ps.forEach(p=>{p.km=dist(here[0],here[1],p.lat,p.lon);p.drive=DRIVE[p.slug];});
  const near=(p)=>p.drive?p.drive.s:p.km*60;   // drive time when known, else straight-line distance
  ps.sort((a,b)=>(b.open-a.open)||(waiting(b)-waiting(a))||(sortBy==='az'?a.label.localeCompare(b.label):sortBy==='near'&&here?near(a)-near(b):sortBy==='quiet'?((a.now??999)-(b.now??999))||a.label.localeCompare(b.label):sortBy==='rep'?((b.rep??0)-(a.rep??0))||a.label.localeCompare(b.label):
    ((b.now??-1)-(a.now??-1))||a.label.localeCompare(b.label)));  /* closed parks always last */
  document.getElementById('plist').innerHTML=(sortBy==='rep'?`<p class="sub" style="margin:8px 16px;font-size:12.5px">⭐ ${REPLINE}</p>`:'')+ps.map(p=>{
    const col=cv('--'+(p.open?p.lv:'none'));
    /* one short line of facts, each kept whole: where, how far, today's hours (or when it next opens) */
    const bits=[`<span>${p.country==='United Kingdom'?'UK':p.country==='United States'?'USA':p.country}</span>`];
    if(here)bits.push(`<span>🚗 ${p.drive?fmtDrive(p.drive.s):Math.round(p.km*0.621371)+' mi'}</span>`);
    if(p.tz)bits.push(`<span title="Local time at the attraction">🕘 <b data-tz="${p.tz}">${tzNow(p.tz)}</b> local</span>`);
    if((p.open||waiting(p))&&p.hrs)bits.push(`<span title="Today's opening hours">📅 ${p.hrs}</span>`);
    else if(!p.open)bits.push(`<span>${p.nxt?'📅 Opens '+p.nxt:p.day?'Last open '+p.when:'No data yet'}</span>`);
    const meta=bits.join('');
    const LVQ=w=>w<15?'quiet':w<25?'moderate':w<40?'busy':'vbusy';
    const kv=(k,ic)=>{const a=(p.ka||{})[k]!==undefined?p.ka[k]:kindAvg(p,k);return `<div class="pv-1" title="Average ${k} ride queue so far today"><small class="pv-k">${ic} ${k==='thrill'?'Thrill':'Family'}</small>`+
      (a==null?'<span class="pv-n sub">–</span>':`<span class="pv-n tx-${LVQ(a)}">${a}</span><small>mins</small>`)+'</div>';};
    const val=p.open?`<small class="pv-k pv-t">Average queues today</small><div class="pv-2">${kv('thrill','⚡')}${kv('family','👨‍👩‍👧')}</div>`:waiting(p)?'<span class="badge lv-quiet" style="font-size:11px">Open now</span><small class="sub" style="display:block;margin-top:4px;font-size:12px">No data yet</small>':(p.nolive?`<span class="badge lv-none" style="font-size:11px" title="Advertised open now, but the live feeds show no rides running today">No live data</span>`:`<span class="badge lv-none" style="font-size:11px">${later(p)?'Not yet open today':'Park closed'}</span>`);
    return `<a class="prow${p.open?'':' off'}" data-slug="${p.slug}" href="parks/${p.slug}.html"${p.open?` title="Today so far: average ${Math.round(p.avg)} min, peak ${Math.round(p.peak)} min"`:''}><div><div class="pn">${p.label}</div><div class="pm">${meta}</div></div>`+
      `${p.open?spark(p.spark,col):'<svg></svg>'}<div class="pv">${val}</div>${false&&p.rl?`<div class="prate"><span class="rec-h">Rating:</span> <span class="repm rep-${p.rl}" title="Rating ${p.rl}: ${REPLINE}">${p.rl}</span> <span class="sub">${{A:'excellent',B:'very good',C:'good',D:'fair',E:'average',F:'below average',G:'low'}[p.rl]||''}</span></div>`:''}${p.open?bestBoth(p):''}</a>`;}).join('')||'<p class="sub" style="padding:16px">No visitor attractions tracked here yet.</p>';
  const days=HIST.days, ps2=visible().filter(p=>HIST.rows[p.slug]);
  document.getElementById('hlist').innerHTML=ps2.length?`<div class="tablewrap"><table class="hist"><thead><tr><th>Attraction</th>${days.map(d=>`<th class="n">${d.l}</th>`).join('')}</tr></thead><tbody>`+
    ps2.map(p=>`<tr><td><a href="parks/${p.slug}.html"><strong>${p.label}</strong></a></td>`+HIST.rows[p.slug].map((v,i)=>v==null?'<td class="n sub">–</td>':
      `<td class="n"><a href="days/${days[i].d}.html#${p.slug}"><span class="chip lv-${v[1]}">${Math.round(v[0])}</span></a></td>`).join('')+'</tr>').join('')+
    '</tbody></table></div>':'<p class="sub" style="padding:16px">No history for these parks yet.</p>';
}

function bestRide(rides,kind,slug){
  // rides: [name, wait, kind, typical]. Best = shortest wait, small bonus when below usual.
  const NOPICK=/(grotto|santa|meet |meet-|photo|character|playground|play area|soft play|sensory|shuttle|bus\b|monorail|station|walkthrough|walk-through|trail|hill train|railroad|railway|cable car|chairlift|chair lift|sky ?ride|gondola|tram\b|ferry|express station|ep-express|main street vehicles|omnibus)/i;
  let c=rides.filter(r=>(kind==='all'?r[2]!=='show':r[2]===kind)&&!r[4]&&!NOPICK.test(r[0])&&!(slug&&(Prof.has(slug,'ridden',r[0])||Prof.has(slug,'no',r[0]))));
  if(!c.length)return null;
  const pool=c.slice();  /* every open ride of this type: the shortest queue wins */
  const sc=r=>r[1]-0.3*Math.max(0,r[3]-r[1])-0.15*(r[5]||0)-(slug&&Prof.has(slug,'fav',r[0])?FAV_BONUS:0);  /* short queue, below usual, popular */pool.sort((a,b)=>sc(a)-sc(b)||a[1]-b[1]);
  return pool[0];
}
function bestHtml(p,kind){
  const b=bestRide(p.rides||[],kind,p.slug);if(!b)return '';
  const label={all:'Best ride now',thrill:'Best thrill ride now',family:'Best family ride now'}[kind];
  return `<div class="best">⭐ ${label}: <strong>${b[0]}</strong> · ${b[1]?b[1]+' min':'walk on'}${b[3]>b[1]+4?` <span class="sub">(usually ${Math.round(b[3])})</span>`:''}</div>`;
}
function tzNow(z){try{return new Date().toLocaleTimeString('en-GB',{timeZone:z,hour:'2-digit',minute:'2-digit'});}catch(e){return '';}}
function kindAvg(p,k){const w=(p.rides||[]).filter(r=>r[2]===k&&!r[4]).map(r=>r[1]);return w.length?Math.round(w.reduce((a,b)=>a+b,0)/w.length):null;}
function bestBoth(p){const one=(k,ic,lab)=>{const b=bestRide(p.rides||[],k,p.slug);
    if(!b)return `<span class="rec sub" title="${lab}"><span class="rec-i">${ic}</span>No ${k} rides open right now</span>`;
    return `<span class="rec" title="${lab}: ${b[0]}"><span class="rec-i">${ic}</span><span class="rec-w">${b[1]?b[1]+' min':'walk on'}</span><strong>${Prof.has(p.slug,'fav',b[0])?'★ ':''}${b[0]}</strong></span>`;};
  const h=one('thrill','⚡','Thrill ride')+one('family','👨‍👩‍👧','Family ride');
  return h?`<div class="best"><span class="rec-h">Recommended rides</span>${h}</div>`:'';}
let rideKind='all';
let DRIVE={};
function fmtDrive(sec){const m=Math.round(sec/60);return m<60?`${m} min`:`${Math.floor(m/60)} h ${String(m%60).padStart(2,'0')}`;}
function loadDrive(){
  // Drive times from your location to every park (OpenStreetMap routing, typical traffic). Location never leaves your browser
  // except as the start point of this one routing request.
  if(!here)return;
  try{const c=JSON.parse(localStorage.getItem('qt_drive')||'null');
    if(c&&Date.now()-c.t<1800000&&Math.abs(c.h[0]-here[0])<0.02&&Math.abs(c.h[1]-here[1])<0.02&&c.v===2){DRIVE=c.d;renderList();bestLocal();return;}}catch(e){}  /* refetch if an attraction was added since */
  const pts=[here].concat(PARKS.map(p=>[p.lat,p.lon]));
  const url='https://router.project-osrm.org/table/v1/driving/'+pts.map(q=>q[1].toFixed(5)+','+q[0].toFixed(5)).join(';')+'?sources=0&annotations=duration,distance';
  fetch(url).then(r=>r.json()).then(j=>{if(j.code!=='Ok')return;
    PARKS.forEach((p,i)=>{const s=j.durations[0][i+1],m=j.distances[0][i+1];if(s==null||m==null)return;
      /* the free router sometimes snaps an unreachable place (across the sea, another continent) to a nearby road: keep only routes at least as long as the straight line */
      const km=dist(here[0],here[1],p.lat,p.lon);if(m/1000>=km*0.95&&m/1000<=km*4+5&&s>=60)DRIVE[p.slug]={s,m};});
    try{localStorage.setItem('qt_drive',JSON.stringify({t:Date.now(),h:here,d:DRIVE,v:2}));}catch(e){}
    renderList();bestLocal();}).catch(()=>{});
}
/* Best attraction to visit, using your location (Daz, 21 Dec): how long you'd get in the park after driving there,
   and roughly how many rides that time buys at the forecast queue. Today's opening hours if there's still a
   worthwhile visit left (2+ hours in the park), otherwise tomorrow's (leaving in time for opening). */
function parkMin(tz){try{const t=new Date().toLocaleTimeString('en-GB',{timeZone:tz,hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).split(':');return +t[0]*60+ +t[1];}catch(e){return null;}}
function hm(m){m=((Math.round(m)%1440)+1440)%1440;return String(Math.floor(m/60)).padStart(2,'0')+':'+String(m%60).padStart(2,'0');}
function bestLocal(){
  if(!here||!Object.keys(DRIVE).length)return;
  const tile=[...document.querySelectorAll('#kpis .kpi')].find(k=>/^Best attraction/.test((k.querySelector('.k')||{}).textContent||''));if(!tile)return;
  const E=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
  const calc=(when)=>{const out=[];
    for(const [s,b] of Object.entries(BESTIN)){
      if(country!=='All'&&b.c!==country)continue;const x=b[when],dr=DRIVE[s];if(!x||!dr)continue;
      const dh=dr.s/3600;if(dh>5)continue;  /* more than 5 hours' drive each way isn't a day out */
      const mm=x.h.match(/(\\d\\d):(\\d\\d)\\D+(\\d\\d):(\\d\\d)/);if(!mm)continue;
      const o=+mm[1]*60+ +mm[2];let c=+mm[3]*60+ +mm[4];if(c<=o)c+=1440;
      let start=o;
      if(when==='t'){const n=parkMin(b.tz);if(n==null)continue;start=Math.max(o,n+dr.s/60);}
      const inH=(c-start)/60;if(inH<2)continue;
      const rides=inH*60/(Math.max(x.w,5)+5);  /* a queue plus ~5 min walking and riding each */
      /* driving that eats into the park's day beyond 1.5 h counts three times (Daz, 21 Dec: a nearby park should win unless
         a far one is clearly better, or it's early enough that you'd still arrive around opening time) */
      const lostH=(start-o)/60,de=dh+2*Math.max(0,Math.min(dh,lostH)-1.5);
      const v=rides/x.k*inH/(inH+2*de);  /* fewer rides, a weaker attraction or a long drive all count against it */
      out.push({s,b,x,dh,start,c,inH,rides,v});}
    return out.sort((a,b)=>b.v-a.v);};
  let when='t',L=calc('t');if(!L.length){when='m';L=calc('m');}
  if(!L.length)return;
  const day=when==='t'?'today':'tomorrow',top=L[0],dtxt=s=>fmtDrive(DRIVE[s].s);
  tile.querySelector('.k').textContent=`Best attraction to visit ${day}`;
  tile.querySelector('.v').innerHTML=`<a href="parks/${E(top.s)}.html" style="color:inherit">${E(top.b.l)}</a>`;
  const R=(ic,l,v,c,t)=>`<span class="kl" title="${t||l}"><span class="kn"><i>${ic}</i><span class="kt">${l}</span></span><b class="${c||''}">${v}</b></span>`;
  tile.querySelector('.s').innerHTML=`<span class="estl">Estimated</span><span class="klbox">`+
    '<span class="fqh">Forecasted average queues</span>'+R('⏳','',`${top.x.s} min`,`tx-${top.x.lv}`,'Expected average queue time')+
    R('🚗','Drive',dtxt(top.s),'','Drive from where you are')+
    R('🎢','Rides',`~${Math.round(top.rides)}`,'','Rides you could do in the time you have')+`</span>`+
    (top.b.u?`<a class="kmore" href="${E(top.b.u)}" target="_blank" rel="noopener" title="Official website">🎟️ Buy tickets →</a>`:'');
  const pop=tile.querySelector('.pop');
  if(pop)pop.innerHTML=`<h4>Best attractions to visit ${day}, from where you are</h4><ul class="poplist"><li class="fqh">Forecasted average queues</li>`+L.slice(0,10).map((r,i)=>
    `<li><div><div class="pl">${i+1}. <a href="parks/${E(r.s)}.html">${E(r.b.l)}</a></div><div class="sub">${dtxt(r.s)} drive · in the park ${hm(r.start)}–${hm(r.c)} (${r.inH.toFixed(1)} h) · about ${Math.round(r.rides)} rides</div></div>`+
    `<div class="pr"><span class="chip lv-${r.x.lv}" title="Expected average queue time">${r.x.s} min avg</span></div></li>`).join('')+'</ul>'+
    `<p class="sub" style="margin:10px 0 0"><b>How the order works:</b> from your location we take the drive time (OpenStreetMap, typical traffic), the time you'd have in the park before it closes, and roughly how many rides that buys at the expected average queue time. A long drive, a short visit or busy queues all count against an attraction, and a drive that eats more than 1½ hours into the park's day counts much more heavily (setting off early enough to arrive near opening time avoids that), along with how many rides are expected to run. More than 5 hours' drive, or under 2 hours in the park, isn't counted. <a href="forecast/index.html">All forecasts →</a></p>`;
}
/* 'Next to open' countdowns stay current between rebuilds */
function tickOpen(){const n=Date.now();document.querySelectorAll('[data-at]').forEach(b=>{const m=Math.round((+b.dataset.at-n)/60000);b.textContent=m<=0?'opening now':m>=60?`${Math.floor(m/60)} h ${String(m%60).padStart(2,'0')}`:`${m} min`;});}
tickOpen();setInterval(tickOpen,30000);addEventListener('pageshow',tickOpen);document.addEventListener('visibilitychange',()=>{if(!document.hidden)tickOpen();});
let ringAnim=null;
function highlight(slug){
  const dot=slug&&svg.querySelector(`.dot[data-slug="${slug}"]`);
  document.querySelectorAll('#map .dot.hl').forEach(d=>{d.classList.remove('hl');d.setAttribute('r',d.dataset.r||6);});
  document.querySelectorAll('.prow.hl').forEach(r=>r.classList.remove('hl'));
  const ring=document.getElementById('ring');
  if(!dot){ring.classList.remove('on');return;}
  dot.dataset.r=dot.getAttribute('r');dot.classList.add('hl');dot.setAttribute('r',+dot.dataset.r*1.9);
  ring.setAttribute('cx',dot.getAttribute('cx'));ring.setAttribute('cy',dot.getAttribute('cy'));
  ring.setAttribute('r',+dot.dataset.r*3.2);ring.classList.add('on');dot.parentNode.appendChild(ring);
  const row=document.querySelector(`.prow[data-slug="${slug}"]`);if(row)row.classList.add('hl');
}
document.getElementById('plist').addEventListener('mouseover',e=>{const r=e.target.closest('.prow');highlight(r&&r.dataset.slug);});
document.getElementById('plist').addEventListener('mouseleave',()=>highlight(null));
document.getElementById('plist').addEventListener('focusin',e=>{const r=e.target.closest('.prow');highlight(r&&r.dataset.slug);});
const tip=document.getElementById('maptip');
const TOUCH=matchMedia('(hover:none)').matches||matchMedia('(pointer:coarse)').matches;
function showTip(el){
  const p=PARKS.find(x=>x.slug===el.dataset.slug);if(!p)return;
  const lvl={quiet:'Quiet',moderate:'Moderate',busy:'Busy',vbusy:'Very busy',none:'No data'}[p.lv];
  const head=`<div style="display:flex;justify-content:space-between;gap:8px;align-items:start;margin-bottom:6px"><div><h4>${p.label}</h4>`+
    `<div class="sub">${p.country}${p.open?` · as of ${p.asof}`:''}</div></div>`+
    (p.open?`<span class="badge lv-${p.lv}" style="font-size:11px">${lvl}</span>`:waiting(p)?'<span class="badge lv-quiet" style="font-size:11px">Open now</span>':p.nolive?'<span class="badge lv-none" style="font-size:11px">No live data</span>':`<span class="badge lv-none" style="font-size:11px">${later(p)?'Not yet open today':'Park closed'}</span>`)+'</div>'+
    `<div style="margin:-2px 0 6px">${p.tz?`<div class="sub">🕘 Local time <b data-tz="${p.tz}">${tzNow(p.tz)}</b></div>`:''}`+
    `<div class="sub">📅 ${(p.open||waiting(p)?(p.hrs?`Open ${p.hrs}${p.open?'':' · no queue data yet'}`:'Hours not published'):p.nxt?`Opens ${p.nxt}`:p.hrs?`Today ${p.hrs}`:'No opening date announced').replace(/([0-9]{1,2}:[0-9]{2}(?:–[0-9]{1,2}:[0-9]{2})?)/g,'<b>$1</b>')}</div></div>`;
  let body;
  if(p.open){
    body=`<div class="sub" style="margin-bottom:4px">Average wait now <strong class="tx-${p.lv}">${Math.round(p.now)} min</strong>`+
      (p.down?` · <span class="tx-vbusy">${p.down} with temporary delay</span>`:'')+`</div><div style="font-weight:700;font-size:13px;margin-top:6px">Top 5 longest queues</div>`+
      (p.top.length?'<ul class="poplist">'+p.top.map((r,i)=>`<li><span>${i+1}. ${r[0]}</span><span class="chip lv-${r[2]||LVL(r[1])}">${r[1]} min</span></li>`).join('')+'</ul>':'<p class="sub">All rides are walk-on right now.</p>');
  }else body=`<p class="sub" style="margin:4px 0 0">${p.day?`Last open ${p.when}: average wait ${Math.round(p.avg)} min.`:'No queue times recorded yet.'}</p>`;
  if(p.open)body=bestBoth(p)+body;
  const dr0=DRIVE[p.slug],dr=dr0&&dr0.s>=60&&dr0.m>=500?dr0:null;  /* OSRM gives 0 when it can't route: show no time rather than "0 min" */
  body+=`<div class="sub" style="margin-top:8px">${dr?`🚗 About ${fmtDrive(dr.s)} drive (${Math.round(dr.m/1609)} mi) · `:''}`+
    `<a href="https://www.google.com/maps/dir/?api=1&destination=${p.lat},${p.lon}&travelmode=driving" target="_blank" rel="noopener" onclick="event.stopPropagation()">Live traffic directions →</a></div>`;
  tip.innerHTML=head+body+'<div class="sub" style="margin-top:6px;color:var(--accent);font-weight:600">'+(matchMedia('(hover:none)').matches||matchMedia('(pointer:coarse)').matches?'Tap here':'Click')+' to open the attraction dashboard →</div>';
  const box=svg.parentNode.getBoundingClientRect(), r=el.getBoundingClientRect();
  let x=r.left-box.left+r.width/2+2, y=r.top-box.top-20;
  tip.classList.add('on');
  if(x+tip.offsetWidth>box.width-8)x=r.left-box.left+r.width/2-tip.offsetWidth-2;
  y=Math.max(8,Math.min(y,box.height-tip.offsetHeight-8));
  tip.style.left=x+'px';tip.style.top=y+'px';
}
const LVL=w=>w<15?'quiet':w<25?'moderate':w<40?'busy':'vbusy';
let tipFor=null;
function hideTip(){if(tipFor){tipFor=null;tip.classList.remove('on');highlight(null);}}
const mapbox=svg.parentNode;
mapbox.addEventListener('mousemove',e=>{
  if(tip.contains(e.target))return;                 // keep the card while the mouse is on it
  const dot=e.target.closest&&e.target.closest('.dot');
  if(dot){if(tipFor!==dot){tipFor=dot;highlight(dot.dataset.slug);showTip(dot);}}
  else if(!TOUCH)hideTip();
});
let tipWasOn=false;document.addEventListener('touchstart',()=>{tipWasOn=tip.classList.contains('on');},{passive:true,capture:true});
tip.addEventListener('click',e=>{if(TOUCH&&!tipWasOn)return;  /* the tap that opened the card mustn't also follow it */
  if(e.target.closest('a'))return;if(tipFor)location.href='parks/'+tipFor.dataset.slug+'.html';});
let preTip=null;  /* the card that was already showing before this tap (taps also fire mousemove) */
mapbox.addEventListener('touchstart',e=>{const d=e.target.closest&&e.target.closest('.dot');preTip=d&&tipFor===d&&tip.classList.contains('on')?d:null;},{passive:true});
mapbox.addEventListener('click',e=>{const dot=e.target.closest&&e.target.closest('.dot');if(!dot)return;
  location.href='parks/'+dot.dataset.slug+'.html';});
mapbox.addEventListener('mouseleave',()=>{if(!TOUCH)hideTip();});
/* Fingers: a tap within ~30px of a dot opens the nearest one, so tiny dots needn't be hit exactly */
function nearDots(x,y){const out=[];document.querySelectorAll('#map .dot').forEach(d=>{const b=d.getBoundingClientRect();if(!b.width)return;
  const dist=Math.hypot(b.left+b.width/2-x,b.top+b.height/2-y)+(d.style.opacity==='0.25'?12:0)+(d.classList.contains('off')?6:0);if(dist<30)out.push([dist,d]);});
  return out.sort((a,b)=>a[0]-b[0]);}
mapbox.addEventListener('click',e=>{if(!TOUCH||mapDragged||tip.contains(e.target))return;
  const near=nearDots(e.clientX,e.clientY);if(!near.length)return;
  e.stopPropagation();e.preventDefault();const d=near[0][1];
  /* several dots under one finger on the Europe view: zoom into that country first so they spread out */
  if(country==='All'&&near.length>1&&near[1][0]<near[0][0]+10&&COUNTRYBOX[d.dataset.c]){pick(d.dataset.c);return;}
  location.href='parks/'+d.dataset.slug+'.html';},true);
function touchDots(){}  /* the globe draws dots in screen pixels, so they keep their size at any zoom */
svg.addEventListener('touchstart',e=>{if(!(e.target.closest&&e.target.closest('.dot')))hideTip();},{passive:true});
function renderMap(){
  document.querySelectorAll('#map .has').forEach(el=>el.classList.toggle('sel',el.dataset.c===country));
  document.querySelectorAll('.chipbtn[data-c]').forEach(el=>el.classList.toggle('on',el.dataset.c===country));
  document.querySelectorAll('#map .dot').forEach(el=>{el.style.opacity=(country==='All'||el.dataset.c===country)?1:.25;});
  setView(country==='All'?MAPVIEW:COUNTRYBOX[country]||MAPVIEW);
  const r=TOUCH?7:country==='All'?6:5; document.querySelectorAll('#map .dot').forEach(el=>el.setAttribute('r',el.classList.contains('off')?r-1.5:r));
  touchDots();
}
/* "Today in full", under the map too, and past days open on the country picked here (Daz, 22 Dec) */
function dayLinks(){const h='#'+encodeURIComponent(country);document.querySelectorAll('a[data-day]').forEach(a=>{a.href=a.dataset.day+h;});
  const t=document.getElementById('mapday');if(t)t.textContent=`📊 Today in full: ${{'All':'all countries','United Kingdom':'UK','United States':'USA'}[country]||country} →`;}
function pick(c,auto){country=c;dayLinks();if(!auto){try{localStorage.setItem('qt_country',c);}catch(e){}}renderMap();renderList();{const t=[...document.querySelectorAll('template.kpiset')].find(x=>x.dataset.c===c)||document.querySelector('template.kpiset[data-c="All"]');if(t)document.getElementById('kpis').innerHTML=t.innerHTML;bestLocal();}
  document.getElementById('listtitle').textContent=c==='All'?'Visitor Attractions':`Visitor Attractions in ${c}`;
  if(!auto)history.replaceState(null,'',c==='All'?location.pathname:'#'+encodeURIComponent(c));}
document.querySelectorAll('[data-c]').forEach(el=>{if(!el.classList.contains('dot'))el.addEventListener('click',()=>pick(country===el.dataset.c&&el.tagName!=='BUTTON'?'All':el.dataset.c));});
document.querySelectorAll('.tabs button').forEach(b=>b.addEventListener('click',()=>{tab=b.dataset.t;
  document.querySelectorAll('.tabs button').forEach(x=>x.classList.toggle('on',x===b));
  document.getElementById('plist').style.display=tab==='parks'?'':'none';document.getElementById('sortbar').style.display=tab==='parks'?'':'none';
  document.getElementById('hlist').style.display=tab==='hist'?'':'none';}));
document.querySelectorAll('#sortbar .chipbtn').forEach(b=>b.addEventListener('click',()=>{
  const msg=document.getElementById('locmsg');
  document.querySelectorAll('#sortbar .chipbtn').forEach(x=>x.classList.toggle('on',x===b));
  sortBy=b.dataset.s;
  if(sortBy==='near'&&!here){
    if(!navigator.geolocation){msg.textContent='Location not available in this browser.';return;}
    msg.textContent='Finding you…';
    QTGeo.get(p=>{here=p;msg.textContent='';renderList();loadDrive();},{ask:true},()=>{msg.textContent='Location was not shared.';});
  }
  renderList();}));
document.querySelectorAll('#kindbar .chipbtn').forEach(b=>{b.classList.toggle('on',b.dataset.k===rideKind);
  b.addEventListener('click',()=>{rideKind=b.dataset.k;try{localStorage.setItem('qt_kind',rideKind);}catch(e){}
    document.querySelectorAll('#kindbar .chipbtn').forEach(x=>x.classList.toggle('on',x===b));renderList();});});
document.getElementById('dayjump').addEventListener('change',e=>{if(e.target.value)location.href=e.target.value+'#'+encodeURIComponent(country);});
dayLinks();
const start=decodeURIComponent(location.hash.slice(1));
/* Which country the page opens on: a link to one (#France), else the visitor's last pick on this device,
   else their own country (from the shared location check, or failing that their time zone), else everywhere. */
let savedC=null;try{savedC=localStorage.getItem('qt_country');}catch(e){}
const hasParks=c=>c==='All'||PARKS.some(p=>p.country===c);
if(start&&hasParks(start))pick(start);else if(savedC&&hasParks(savedC))pick(savedC,true);else{renderMap();renderList();}
let mapTouched=false;['pointerdown','wheel'].forEach(ev=>svg.addEventListener(ev,()=>{mapTouched=true;},{passive:true}));
document.querySelectorAll('.mapctl button,.chipbtn[data-c]').forEach(b=>b.addEventListener('click',()=>{mapTouched=true;}));
const TZC={'Europe/London':'United Kingdom','Europe/Paris':'France','Europe/Berlin':'Germany','Europe/Madrid':'Spain','Europe/Rome':'Italy',
  'Europe/Amsterdam':'Netherlands','Europe/Brussels':'Belgium','Europe/Copenhagen':'Denmark','Europe/Stockholm':'Sweden','Europe/Oslo':'Norway',
  'Europe/Warsaw':'Poland','Europe/Vienna':'Austria','Europe/Zurich':'Switzerland','Europe/Lisbon':'Portugal','Europe/Dublin':'Ireland','Europe/Helsinki':'Finland','Asia/Riyadh':'Saudi Arabia','Asia/Tokyo':'Japan','Asia/Shanghai':'China','Asia/Hong_Kong':'Hong Kong','Asia/Seoul':'South Korea','Asia/Dubai':'United Arab Emirates','Asia/Singapore':'Singapore'};
function homeCountry(){
  if(here){let best=null;PARKS.forEach(p=>{if(p.lat==null)return;const d=dist(here[0],here[1],p.lat,p.lon);if(!best||d<best.d)best={c:p.country,d};});
    if(best&&best.d<600)return best.c;}
  let tz='';try{tz=Intl.DateTimeFormat().resolvedOptions().timeZone||'';}catch(e){}
  return TZC[tz]||(/^America[/](Toronto|Montreal|Vancouver|Edmonton|Winnipeg|Halifax|Regina|St_Johns)$/.test(tz)?'Canada':tz.startsWith('Australia/')?'Australia'
    :/^America[/](Mexico_City|Monterrey|Merida|Cancun|Chihuahua|Ciudad_Juarez|Hermosillo|Mazatlan|Tijuana|Matamoros|Ojinaga|Bahia_Banderas)$/.test(tz)?'Mexico'
    :/^America[/](Sao_Paulo|Bahia|Fortaleza|Recife|Manaus|Belem|Cuiaba|Campo_Grande|Porto_Velho|Maceio|Araguaina|Boa_Vista|Rio_Branco|Santarem|Noronha)$/.test(tz)?'Brazil':tz.startsWith('America/')?'United States':null);
}
/* No pick yet: open on the visitor's own country. If we track nothing there, just turn the map towards it. */
function homeView(){if(mapTouched||country!=='All'||(savedC&&hasParks(savedC))||(start&&hasParks(start)))return;const c=homeCountry();
  if(c&&c!=='All'&&hasParks(c)){pick(c,true);return;}
  if(c&&COUNTRYBOX[c]){setView(COUNTRYBOX[c]);touchDots();}}
homeView();
// First visit of a session while at (or right next to) an attraction: go straight to that attraction's page.
function autoJump(h){
  try{if(sessionStorage.getItem('qt_jumped')||location.hash)return;sessionStorage.setItem('qt_jumped','1');}catch(e){return;}
  let best=null;PARKS.forEach(p=>{if(p.lat==null)return;const d=dist(h[0],h[1],p.lat,p.lon);if(!best||d<best.d)best={p,d};});
  if(best&&best.d<2.5)location.href='parks/'+best.p.slug+'.html';
}
/* At an attraction (within 2 km) and no home set for today: make it the visitor's attraction for "Your day" */
function autoHome(p){if(!window.QTHome||QTHome.get()||!p)return;const r=x=>x*Math.PI/180;let best=null;
  for(const q of PARKS){if(q.lat==null)continue;const a=Math.sin(r(q.lat-p[0])/2)**2+Math.cos(r(p[0]))*Math.cos(r(q.lat))*Math.sin(r(q.lon-p[1])/2)**2,d=12742000*Math.asin(Math.sqrt(a));if(!best||d<best[0])best=[d,q];}
  if(best&&best[0]<2000)QTHome.set(best[1].slug,best[1].label,true);}
// Default order: nearest to furthest. Location stays in the browser; remembered for 30 minutes.
(function locate(){
  const msg=document.getElementById('locmsg');
  QTGeo.get(p=>{here=p;autoHome(here);autoJump(here);renderList();loadDrive();homeView();},{},
    ()=>{if(sortBy==='near'){sortBy='busy';document.querySelectorAll('#sortbar .chipbtn').forEach(x=>x.classList.toggle('on',x.dataset.s==='busy'));
      msg.textContent='Location not shared, so sorted by busiest. Tap Nearest to try again.';renderList();}});
})();
"""


def index_page(days, all_metrics, labels, cfg):
    # "Today in full" follows the UK date: Riyadh passes midnight hours before the rest, leaving a one-park day
    latest = uk_day(days)
    own_day = local_days(days, all_metrics)[0]  # attractions that have opened on their own local date, for today's availability
    today_m = {sl: all_metrics[d][sl] for sl, d in own_day.items()}
    title = cfg.get("site_title", "Theme Park Queue Tracker")
    info = park_info()
    mp = load_map()
    today_iso = date.today().isoformat()

    parks, open_ms = [], []
    for slug, p in info.items():
        last_day = next((d for d in reversed(days) if slug in all_metrics[d]), None)
        m = all_metrics[last_day][slug] if last_day else None
        is_open = bool(m and m.get("open_now"))
        ctry = country_of(p)
        rec = {"slug": slug, "label": p["label"], "country": ctry, "flag": FLAGS.get(ctry, "📍"),
               "lat": p["lat"], "lon": p["lon"], "open": int(is_open), "day": last_day,
               "when": ("today" if last_day == park_now(slug, p.get("tz")).date().isoformat() else nice_date(last_day, False)) if last_day else None,
               "avg": m["avg_wait"] if m else None, "peak": m["peak_wait"] if m else None,
               "now": m["timeline"][-1]["avg"] if is_open else None,
               "lv": level(m["timeline"][-1]["avg"] if is_open else (m["avg_wait"] if m else None))[0],
               "spark": [t["avg"] for t in m["timeline"]] if is_open else [],
               "rides": [[r["ride"], r["wait"], r.get("kind", "family"), r.get("typ", 0), int(bool(r.get("nopick"))), r.get("pop", 0)] for r in m["now"] if r["state"] == "open"] if is_open else [],
               "top": [[r["ride"], r["wait"], ride_level(r["wait"], r.get("ravg"))] for r in sorted((r for r in m["now"] if r["state"] == "open" and r["wait"] > 0),
                                                             key=lambda r: -r["wait"])[:5]] if is_open else [],
               "ka": today_kind_avgs(m) if is_open else {}, "tz": p.get("tz"),
               "rep": reputation(slug, days, all_metrics, cfg)[0], "rl": None,
               "down": sum(1 for r in m["now"] if r["state"] == "down") if is_open else 0,
               "asof": m["last"] if m else None}
        ss = park_schedule_status(slug, p.get("tz"))
        adv = advertised_hours().get((slug, park_now(slug, p.get("tz")).date().isoformat()))
        if adv and adv[3].tzinfo and not is_open and (not m or datetime.fromisoformat(m["last_ts"]) < adv[3]):
            rec["oh"] = [int(x.timestamp() * 1000) for x in adv[3:5]]  # "Open now, no data yet" from opening until the first report
        if first_report_gap(slug, m) == "silent":
            rec.pop("oh", None)
            rec["nolive"] = 1  # advertised open now, but the live feeds show nothing running all day
        if ss.get("known"):
            rec["hrs"] = ss.get("hours") or ""
            rec["nxt"] = ss.get("next") or ""
        if mp:
            rec["x"], rec["y"] = project(mp, p["lat"], p["lon"])
        parks.append(rec)
        if is_open:
            open_ms.append((slug, m))

    # ---- summary tiles: one set for all attractions, and one per country for when a country is picked on the map
    _fcache = {}
    def tomorrow_fc(r):
        """The crowd forecast for tomorrow in the attraction's own time, if it is advertised as open (or has no schedule)."""
        sl = r["slug"]
        if sl not in _fcache:
            pi = park_info().get(sl, {})
            _fcache[sl] = forecast_park(sl, country_of(pi), days, all_metrics, cfg)
        f = _fcache[sl]
        tmr = (park_now(sl, r.get("tz")).date() + timedelta(days=1)).isoformat()
        x = next((d for d in f["days"] if d["d"] == tmr), None)
        if not x or x["open"] is False or x["tbc"] or not x["wait"] or not f["has_history"]:
            return None
        return x

    def today_preopen_fc(r):
        """Today's crowd forecast, but only between local midnight and the attraction's advertised opening time
        (Daz, 21 Dec: open the site early and see the best place to go today, not tomorrow)."""
        sl = r["slug"]
        tomorrow_fc(r)  # fills the cache
        f = _fcache[sl]
        now = park_now(sl, r.get("tz"))
        x = next((d for d in f["days"] if d["d"] == now.date().isoformat()), None)
        if not x or x["open"] is not True or not x["wait"] or not f["has_history"] or not x["hours"]:
            return None
        return x if now.strftime("%H:%M") < x["hours"][:5] else None

    def closed_all_day(r, ahead):
        """True if the attraction doesn't open at all today (ahead=0) or tomorrow (1), by its own local date. One that
        publishes no hours counts as closed today only once it's afternoon there with no readings, and never for tomorrow."""
        sl = r["slug"]
        tomorrow_fc(r)  # fills the cache
        now = park_now(sl, r.get("tz"))
        d = (now.date() + timedelta(days=ahead)).isoformat()
        if not ahead and own_day.get(sl) == d:
            return False
        x = next((y for y in _fcache[sl]["days"] if y["d"] == d), None)
        if not x or x["open"] is None:
            return not ahead and now.hour >= 12
        return x["open"] is False

    WAIT_FLOOR = 10  # waits under this count as equal, so among quiet attractions the rating decides (Daz: small parks shouldn't win on tiny queues)
    def rec_weight(sl):
        return 1.6 - 1.2 * reputation(sl, days, all_metrics, cfg)[0] / 100  # A ~x0.4 ... G x1.6
    RH_FULL = 300  # ride-hours for the best factor, e.g. 30 rides running for 10 hours
    _rh = {}
    def ride_hours(sl, x):
        """Tomorrow's opening hours x rides expected to run (ride count x forecast availability) (Daz, 20 Dec)."""
        if (sl, x["d"]) not in _rh:
            hrs = None
            mm = re.match(r"(\d\d):(\d\d)\D+(\d\d):(\d\d)", x.get("hours") or "")
            if mm:
                a_, b_ = int(mm[1]) * 60 + int(mm[2]), int(mm[3]) * 60 + int(mm[4])
                hrs = ((b_ - a_) % 1440) / 60 or None
            n = reputation(sl, days, all_metrics, cfg)[1]
            av = avail_forecast(sl, x["d"], days, all_metrics)["pct"]
            _rh[(sl, x["d"])] = (hrs, n, av, hrs * n * av / 100 if hrs and n and av is not None else None)
        return _rh[(sl, x["d"])]
    def rh_factor(sl, x):
        rh = ride_hours(sl, x)[3]
        return 1.0 if rh is None else 1.3 - 0.6 * min(rh, RH_FULL) / RH_FULL  # x0.7 for lots of ride-hours ... x1.3 for very few
    def rec_score(w, sl, x):
        return max(w, WAIT_FLOOR) * rec_weight(sl) * rh_factor(sl, x)

    def krow(icon, label, val, cls="", title=""):
        t = f' title="{title}"' if title else ""
        t = f' title="{title or label}"'
        return f'<span class="kl"{t}><span class="kn"><i>{icon}</i><span class="kt">{label}</span></span><b class="{cls}">{val}</b></span>'

    def kinfo(tag, rows, live=False, more=""):
        return (f'<span class="estl{" lv2" if live else ""}">{tag}</span>' + (f'<span class="klbox">{"".join(rows)}</span>' if rows else "") + more)

    def open_card(open_ms, parks):
        later, closed = opening_status(parks, open_ms)
        dur = lambda m: f"{m // 60} h {m % 60:02d}" if m >= 60 else f"{m} min"
        rows = [krow("🕘", "Opening later", len(later), "", "Opening later today"), krow("🌙", "Closed today", closed)]
        if later:
            m, sl, t = later[0]
            nm = esc(labels.get(sl, sl))
            rows.append(f'<span class="kl" title="Next to open: {nm}, {t} local time"><span class="kn"><i>⏭️</i><span class="kt knx1">{nm}</span></span>'
                        f'<b data-at="{int(time.time() * 1000) + m * 60000}">{dur(m)}</b></span>')
        return kinfo("Live", rows, True)

    def opening_status(parks, open_ms):
        """For the 'open now' card: how many open later today, how many are closed today, and the next few to open."""
        open_sl = {sl for sl, _ in open_ms}
        later, closed = [], 0
        for r in parks:
            sl = r["slug"]
            if sl in open_sl:
                continue
            tomorrow_fc(r)  # fills the cache
            now = park_now(sl, r.get("tz"))
            x = next((d for d in _fcache[sl]["days"] if d["d"] == now.date().isoformat()), None)
            mm = re.match(r"(\d\d):(\d\d)", (x or {}).get("hours") or "")
            if x and x["open"] is True and mm:
                mins = int(mm[1]) * 60 + int(mm[2]) - (now.hour * 60 + now.minute)
                if mins > 0:
                    later.append((mins, sl, x["hours"][:5]))
                    continue
            closed += 1
        later.sort()
        return later, closed

    def build_kpis(open_ms, parks, where):
        scope = {r["slug"] for r in parks}
        # best for tomorrow: short forecast queues (floored at WAIT_FLOOR), weighted by rating (x0.4 best to x1.6 lowest)
        # before opening time, "best to visit today" among attractions that haven't opened yet; otherwise tomorrow
        when = "today"
        cands = [(x["wait"], r["slug"], x) for r in parks for x in [today_preopen_fc(r)] if x]
        if not cands:
            when = "tomorrow"
            cands = [(x["wait"], r["slug"], x) for r in parks for x in [tomorrow_fc(r)] if x]
        tmr = sorted(cands, key=lambda t: (t[2]["open"] is not True, round(rec_score(t[0], t[1], t[2]), 1), t[0]))  # a tie goes to the shorter forecast wait
        # nothing open here all day: the card says only that, with no title (Daz, 24 Dec). Tonight, with nothing left to
        # visit today and everything closed tomorrow, it says so for tomorrow. Its pop-up still lists the next day's best.
        # From 5pm there, a day with everything closed shows tomorrow's best as usual, if there is one (Daz, 26 Dec).
        evening = tmr and all(park_now(r["slug"], r.get("tz")).hour >= 17 for r in parks)
        shut = "today" if not evening and not open_ms and all(closed_all_day(r, 0) for r in parks) else \
               "tomorrow" if not tmr and all(closed_all_day(r, 1) for r in parks) else None
        n_open = len(open_ms)
        now_avgs = [m["timeline"][-1]["avg"] for _, m in open_ms if m["timeline"][-1]["avg"] > 0]
        busiest = max(open_ms, key=lambda x: x[1]["timeline"][-1]["avg"], default=None)
        quietest = min(open_ms, key=lambda x: x[1]["timeline"][-1]["avg"], default=None)
        longest = None
        down = 0
        for slug, m in open_ms:
            for r in m["now"]:
                if r["state"] == "open" and (longest is None or r["wait"] > longest[2]):
                    longest = (slug, r["ride"], r["wait"])
                if r["state"] == "down":
                    down += 1
        av = [m["avail"] for m in (m for sl, m in today_m.items() if sl in scope)]
        poss, act = sum(a["possible_h"] for a in av), sum(a["actual_h"] for a in av)
        avail_pct = round(min(100.0, 100 * act / poss), 1) if poss else None
        # today's forecast availability, weighted by each attraction's ride-hours like the actual figure
        _af = {sl: avail_forecast(sl, own_day[sl], days, all_metrics)["pct"] for sl, m in today_m.items() if sl in scope}
        _fw = [(_af[sl], m["avail"]["possible_h"]) for sl, m in today_m.items() if sl in _af and m["avail"]["possible_h"]]
        avail_fc = round(sum(f * w for f, w in _fw) / sum(w for _, w in _fw), 1) if _fw else None
        avg_now = statistics.mean(now_avgs) if now_avgs else None
        L = "Live"
        tk = lambda u: f'<a class="kmore" href="{esc(u)}" target="_blank" rel="noopener" title="Official website">🎟️ Buy tickets →</a>'
        kpis = [
            ("Visitor attractions open now", f"{n_open} <span class='sub' style='font-size:15px'>of {len(parks)}</span>",
             open_card(open_ms, parks)),
            ("Average wait now", f'<span class="tx-{level(avg_now)[0]}">{fmt(avg_now, " min", 0)}</span>' if avg_now is not None else "–",
             "across open attractions" if avg_now is not None else "All attractions closed"),
            ("Busiest attraction now", esc(labels.get(busiest[0], busiest[0])) if busiest else "–",
             (kinfo(L, [krow("⏳", "Avg queue", fmt(busiest[1]["timeline"][-1]["avg"], " min", 0))], True) if busiest else "All attractions closed")),
            ("Quietest attraction now", esc(labels.get(quietest[0], quietest[0])) if quietest else "–",
             (kinfo(L, [krow("⏳", "Avg queue", fmt(quietest[1]["timeline"][-1]["avg"], " min", 0))], True) if quietest else "All attractions closed")),
            ("Longest queue now", f'{longest[2]} min' if longest else "–",
             f'{esc(longest[1])}, {esc(labels.get(longest[0], longest[0]))}' if longest else "All attractions closed" if not n_open else "no rides open"),
            ("Rides with temporary delay", f'<span class="{"tx-vbusy" if down else ""}">{down}</span>',
             kinfo(L, [krow("🏰", "Open attractions", n_open)], True) if n_open else "All attractions closed"),
            ("Ride availability", f'<span class="tx-{avail_level(avail_pct)}">{fmt(avail_pct, "%", 0)}</span>',
             (f'<span class="ko"><span>Actual today</span><b class="tx-{avail_level(avail_pct)}">{fmt(avail_pct, "%", 0)}</b></span>'
              + (f'<span class="ko"><span>Forecast today</span><b class="tx-{avail_level(avail_fc)}">{fmt(avail_fc, "%", 0)}</b></span>' if avail_fc is not None else "")
              + (f'<span class="ko"><span>Vs forecast</span><b>{avail_pct - avail_fc:+.0f} pts</b></span>' if avail_pct is not None and avail_fc is not None else "")
              + '<a href="availability/index.html" style="display:block;margin-top:6px">all attractions →</a>') if latest else "no data yet"),
            (f"Best attraction to visit {when}", f'<a href="parks/{esc(tmr[0][1])}.html" style="color:inherit">{esc(labels.get(tmr[0][1], tmr[0][1]))}</a>' if tmr else "–",
             kinfo("Estimated", ['<span class="fqh">Forecasted average queues</span>' + krow("⏳", "", fmt(tmr[0][2]["show"], " min", 0), f'tx-{tmr[0][2]["lv"]}', "Expected average queue time")]
                   + ([krow("🕘", "", tmr[0][2]["hours"], "", "Opening hours")] if tmr[0][2]["hours"] else []),
                   more=tk(official_site(tmr[0][1], cfg)) if official_site(tmr[0][1], cfg) else "") if tmr else kinfo("Estimated", [krow("⏳", "Avg queue", "–")])),
        ]
        # ---- larger detail cards shown when hovering (or tapping) a summary tile
        def li(left, right, sub=""):
            return (f'<li><div><div class="pl">{left}</div>{f"<div class=sub>{sub}</div>" if sub else ""}</div>'
                    f'<div class="pr">{right}</div></li>')

        def pop(title, items, empty, foot=""):
            inner = f'<ul class="poplist">{"".join(items)}</ul>' if items else f'<p class="sub">{empty}</p>'
            return f'<div class="pop" role="tooltip"><h4>{title}</h4>{inner}{foot}</div>'

        def chip(v, lv, unit=""):
            return f'<span class="chip lv-{lv}">{fmt(v, unit, 0)}</span>'

        _nowms = datetime.now(timezone.utc).timestamp() * 1000
        by_now = sorted(open_ms, key=lambda x: -x[1]["timeline"][-1]["avg"])
        pops = []
        pops.append(pop("All tracked visitor attractions", [
            li(f'<a href="parks/{esc(r["slug"])}.html">{esc(r["label"])}</a>',
               '<span class="badge lv-quiet" style="font-size:11px">Open</span>' if r["open"] else
               f'<span class="badge lv-none" style="font-size:11px">{"Not yet open today" if r.get("oh") and _nowms < r["oh"][0] else "Park closed"}</span>',
               esc(r["country"]) + (f' · last open {r["when"]}' if not r["open"] and r["day"] else ""))
            for r in sorted(parks, key=lambda r: (-r["open"], r["label"].lower()))], "No visitor attractions tracked yet."))
        pops.append(pop("Average posted wait right now", [
            li(f'<a href="parks/{esc(sl)}.html">{esc(labels.get(sl, sl))}</a>', chip(m["timeline"][-1]["avg"], level(m["timeline"][-1]["avg"])[0], " min"),
               f'{sum(1 for r in m["now"] if r["state"] == "open")} rides open · as of {m["last"]}')
            for sl, m in by_now], "No visitor attractions are open right now."))
        pops.append(pop("Busiest visitor attractions right now", [
            li(f'{i}. <a href="parks/{esc(sl)}.html">{esc(labels.get(sl, sl))}</a>', chip(m["timeline"][-1]["avg"], level(m["timeline"][-1]["avg"])[0], " min"),
               f'today: avg {fmt(m["avg_wait"], " min", 0)}, peak {fmt(m["peak_wait"], " min", 0)} at {m["peak_time"]}'
               + (f' · busiest ride {esc(m["busiest_ride"])}' if m["busiest_ride"] else ""))
            for i, (sl, m) in enumerate(by_now, 1)], "No visitor attractions are open right now."))
        top_rides = sorted(((r["wait"], r["ride"], sl, r["land"]) for sl, m in open_ms for r in m["now"] if r["state"] == "open" and r["wait"] > 0),
                           reverse=True)[:12]
        pops.append(pop("Quietest visitor attractions right now", [
            li(f'{i}. <a href="parks/{esc(sl)}.html">{esc(labels.get(sl, sl))}</a>', chip(m["timeline"][-1]["avg"], level(m["timeline"][-1]["avg"])[0], " min"),
               f'{sum(1 for r in m["now"] if r["state"] == "open")} rides open · today avg {fmt(m["avg_wait"], " min", 0)}')
            for i, (sl, m) in enumerate(reversed(by_now), 1)], "No visitor attractions are open right now."))
        pops.append(pop("Longest queues right now", [
            li(f'{i}. {esc(ride)}', chip(w, level(w)[0], " min"), f'<a href="parks/{esc(sl)}.html">{esc(labels.get(sl, sl))}</a>' + (f' · {esc(land)}' if land else ""))
            for i, (w, ride, sl, land) in enumerate(top_rides, 1)], "No rides are open right now."))
        downs = [(r["ride"], sl, r["state"]) for sl, m in open_ms for r in m["now"] if r["state"] in ("down", "allday")]
        pops.append(pop("Rides not running right now", [
            li(esc(ride), '<span class="chip lv-vbusy">Temporary delay</span>' if st == "down" else '<span class="chip lv-busy">Not opened today</span>',
               f'<a href="parks/{esc(sl)}.html">{esc(labels.get(sl, sl))}</a>')
            for ride, sl, st in sorted(downs, key=lambda x: (x[2] != "down", labels.get(x[1], x[1]), x[0]))],
            "Every ride that should be running is running. Seasonal and refurbishment closures are not counted."))
        av_rows = sorted(((sl, m) for sl, m in today_m.items() if sl in scope), key=lambda x: -(x[1]["avail"]["pct"] or 0))
        pops.append(pop("Ride availability today", [
            li(f'<a href="parks/{esc(sl)}.html">{esc(labels.get(sl, sl))}</a>', chip(m["avail"]["pct"], avail_level(m["avail"]["pct"]), "%"),
               f'{m["avail"]["actual_h"]:.0f} of {m["avail"]["possible_h"]:.0f} ride-hours · {m["avail"]["down_h"]:.1f} h temporary delays'
               + (f' · {len(m["avail"]["unplanned"])} not opened' if m["avail"]["unplanned"] else "")
               + (f' · forecast {fmt(_af[sl], "%", 0)}' if _af.get(sl) is not None else ""))
            for sl, m in av_rows], "No data today yet.", '<p class="sub" style="margin:10px 0 0"><a href="availability/index.html">Open the availability page →</a></p>'))
        def rep_txt(sl):
            sc, n, t, st, vis = reputation(sl, days, all_metrics, cfg)
            return f'{vis[0] / 1e6:.1f}m guests a year' if vis else ''  # the rating itself is never shown (Daz, 21 Dec)
        def score_txt(w, sl, x):
            sc, k = reputation(sl, days, all_metrics, cfg)[0], rec_weight(sl)
            wt = f'{w:.1f} min wait' if w >= WAIT_FLOOR else f'{WAIT_FLOOR} min (forecast {w:.1f}, short waits count as {WAIT_FLOOR})'
            hrs, n, av, rh = ride_hours(sl, x)
            rht = (f' × {rh_factor(sl, x):.2f} ride-hours ({hrs:g} h × {n} rides × {av:.0f}% forecast availability = {rh:.0f} ride-hours)' if rh is not None
                   else ' × 1.00 ride-hours (not known yet)')
            return (f'<br><span class="scoreln">Score <b>{rec_score(w, sl, x):.1f}</b> = {wt} × {k:.2f} rating weight (rating score {sc:.0f}/100){rht}'
                    + ('' if x["open"] is True else ', hours not published') + '</span>')
        # the header row has a class, so shorts.py (which reads only plain <li> rows from this list) skips it
        fq_head = ['<li class="fqh">Forecasted average queues</li>'] if tmr else []
        pops.append(pop(f"Best attractions to visit {when}", fq_head + [
            li(f'{i}. <a href="parks/{esc(sl)}.html">{esc(labels.get(sl, sl))}</a>', chip(x["show"], x["lv"], " min"),
               " · ".join(t for t in [rep_txt(sl), f'open {x["hours"]}' if x["hours"] else "hours not published"] if t) + (f' · {", ".join(x["why"])}' if x.get("why") else "")
               )
            for i, (w, sl, x) in enumerate(tmr[:12], 1)], f"No attraction has a forecast for {when} yet.",
            '<p class="sub" style="margin:10px 0 0"><b>How the order works:</b> shortest expected average queue time first, adjusted for how many rides '
            'are expected to run (opening hours × rides × forecast availability) and each attraction\'s track record. Attractions with advertised '
            'opening hours come before ones that haven\'t published hours. <a href="forecast/index.html">All forecasts →</a></p>'))
        order = [0, 7, 6, 5, 2, 3, 4, 1]  # Daz 21 Dec: open, best, availability, delays, busiest, quietest, longest queue, average wait
        if shut:
            kpis[7] = ("", f'<span class="allv">No attractions are open {shut}</span>', "")
            if not tmr and all(closed_all_day(r, 1) for r in parks):
                pops[7] = pop(f"No attractions are open {shut}", [], "None are open tomorrow either." if shut == "today" else "Every attraction here is closed.")
        kpis, pops = [kpis[i] for i in order], [pops[i] for i in order]
        kpi_html = "".join(f'<div class="kpi" tabindex="0">{f'<div class="k">{k}</div>' if k else ""}<div class="v">{v}</div>{f'<div class="s">{s}</div>' if s else ""}{pp}</div>'
                           for (k, v, s), pp in zip(kpis, pops))
        return kpi_html

    kpi_sets = {"All": build_kpis(open_ms, parks, "All regions")}
    for ctry in sorted({r["country"] for r in parks}):
        sub_parks = [r for r in parks if r["country"] == ctry]
        sub_open = [(sl, m) for sl, m in open_ms if any(r["slug"] == sl for r in sub_parks)]
        kpi_sets[ctry] = build_kpis(sub_open, sub_parks, esc(ctry))
    kpi_html = kpi_sets["All"]

    # ---- map
    counts = defaultdict(int)
    for r in parks:
        counts[r["country"]] += 1
    chips = ['<button class="chipbtn on" data-c="All">All</button>'] + [
        f'<button class="chipbtn" data-c="{esc(c)}" title="{esc(c)}: {n} attraction{"s" if n != 1 else ""}">{CHIP_NAME.get(c, esc(c))}</button>'
        for c, n in sorted(counts.items(), key=lambda x: (x[0] in FAR_COUNTRIES, -x[1], x[0]))]
    # ---- the globe: country outlines in lon/lat (assets/globe.json) drawn in the browser by d3-geo
    globe_js = ""
    try:
        with open(os.path.join(ROOT, "assets", "globe.json"), encoding="utf-8") as f:
            globe_data = f.read()
        with open(os.path.join(ROOT, "assets", "d3-geo-bundle.min.js"), encoding="utf-8") as f:
            globe_js = f.read()
    except OSError:
        globe_data = "{}"

    def globe_view(pts, min_span=10.0):
        """Centre and angular size (degrees) that frames these [lat, lon] points."""
        if not pts:
            return {"lon": -25, "lat": 38, "span": 180}
        lats = [a for a, _ in pts]
        lons = [o for _, o in pts]
        lat0 = (min(lats) + max(lats)) / 2
        lon0 = (min(lons) + max(lons)) / 2
        span = max(max(lats) - min(lats), (max(lons) - min(lons)) * math.cos(math.radians(lat0))) * 1.25
        return {"lon": round(lon0, 2), "lat": round(lat0, 2), "span": round(max(span, min_span), 1)}

    pts_by = defaultdict(list)
    for r in parks:
        if r.get("lat") is not None:
            pts_by[r["country"]].append((r["lat"], r["lon"]))
    boxes = {c: globe_view(v) for c, v in pts_by.items()}
    view = {"lon": -40, "lat": 40, "span": 180}  # All: the whole globe, turned to sit between the USA and Europe
    # closed attractions stay on the globe as grey dots, drawn first so open ones sit on top
    dots = "".join(
        f'<circle class="dot{"" if r["open"] else " off"}" data-slug="{esc(r["slug"])}" data-c="{esc(r["country"])}" data-lon="{r["lon"]}" data-lat="{r["lat"]}" r="6" '
        f'fill="var(--{r["lv"] if r["open"] else "offdot"})"></circle>'
        for r in sorted(parks, key=lambda r: r["open"]) if r.get("lat") is not None)
    map_svg = (f'<svg id="map" viewBox="0 0 600 420" role="img" aria-label="Globe of tracked visitor attractions">'
               f'<defs><radialGradient id="seag" cx="40%" cy="35%" r="70%"><stop offset="0" stop-color="var(--sea1)"/>'
               f'<stop offset="1" stop-color="var(--sea2)"/></radialGradient></defs>'
               f'<circle class="sea" r="0" fill="url(#seag)"/><path class="grat"/><g id="lands"></g><g id="dots">{dots}</g>'
               f'<circle id="ring" class="ring" r="0"/><circle class="rim" r="0"/></svg>')

    # ---- 14-day history
    recent = days[-14:]
    hist = {"days": [{"d": d, "l": date.fromisoformat(d).strftime("%-d %b")} for d in reversed(recent)], "rows": {}}
    for r in parks:
        vals = []
        for d in reversed(recent):
            m = all_metrics[d].get(r["slug"])
            vals.append([m["avg_wait"], level(m["avg_wait"])[0]] if m else None)
        if any(vals):
            hist["rows"][r["slug"]] = vals

    options = "".join(f'<option value="days/{d}.html">{nice_date(d, False)}</option>' for d in reversed(days)
                      if d < datetime.now(ZoneInfo("Europe/London")).date().isoformat())  # today has its own button
    built = datetime.now(timezone.utc).strftime("%-d %b %Y, %H:%M UTC")
    body = f"""<header class="topbar"><div class="wrap"><h1><a href="index.html" class="homelink brand" aria-label="{esc(title)} home"><img src="favicon.svg" alt="" width="44" height="44"><span class="bname">{esc(title.rsplit(" ", 1)[0]) + " <b>" + esc(title.rsplit(" ", 1)[-1]) + "</b>" if " " in title else esc(title)}</span></a> <small>UK, Europe &amp; worldwide</small></h1>
<div class="pills navrow">{f'<a class="pill navb" data-day="days/today.html" href="days/today.html"><span class="ni">📊</span><span class="nl">Today in full</span></a>' if latest else ''}
<a class="pill navb" href="day.html"><span class="ni">🏠</span><span class="nl">Your day</span></a>
<a class="pill navb" data-day="availability/index.html" href="availability/index.html"><span class="ni">🛠️</span><span class="nl nlsm">Ride performance</span></a>
<label class="pill navb navsel"><span class="ni">📅</span><span class="nl">Past days</span><select id="dayjump" aria-label="Open a past day"><option value="">Past days</option>{options}</select></label>
<button type="button" class="pill navb instb" title="Add Theme Park Clock to your Home Screen"><span class="ni">📲</span><span class="nl">Add to Home Screen</span></button>
<a class="pill navb" href="{YOUTUBE_URL}" target="_blank" rel="noopener" title="See our latest analysis on YouTube"><span class="ni">▶️</span><span class="nl">YouTube</span></a></div></div></header>
<main class="wrap">
<div class="cbar"><span class="cbar-l">🌍 Country</span><div class="chips onerow">{''.join(chips)}</div></div>
<div class="kpis" id="kpis">{kpi_html}</div>{"".join(f'<template class="kpiset" data-c="{esc(c)}">{h}</template>' for c, h in kpi_sets.items())}
<div class="panes">
<section class="pane" id="mapcard"><div class="pane-head"><h2>🗺️ Map</h2>{f'<a id="mapday" data-day="days/today.html" href="days/today.html">📊 Today in full →</a>' if latest else ''}</div>
<div class="mapbox">{map_svg}<div class="mapctl"><button type="button" data-z="in" aria-label="Zoom in">+</button><button type="button" data-z="out" aria-label="Zoom out">−</button><button type="button" data-z="all" aria-label="Show everywhere" style="font-size:15px">⤢</button></div><div class="maptip" id="maptip"></div><div class="maphint">Drag to spin · pinch or +/− to zoom · tap a dot</div></div></section>
<section class="pane"><div class="pane-head"><h2 id="listtitle">Visitor Attractions</h2>
<div class="tabs"><button class="on" data-t="parks">Right now</button><button data-t="hist">Last 14 days</button></div></div>

<div class="sortbar" id="sortbar"><span class="sortlbl">Sort:</span><span class="sortbtns"><button class="chipbtn on" data-s="near" title="Nearest first">📍 Nearest</button><button class="chipbtn" data-s="busy" title="Busiest first">🔥 Busiest</button><button class="chipbtn" data-s="quiet" title="Quietest first">🌿 Quietest</button><button class="chipbtn" data-s="az" title="A to Z">🔤 A–Z</button></span><span id="locmsg"></span>{legend_html().replace('class="legend"', 'class="legend" style="margin:0 0 0 auto"').replace('</div>', '<span class="sub">⚡ thrill · 👨‍👩‍👧 family</span></div>')}</div>
<div class="list" id="plist"></div><div class="list" id="hlist" style="display:none"></div></section>
</div>
<footer>{YT_LINE}{INSTALL_LINE}{ATTRIBUTION}<p>{esc(title)} · updated {built}</p></footer></main>"""
    # inputs for re-ranking "best attraction to visit" in the browser once the visitor's location and drive times are known
    best_in = {}
    for r in parks:
        sl = r["slug"]
        tomorrow_fc(r)
        f = _fcache[sl]
        now = park_now(sl, r.get("tz"))
        def _pack(d):
            x = next((y for y in f["days"] if y["d"] == d), None)
            if not x or x["open"] is not True or not x["wait"] or not f["has_history"] or not x["hours"]:
                return None
            return {"w": x["wait"], "s": x["show"], "h": x["hours"], "lv": x["lv"], "k": round(rec_weight(sl) * rh_factor(sl, x), 3)}
        best_in[sl] = {"c": r["country"], "tz": r.get("tz"), "l": r["label"], "u": official_site(sl, cfg),
                       "t": _pack(now.date().isoformat()), "m": _pack((now.date() + timedelta(days=1)).isoformat())}
    script = (f'<script>const PARKS={json.dumps(parks)};const HIST={json.dumps(hist)};const BESTIN={json.dumps(best_in)};'
              f'const MAPVIEW={json.dumps(view)};const REPLINE="";const COUNTRYBOX={json.dumps(boxes)};const GLOBE={globe_data};' + globe_js + ';' + PROFILE_JS + DASH_JS + '</script>')
    home_ld = {"@context": "https://schema.org", "@graph": [
        {"@type": "WebSite", "@id": SITE_URL + "/#website", "name": "Theme Park Clock", "alternateName": "themeparkclock.co.uk", "url": SITE_URL + "/",
         "inLanguage": "en-GB", "publisher": {"@id": SITE_URL + "/#org"}},
        {"@type": "Organization", "@id": SITE_URL + "/#org", "name": "Theme Park Clock", "url": SITE_URL + "/", "logo": SITE_URL + "/icon-512.png", "sameAs": [YOUTUBE_URL]}]}
    return f"""<!DOCTYPE html>
<html lang="en-GB"><head><meta charset="utf-8">{DAY_REDIRECT_JS}<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
{head_meta(f"{title}: live theme park queue times and forecasts", f"Live queue times for {len(parks)} theme parks in the UK, Europe, the Americas, Asia and Australia, with crowd forecasts, ride availability and a free plan for your day.", "", ld=home_ld)}{ICON_LINKS}{FONTS}
<style>{CSS}{DASH_CSS}{HOME_CSS}</style></head><body class="dash">{body}{HOME_JS}{script}{POP_CLOSE_JS}{INSTALL_JS}{FRESH_JS}{PULL_JS}{USAGE_JS}</body></html>"""


# ---------- ride drill-down ----------

CAP_TOP, CAP_NEED = 5, 4  # capacities count only where the busiest ride and at least 4 of the 5 busiest have a published figure
_CAPS = None


def ride_capacities(slug, days, all_metrics):
    """{ride: riders per hour} for every ride with a queue, or None if capacity isn't used at this attraction.
    Rides without a published figure get a cautious one, the lower quartile of all the published figures, so that a guess
    can't lift a ride past ones we know about."""
    global _CAPS
    if _CAPS is None:
        _CAPS = {p: {norm(r): n for r, n in v.items()} for p, v in db.capacities().items()}
    known = _CAPS.get(slug)
    if not known:
        return None
    waits = defaultdict(list)
    for d in days:
        for r in (all_metrics[d].get(slug) or {}).get("rides", []):
            waits[r["ride"]].append(r["avg"])
    rides = [r for r in waits if statistics.mean(waits[r]) > 0]
    busiest = sorted((r for r in rides if not NO_PICK.search(r)), key=lambda r: -statistics.mean(waits[r]))[:CAP_TOP]
    if len(busiest) < CAP_TOP or norm(busiest[0]) not in known or sum(norm(r) in known for r in busiest) < CAP_NEED:
        return None
    guess = statistics.quantiles([n for v in _CAPS.values() for n in v.values()], n=4)[0]
    return {r: known.get(norm(r), guess) for r in waits}


def popularity(slug, days, all_metrics):
    """Popularity rank from queues: each day, a ride's queue as a share of the attraction's biggest queue (0-100),
    averaged over every day it ran. The size of a queue is the average wait x riders per hour (about how many people are
    waiting) where the busiest rides' capacities are published (see ride_capacities), otherwise the average wait.
    Returns {ride: (score, rank, total, days)}."""
    cap = ride_capacities(slug, days, all_metrics)
    size = lambda r: r["avg"] * (cap[r["ride"]] / 60 if cap else 1)
    sc = defaultdict(list)
    for d in days:
        m = all_metrics[d].get(slug)
        if not m:
            continue
        top = max((size(r) for r in m["rides"]), default=0)
        if top <= 0:
            continue
        for r in m["rides"]:
            sc[r["ride"]].append(100 * size(r) / top)
    avg = {k: statistics.mean(v) for k, v in sc.items()}
    order = sorted(avg, key=lambda k: -avg[k])
    return {k: (round(avg[k]), i + 1, len(order), len(sc[k])) for i, k in enumerate(order)}


CAP_CREDIT = ('Capacities: <a href="https://en.wikipedia.org/" rel="noopener">Wikipedia</a>, '
              '<a href="https://creativecommons.org/licenses/by-sa/4.0/" rel="noopener">CC BY-SA 4.0</a>; estimated where none is published.')


def popularity_note(by_people):
    """One sentence on how the score is worked out, for the park and ride pages."""
    if by_people:
        return ("Score out of 100: about how many people are usually queuing for each ride (queue time × riders per hour) compared with "
                "the attraction's biggest queue, averaged over every day we have recorded. " + CAP_CREDIT)
    return ("Score out of 100: how long each ride's queue is compared with the busiest ride, "
            "averaged over every day we have recorded.")


def popularity_card(pop, by_people=False):
    if not pop:
        return ""
    top = sorted(pop.items(), key=lambda kv: kv[1][1])[:5]
    items = "".join(
        f'<li><span class="rank">{p[1]}</span><div><div class="name">{esc(n)}</div>'
        f'<div class="bar"><i style="width:{max(4, p[0])}%;background:var(--accent)"></i></div></div><span class="val">{p[0]}</span></li>'
        for n, p in top)
    return ('<div class="lbcard"><h3>👥 Most popular rides</h3><ol class="lb">' + items + '</ol>'
            f'<p class="sub" style="margin:6px 0 0;font-size:12px">{popularity_note(by_people)}</p></div>')


def ride_history(slug, days, all_metrics, cfg):
    """Per-ride daily history for one park, saved as docs/rides/<slug>.json and read by ride.html.

    Each day: [avg wait, peak wait, minutes running, minutes it should have run, minutes broken down, status]
    status: "ran", "shut" (unplanned all-day closure, counts against availability) or "planned"
    (scheduled maintenance / seasonal closure, left out of availability).
    """
    info = ride_info(slug, cfg)
    rides = {}

    def rec(name, land):
        r = rides.setdefault(name, {"land": land, "kind": (info.get(norm(name)) or {}).get("kind") or guess_kind(name, land),
                                    "days": {}})
        if land and not r["land"]:
            r["land"] = land
        return r

    have = [d for d in days if slug in all_metrics[d]]
    for d in have:
        m = all_metrics[d][slug]
        a = m["avail"]
        should = int(round(a["park_hours"] * 60))
        for r in m["rides"]:
            possible = max(r["open_min"], should if a.get("advertised") else r["possible_min"])
            run = min(r["open_min"], possible)
            if a.get("thin"):  # too few readings for an availability figure; the queues seen still count
                run = possible = 0
            rec(r["ride"], r["land"])["days"][d] = [r["avg"], r["max"], run, possible, r["down_min"], "ran"]
        for r in a.get("unplanned", []):
            rec(r["ride"], r["land"])["days"][d] = [0, 0, 0, should, 0, "shut"]
        for r in a.get("scheduled", []):
            rec(r["ride"], r["land"])["days"][d] = [0, 0, 0, 0, 0, "planned"]
    if have:
        last, prev = have[-1], (have[-2] if len(have) > 1 else None)
        m = all_metrics[last][slug]
        series = {r["ride"]: r["series"] for r in m["rides"]}
        for r in m["now"]:
            if r["ride"] in rides:
                st = r["state"] if m.get("open_now") or r["state"] != "open" else "done"  # park closed now: no live queue
                rides[r["ride"]]["now"] = {"state": st, "wait": r["wait"] if st == "open" else 0, "at": m["last"], "day": last}
        for name, ser in series.items():
            rides[name]["s0"] = {"day": last, "pts": ser}
        for r in m["rides"]:
            if r.get("fc_hourly") and r["ride"] in rides:
                rides[r["ride"]]["s0"]["fc"] = r["fc_show"]
                if r["fc_show"] != r["fc_hourly"]:
                    rides[r["ride"]]["s0"]["fm"] = r["fc_hourly"]  # the morning forecast, for checking how close it was
        if prev:
            for r in all_metrics[prev][slug]["rides"]:
                if r["ride"] in rides:
                    rides[r["ride"]]["s1"] = {"day": prev, "pts": r["series"], **({"fc": r["fc_hourly"]} if r.get("fc_hourly") else {})}
    pop = popularity(slug, days, all_metrics)
    for name, r in rides.items():
        if name in pop:
            r["pop"] = list(pop[name])
    for name, r in rides.items():
        r["ravg"] = max((v[1] for v in r["days"].values() if v[5] == "ran"), default=0)  # worst queue seen
        ph = ride_photo(slug, name, {x.get("land") for x in rides.values()}, list(rides))
        if ph:
            r["photo"] = {k: ph[k] for k in ("f", "by", "lic", "page")}
    wk, fc = week_ahead(slug, days, all_metrics, n=30) if have else ([], {"rides": {}})
    for name, r in rides.items():
        if name in fc["rides"]:
            r["afc"] = round(fc["rides"][name], 1)
            if fc.get("hourly", {}).get(name):
                r["afh"] = {h: round(v) for h, v in fc["hourly"][name].items()}
    week = [{"d": x["date"], "s": x["state"], "h": round(x["hours"], 2) if x["hours"] else None, "oc": list(x["oc"]) if x.get("oc") else None} for x in wk]
    # Queue forecast for any day in the next 30: each ride's hourly forecast for the first day, and each day's crowd
    # factor relative to it, both unrounded, so rounding after multiplying gives the same numbers as qfc_for.
    if week:
        factor = lambda d: expected_factor(date.fromisoformat(d), slug, park_info().get(slug, {}), all_metrics, cfg)[0] or 1
        f0 = factor(week[0]["d"])
        for name, hh in shown_forecast(slug, week[0]["d"], days, all_metrics, cfg).items():
            if name in rides and hh:
                rides[name]["qfh"] = {h: round(v, 2) for h, v in hh.items()}
        if len(week) > 1 and week[0]["d"] in have:  # later days also learn from today's readings so far, as in qfc_for
            f1 = factor(week[1]["d"])
            for name, hh in ride_queue_forecast(slug, week[1]["d"], days, all_metrics, cfg).items():
                if name in rides and hh:
                    rides[name]["qfn"] = {h: round(round(v, 2) * f0 / f1, 6) for h, v in hh.items()}
        for w in week:
            w["f"] = round(factor(w["d"]) / f0, 6)
    # How good the forecasts have been. Each day's forecast only used the days before it, so this is a fair check.
    # Queue: 100% minus the total gap between forecast and actual hourly queues as a share of the actual queues.
    # Availability: 100% minus the gap (in percentage points) between the forecast and the actual share of the day it ran.
    qerr, aerr = defaultdict(lambda: [0.0, 0.0, set()]), defaultdict(lambda: [0.0, 0, set()])
    for d in have[-14:]:
        m = all_metrics[d][slug]
        for r in m["rides"]:
            fh, ah = r.get("fc_hourly") or {}, r.get("hourly") or {}
            hs = [h for h in ah if h in fh]
            if hs:
                q = qerr[r["ride"]]
                q[0] += sum(abs(fh[h] - ah[h]) for h in hs); q[1] += sum(ah[h] for h in hs); q[2].add(d)
        fd = avail_forecast(slug, d, days, all_metrics)
        if not fd["n"]:
            continue
        actual = {}
        for r in [] if m["avail"].get("thin") else m["rides"]:  # a few readings can't show how good a forecast was
            pos = max(r["open_min"], r["possible_min"])
            if pos:
                actual[r["ride"]] = 100 * r["open_min"] / pos
        for r in m["avail"].get("unplanned", []):
            actual[r["ride"]] = 0.0
        for name, act in actual.items():
            if name in fd["rides"]:
                a = aerr[name]
                a[0] += abs(fd["rides"][name] - act); a[1] += 1; a[2].add(d)
        for key in ("s0", "s1"):  # the hour-by-hour availability forecast made for the days on the queue chart
            for name, r in rides.items():
                if r.get(key, {}).get("day") == d and fd["hourly"].get(name):
                    r[key]["afh"] = {h: round(v) for h, v in fd["hourly"][name].items()}
    for name, r in rides.items():
        q, a = qerr.get(name), aerr.get(name)
        if q and q[1] > 0:
            r["qacc"] = [max(0, round(100 * (1 - q[0] / q[1]))), len(q[2])]
        if a and a[1]:
            r["aacc"] = [max(0, round(100 - a[0] / a[1])), len(a[2])]
    # No readings yet today (not opened yet, or the feeds show nothing running) but advertised as open: put today first on the
    # through-the-day chart with just the forecast lines, and keep the last day with data as the second choice.
    tz = park_info()[slug].get("tz")
    today = park_now(slug, tz).date().isoformat()
    if have and have[-1] != today and any(w["d"] == today and w["s"] == "open" for w in week):
        qf = qfc_for(slug, today, days, all_metrics, cfg)
        af = avail_forecast(slug, today, days, all_metrics)
        for name, r in rides.items():
            if r.get("s0") and qf.get(name):
                r["s1"] = r["s0"]
                r["s0"] = {"day": today, "pts": [], "fc": qf[name], "nodata": True,
                           **({"afh": {h: round(v) for h, v in af["hourly"][name].items()}} if af["hourly"].get(name) else {})}
    adv = advertised_hours().get((slug, park_now(slug, tz).date().isoformat()))
    lm = all_metrics[have[-1]][slug] if have else None
    oh = ([int(x.timestamp() * 1000) for x in adv[3:5]] if adv and adv[3].tzinfo and not (lm and lm.get("open_now")) and first_report_gap(slug, lm) != "silent"
          and (not lm or datetime.fromisoformat(lm["last_ts"]) < adv[3]) else None)  # open with no report yet between these times
    return {"park": slug, "label": park_info()[slug]["label"], "tz": tz, "oh": oh, "days": have, "rides": rides, "week": week,
            "popnote": popularity_note(bool(ride_capacities(slug, days, all_metrics)))}


RIDE_CSS = """
.mfcw{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:4px;margin-top:10px}.mfc-h{font-size:11px;font-weight:700;color:var(--mute);text-align:center}
.mfc{border-radius:8px;padding:5px 4px;min-height:54px;display:flex;flex-direction:column;align-items:center;justify-content:center;color:#0f1e33;line-height:1.15}.mfc b{font-size:11px;font-weight:600;opacity:.8}.mfc span{font-size:14px;font-weight:800}.mfc small{font-size:10px;opacity:.75}.mfc.bg-none{opacity:.55;color:var(--ink)}
.mfc-go{cursor:pointer;transition:transform .12s,box-shadow .12s}.mfc-go:hover{transform:translateY(-1px)}.mfc-go.sel{box-shadow:0 0 0 3px var(--accent)}
.mfc-tip{margin-top:6px}#mfc-day:not(:empty){margin-top:12px;padding-top:12px;border-top:1px solid var(--line)}
.fcday h3{margin:0 30px 4px 0;font-size:16px}.fcday .sub{margin-bottom:8px}
@media(max-width:640px){.mfc{min-height:46px;padding:3px 2px}.mfc span{font-size:12px}.mfc small{display:none}}
.rd-ph{margin:14px 0 4px;max-width:560px}.rd-ph img{display:block;width:100%;max-height:320px;object-fit:cover;border-radius:14px;box-shadow:0 6px 20px rgba(0,0,0,.25)}
.rd-ph figcaption{font-size:11.5px;opacity:.85;margin-top:6px;color:#fff}.rd-ph figcaption a{color:#fff;text-decoration:underline}
.chipbtn{font:inherit;font-size:13px;font-weight:600;padding:5px 11px;border-radius:999px;border:1px solid var(--line);background:var(--soft);color:var(--ink);cursor:pointer}
.chipbtn:hover{border-color:var(--accent)}.chipbtn.on{background:var(--accent);border-color:var(--accent);color:#fff}
.rd-periods{display:flex;flex-wrap:wrap;gap:8px;margin:4px 0 16px}
.rd-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}
@media(min-width:641px){.rd-grid{grid-template-columns:repeat(var(--nt,4),minmax(0,1fr))}}
.rd-grid .tile:last-child:nth-child(odd){grid-column:1/-1}@media(min-width:641px){.rd-grid .tile:last-child:nth-child(odd){grid-column:auto}}
@media(max-width:640px){.rd-grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}.rd-grid .tile{padding:10px 12px}.rd-grid .tile .k{font-size:11px}.rd-grid .tile .v{font-size:22px}}
.rd-tbl td.n,.rd-tbl th.n{text-align:right}.rd-tbl td,.rd-tbl th{white-space:nowrap}
@media(max-width:640px){.rd-tbl th:nth-child(n+5),.rd-tbl td:nth-child(n+5){display:none}.rd-tbl td,.rd-tbl th{padding-left:6px;padding-right:6px}}
.rd-tbl tr.on td{background:var(--soft);font-weight:700}
.rd-tbl tr{cursor:pointer}
.rb-v{display:flex;flex-wrap:wrap;align-items:baseline;gap:2px 12px;margin:10px 0 4px}.rb-v b{font-size:28px;font-weight:800;color:var(--accent);font-variant-numeric:tabular-nums}.rb-v span{font-size:15px;font-weight:600}
.rb-h{display:flex;justify-content:space-between;align-items:flex-start;gap:12px}.rb-h h2{margin-top:0}.rb-h h2.rb-low{font-size:17px;line-height:1.35}.rb-h .mk{flex:none}
.rd-note{font-size:12.5px;color:var(--mute);margin-top:8px}
"""

RIDE_JS = r"""
(function(){
  const q=new URLSearchParams(location.search),slug=q.get('p'),name=q.get('r');
  const $=id=>document.getElementById(id);
  if(!slug||!name){$('rd').innerHTML='<p class="sub">Pick a ride from an attraction page.</p>';return;}
  Promise.all([fetch('rides/'+encodeURIComponent(slug)+'.json',{cache:'no-cache'}).then(r=>r.json()),
    fetch('day/'+encodeURIComponent(slug)+'.json?v='+Date.now(),{cache:'no-store'}).then(r=>r.json()).then(j=>j.dp).catch(()=>null)]).then(X=>{window.rideAgain=()=>show(X);show(X);})
    .catch(()=>{$('rd').innerHTML='<div class="card"><p class="sub">Could not load this ride\'s history. Try again in a minute.</p></div>';});
  function show([D,DP]){
    const R=D.rides[name],QF=w=>w.d===D.week[0].d?R.qfh:R.qfn||R.qfh; /* the hourly queue forecast behind day w */
    document.title=name+' queue times today · '+D.label;
    {const add=(t,a)=>{const e=document.createElement(t);for(const k in a)e.setAttribute(k,a[k]);document.head.append(e);}; /* for search engines */
     if(R){add('link',{rel:'canonical',href:'SITE_ADDRESS/ride.html?'+new URLSearchParams({p:slug,r:name})});
       add('meta',{name:'description',content:`${name} at ${D.label}: queue time now, the best time to ride today, and how often the ride is running.`});}
     else add('meta',{name:'robots',content:'noindex'});}
    $('rd-title').textContent=name;
    $('rd-sub').innerHTML=`<a href="parks/${slug}.html" style="color:#fff;text-decoration:underline">${D.label}</a>`+(R&&R.land?' · '+R.land:'')+(R?' · '+R.kind[0].toUpperCase()+R.kind.slice(1):'');
    $('rd-back').href='parks/'+slug+'.html';$('rd-home').href='day.html?p='+encodeURIComponent(slug);
    if(R&&R.photo){const P=R.photo;$('rd-photo').innerHTML=`<figure class="rd-ph"><img src="photos/${P.f}" alt="${name}" loading="lazy">`+
      `<figcaption>Photo: ${(P.by&&!/^unknown/i.test(P.by))?P.by.replace(/</g,'&lt;'):'author named on the file page'} · <a href="${P.page}" target="_blank" rel="noopener">${P.lic}</a>, via Wikimedia Commons</figcaption></figure>`;}
    if(!R){$('rd').innerHTML='<div class="card"><p class="sub">We have no records for this ride yet.</p></div>';return;}
    const RA=R?R.ravg:0;const LV=w=>!w?'quiet':!RA||RA<10?(w<15?'quiet':w<25?'moderate':w<40?'busy':'vbusy'):w/RA<=0.25?'quiet':w/RA<=0.5?'moderate':w/RA<=0.75?'busy':'vbusy', AV=p=>p>=95?'quiet':p>=85?'moderate':p>=70?'busy':'vbusy';
    /* periods are counted back from the attraction's own today, not from the last day with readings */
    const PT=new Date().toLocaleDateString('en-CA',{timeZone:D.tz||undefined});
    const iso=d=>d.toISOString().slice(0,10), last=D.days[D.days.length-1]>PT?D.days[D.days.length-1]:PT, T=new Date(last+'T12:00:00');
    const add=(n)=>{const x=new Date(T);x.setDate(x.getDate()+n);return iso(x);};
    const dow=(T.getDay()+6)%7, m0=last.slice(0,8)+'01';
    const lm=new Date(T.getFullYear(),T.getMonth()-1,1,12), lmS=iso(lm).slice(0,8)+'01', lmE=iso(new Date(T.getFullYear(),T.getMonth(),0,12));
    const P=[['today','Today',last,last],['yday','Yesterday',add(-1),add(-1)],['week','This week',add(-dow),last],
      ['month','This month',m0,last],['lmonth','Last month',lmS,lmE],['3m','Last 3 months',add(-91),last],['year','Last 12 months',add(-364),last]];
    const days=Object.keys(R.days).sort();
    function stats(a,b){const ds=days.filter(d=>d>=a&&d<=b);let wsum=0,wmin=0,peak=0,open=0,poss=0,down=0,ran=0,shut=0,plan=0;
      for(const d of ds){const [avg,mx,o,p,dn,st]=R.days[d];if(st==='planned'){plan++;continue;}
        if(st==='shut')shut++;else ran++;open+=o;poss+=p;down+=dn;peak=Math.max(peak,mx);if(avg>0){wsum+=avg*o;wmin+=o;}}
      return {ds,avg:wmin?wsum/wmin:0,peak,av:poss?Math.min(100,100*open/poss):null,down,ran,shut,plan};}
    /* only offer periods that add days we haven't already covered */
    let seen=new Set();const shown=[];
    for(const p of P){const s=stats(p[2],p[3]);if(!s.ds.length)continue;const fresh=s.ds.some(d=>!seen.has(d));
      if(!fresh&&!['today','yday'].includes(p[0]))continue;s.ds.forEach(d=>seen.add(d));shown.push([...p,s]);}
    const now=R.now;
    let nowTxt='No reading today';
    const wT=(D.week||[]).find(x=>x.d===PT),wait=!!(D.oh&&Date.now()>=D.oh[0]&&Date.now()<D.oh[1]),stale=now&&(wait||now.day!==PT); /* wait: open, but the first report hasn't come through (Daz, 22 Dec) */
    if(wait&&!(now&&now.state==='scheduled'))nowTxt='No data yet';
    else if(stale){nowTxt=wT&&wT.s==='open'?'No live data':'Closed today';}
    else if(now){nowTxt=now.state==='open'?(now.wait?now.wait+' min':'Walk on'):({down:'Temporary delay',allday:'Not opened today',scheduled:'Planned closure',notyet:'Not open yet',done:'Closed for the day'}[now.state]||'Closed');}
    const tile=(ic,k,v,sub,cls='',id='')=>`<div class="tile"${id?` id="${id}" role="button" tabindex="0"`:''}><div class="k">${ic} ${k}</div><div class="v ${cls}">${v}</div><div class="s">${sub}</div></div>`;
    const t0=shown.length?shown[0][4]:{avg:0,peak:0,av:null,down:0,ran:0,shut:0,plan:0};if(!shown.length)shown.push(['today','Today',PT,PT,t0]);
    const fcCard=()=>{if(!D.week||!D.week.length)return '';
      if(R.afc==null)return `<section class="card"><h2>Availability forecast, next 30 days</h2><div class="sub">${name} hasn't run on the attraction's recent open days (a seasonal or planned closure), so there's no forecast until it reopens.</div></section>`;
      /* next 30 days: the attraction's advertised hours decide which days count, and how many hours the ride should run */
      const hc=v=>v>=97?'quiet':v>=92?'moderate':v>=85?'busy':'vbusy',p=Math.round(R.afc);
      const hm=h=>{const m=Math.round(h*60);return Math.floor(m/60)+'h'+(m%60?String(m%60).padStart(2,'0'):'');};
      const first=new Date(D.week[0].d+'T12:00:00'),pad=(first.getDay()+6)%7;
      let cells='<div class="mfc-h">Mon</div><div class="mfc-h">Tue</div><div class="mfc-h">Wed</div><div class="mfc-h">Thu</div><div class="mfc-h">Fri</div><div class="mfc-h">Sat</div><div class="mfc-h">Sun</div>'+'<div></div>'.repeat(pad);
      let tot=0,run=0,openDays=0;
      D.week.forEach((w,i)=>{const dt=new Date(w.d+'T12:00:00'),lbl=dt.getDate()+(dt.getDate()===1||i===0?' '+dt.toLocaleDateString('en-GB',{month:'short'}):'');
        if(w.s==='open'){openDays++;const exp=w.h?w.h*R.afc/100:null;if(w.h){tot+=w.h;run+=exp;}
          cells+=`<div class="mfc mfc-go fc-p bd-${hc(R.afc)}" data-i="${i}" role="button" tabindex="0" title="${dt.toLocaleDateString('en-GB',{weekday:'long',day:'numeric',month:'long'})}: expected running ${p}%${w.h?` · about ${hm(exp)} of ${hm(w.h)} open`:''}"><b>${lbl}</b><span>${p}%</span>${w.h?`<small>${hm(exp)}/${hm(w.h)}</small>`:''}</div>`;}
        else cells+=`<div class="mfc bg-none" title="${w.s==='closed'?'Attraction closed':'Hours not announced yet'}"><b>${lbl}</b><span>${w.s==='closed'?'Closed':'TBC'}</span></div>`;});
      const recent=t0&&t0.av!=null?` Its actual availability ${shown[0][1].toLowerCase()} was <b>${Math.round(t0.av)}%</b>.`:'';
      const sum=tot?` Over the ${openDays} open day${openDays>1?'s':''} with published hours that's about <b>${Math.round(run)} of ${Math.round(tot)} hours</b>.`:'';
      return `<section class="card"><h2>Availability forecast, next 30 days</h2><div class="sub">We expect ${name} to be running <b>${p}%</b> of the attraction's opening hours, from how it has behaved recently (recent days count most, planned closures excluded).${sum}${recent} Days the attraction is closed, or hasn't announced hours yet, are greyed out.</div>`+
        `<div class="mfcw">${cells}</div><div class="sub mfc-tip">Pick a day to see it hour by hour.</div><div id="mfc-day"></div><p class="an-short">💜 Here to help you plan, not to criticise. Parks want every ride running, and most pauses come down to weather or safety checks.</p></section>`;};
    /* Best time to ride: this ride's slot in one route round the whole attraction (assets/dayplan.js, route()), so no two rides
       share a time and there's time to walk between them. The 5 most popular have their day plan times. A ride that isn't in the
       route shows its usual quietest hour instead, and says so. */
    const p2=n=>String(n).padStart(2,'0'),hm=t=>p2(Math.floor(t/60)%24)+':'+p2(Math.round(t%60)),mins=x=>+x.slice(0,2)*60+ +x.slice(3,5);
    const [nH,nM]=new Date().toLocaleTimeString('en-GB',{timeZone:D.tz||undefined,hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).split(':').map(Number);
    const over=DP&&DP.rides&&(DP.day<PT||DP.day===PT&&nH*60+nM>=DP.c); // closed since the data was made
    const PR=DP&&DP.rides&&!over?DayPlan.route(DP,{here:window.QTGeo&&QTGeo.cached?QTGeo.cached(3*3600000):null}):null;
    const slotI=PR?PR.all.findIndex(x=>x.r.n===name):-1,slot=slotI<0?null:PR.all[slotI],DR=PR&&PR.rides.find(r=>r.n===name);
    /* the forecast hour by hour for one day, and its quietest hour still to come */
    const hoursFor=w=>{let F=null,a,z,shut=h=>(R.afh||{})[p2(h%24)]<80;const td=w.d===PT;
      if(DR&&w.d===DP.day){F=h=>DR.h[h];a=DP.o;z=DP.c;shut=h=>DR.x.includes(h);}
      else if(QF(w)&&R.afc!=null){const Q=QF(w),ks=Object.keys(Q).map(Number).sort((x,y)=>x-y);if(!ks.length)return null;
        F=h=>{const v=Q[p2(h%24)];return v==null?null:v*(w.f||1);};a=ks[0]*60;z=ks[ks.length-1]*60+60;if(w.oc&&w.oc[0]){a=mins(w.oc[0]);z=mins(w.oc[1]);if(z<=a)z+=1440;}}
      else return null;
      const H=[];for(let h=Math.floor(a/60);h*60<z;h++){const v=F(h),s=Math.max(a,h*60),past=td&&(h<nH||h===nH&&nM>=30);
        H.push({h,s,e:Math.min(z,h*60+60),v:v==null?null:v,past,ok:v!=null&&!past&&s<z-30&&!shut(h)});}
      const L=H.filter(x=>x.ok).sort((x,y)=>R5(x.v)-R5(y.v)||x.v-y.v||x.h-y.h),K=H.filter(x=>x.v!=null&&!x.past);
      return {w,td,a,z,H,quiet:L[0]||null,peak:K.length?K.reduce((m,x)=>x.v>m.v?x:m):null};};
    const BD=(()=>{for(const w of D.week||[]){if(w.d<PT||w.s!=='open'||slot&&w.d!==DP.day)continue;const r=hoursFor(w);if(r&&(slot||r.quiet))return r;}
      return slot?hoursFor({d:DP.day}):null;})();
    const tToday=slot?DP.day===PT:BD&&BD.td;
    const best=!BD?null:!tToday?{later:slot?hm(slot.at):null,d:BD.w.d}:slot?{h:hm(slot.at),w:slot.wait}:{h:hm(BD.quiet.s),w:R5(BD.quiet.v),q:1};
    const wd=d=>new Date(d+'T12:00:00').toLocaleDateString('en-GB',{weekday:'long',day:'numeric',month:'long'});
    const bestCard=()=>{const E=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
      if(!BD)return `<section class="card" id="rd-best"><h2>🕒 Best time to ride</h2><p class="sub">${R.afc==null?`${E(name)} hasn't run on the attraction's recent open days, so there's no best time until it reopens.`:'There isn\'t enough queue history, or no opening day has been announced yet, so we can\'t pick a best time.'}</p>${heat()}<p class="rd-note">${HeatMap.key()}</p></section>`;
      const r=BD,Q=r.quiet,qv=v=>R5(v)?`about ${R5(v)} min`:'little or no queue';
      const plan=`<a href="day.html?p=${slug}">daily plan</a> for the whole attraction`,late=r.td&&now&&!stale&&{down:'It has a temporary delay right now, so check it has reopened. ',allday:'It hasn\'t opened so far today, so check before you go. '}[now.state]||'';
      /* kept clean and simple (Daz, 22 Dec): one short line under the time, the rest in the fold at the bottom */
      let head,body,brief,low=0;const bz=m=>r.peak&&r.peak.v>=m+5?`Busiest around ${hm(r.peak.s)}, about ${R5(r.peak.v)} min`:'';
      if(slot){const p=PR.all[slotI-1],n=PR.all[slotI+1],isTop=PR.top.some(x=>x.r.n===name);
        head=`<b>${hm(slot.at)}</b><span>${slot.wait?`expect to queue about ${slot.wait} min`:'expect to walk on'}, and be off by ${hm(slot.rideEnd)}</span>`;
        brief=[`🚶 ${slot.walk} min walk`,bz(slot.wait)].filter(Boolean).join(' · ');
        body=`🚶 ${slot.walk} min from ${p?`${E(p.r.n)} (off by ${hm(p.rideEnd)})`:PR.me?'where you are':'the entrance'}${n?`. Next: ${E(n.r.n)} at <b>${hm(n.at)}</b>, ${n.walk} min away`:''}.`+
          (Q&&Q.v<=slot.wait-6?` Its shortest queue on its own is around ${hm(Q.s)} (${qv(Q.v)}), but this time fits a route with every ride at a different time.`:'');
        body+=isTop?` This is also its time in your ${plan}.`:'';}
      else{const goFirst=Prof.list(slug,'fav').length?'your starred rides and the most popular':'the most popular',why=!PR?'':Prof.has(slug,'no',name)?'You\'ve excluded it from your plan, so it has no time in today\'s route. Tap ✕ again to put it back. ':PR.skip(name)?'You\'ve ticked it as ridden, so it has no time in today\'s route. Tap ✓ again to put it back. ':!DR?'It isn\'t part of the timed route round the rides. ':PR.now!=null?`It isn't in the timed route, because there isn't room for every ride in the time left today and ${goFirst} go first. `:
          `It isn't in the timed route, because there isn't room for every ride in one day and ${goFirst} go first. `;
        head=r.peak&&r.peak.v<5?'<b>Any time</b><span>little or no queue is expected</span>':`<b>${hm(Q.s)}–${hm(Math.min(Q.e,r.z-30))}</b><span>${R5(Q.v)?`expect to queue ${qv(Q.v)}`:'expect to walk on'}</span>`;low=!(r.peak&&r.peak.v<5);
        const own=/^You've/.test(why);body=own?'':why;brief=(own?why:'')+bz(Q.v);}
      const key='Queues are to the nearest 5 minutes. Green is a short queue for this ride and red is close to its longest.',fold=t=>`<details class="dpl-how"><summary>How this is worked out</summary><p class="sub dpl-f">${[body,t].filter(Boolean).join(' ')}</p></details>`,line=late+brief?`<p class="sub">${late}${brief}</p>`:'';
      /* one heat map per day: what happened, the forecast, the best time, then the days before (Daz, 22 Dec). Once the attraction has
         closed, the next open day comes first with today under it. A ride with no hours in the plan keeps the plain bar further down. */
      const one=r.td?TS:DR&&DP.day===r.w.d&&DR,past=one?heatRows().filter(x=>x.s.day<r.w.d).slice(0,r.td?1:2).map(dayRows):[];
      const dt=`<div class="sub">${wd(r.w.d)} · ${(one?DP.est:DP&&DP.est||!(r.w.oc&&r.w.oc[0]))?'usually running':'open'} ${hm(r.a)}–${hm(r.z)}</div>`; /* the date goes under the time when the heading leads into it */
      const bestH=Q&&r.peak&&r.peak.v>=5?p2(Q.h%24):null;
      if(one)return `<section class="card" id="rd-best" data-route="${slot?1:0}"><div class="rb-h"><h2${low?' class="rb-low"':''}>🕒 ${low?'Queue expected to be lower at:':(slot?'Best':'Quietest')+' time to ride'+(r.td?' today':'')}</h2>${Marks.row(slug,name)}</div>${low?'':dt}`+
        `<div class="rb-v">${head}</div>${low?dt:''}${line}${DayPlan.rideStrips(one,DP,nH*60+nM,slot?slot.at:Q&&!(r.peak&&r.peak.v<5)?Q.s:null,past,r.td?'Today':dayName(r.w.d))}`+
        `<p class="rd-note">${HeatMap.key({best:1})}</p>${fold(key)}</section>`;
      return `<section class="card" id="rd-best" data-route="${slot?1:0}"><div class="rb-h"><h2${low?' class="rb-low"':''}>🕒 ${low?'Queue expected to be lower at:':(slot?'Best':'Quietest')+' time to ride'+(r.td?' today':'')}</h2>${Marks.row(slug,name)}</div>${low?'':dt}`+
        `<div class="rb-v">${head}</div>${low?dt:''}${line}`+
        `${heatRows().some(x=>x.s.day===r.w.d)?'':`<h3 class="hx-d">${r.td?'Today':dayName(r.w.d)}</h3>`+HeatMap.map({h:r.H.map(x=>p2(x.h%24)),name,ra:R.ravg,fq:r.H.map(x=>x.v),best:bestH,...(R.afh?{fa:r.H.map(x=>R.afh[p2(x.h%24)])}:{})})}`+
        `${heat(r.w.d,bestH)}<p class="rd-note">${HeatMap.key({best:bestH})}</p>${fold(key)}</section>`;};
    /* this ride's actual queues, hour by hour: one row a day (Daz, 22 Dec: moved here from the attraction page) */
    const TS=DP&&DP.day===PT&&(DP.rides||[]).find(r=>r.n===name); /* today's hours for this ride, for the accuracy scores (Daz, 22 Dec) */
    const heatRows=()=>[R.s0,R.s1].filter(s=>s&&s.pts&&s.pts.some(p=>p[1]!=null)).map(s=>{
        /* hours after midnight belong to the evening before, so they go at the end of the row */
        const H={},key=t=>{const h=+t.slice(0,2);return h<5?h+24:h;};s.pts.forEach(p=>(H[key(p[0])]=H[key(p[0])]||[]).push(p[1]));
        const ran=Object.keys(H).map(Number).filter(h=>H[h].some(v=>v!=null));
        return {s,H,first:Math.min(...ran),last:Math.max(...ran)};});
    const dayName=d=>d===PT?'Today':d===add(-1)?'Yesterday':d===add(1)?'Tomorrow':new Date(d+'T12:00:00').toLocaleDateString('en-GB',{weekday:'short',day:'numeric'});
    /* one recorded day in the standard heat map: average queue and % running in each hour, with what we had forecast that morning */
    const dayRows=x=>{const P={l:dayName(x.s.day),q:{},v:{}},on=F=>{if(!F)return null;const o={};for(const k in F)o[+k<5?+k+24:+k]=F[k];return o;};
      for(const h in x.H){const v=x.H[h].filter(y=>y!=null);P.v[h]=Math.round(100*v.length/x.H[h].length);if(v.length)P.q[h]=v.reduce((a,b)=>a+b,0)/v.length;}
      P.fq=on(x.s.fm||x.s.fc);P.fv=on(x.s.afh);return P;};
    const heat=(bd,best)=>heatRows().map(x=>{const P=dayRows(x),oc=((D.week||[]).find(w=>w.d===x.s.day)||{}).oc,ks=[...Object.keys(P.v),...Object.keys(P.fq||{})].map(Number),
        a=oc&&oc[0]?+oc[0].slice(0,2):x.first,z=oc&&oc[1]?(e=>e<=a?e+24:e)(+oc[1].slice(0,2)+(oc[1].slice(3)==='00'?0:1))-1:Math.max(x.last,...Object.keys(P.fq||{}).map(Number)),H=[...new Set(ks)].filter(h=>h>=a&&h<=z).sort((p,q)=>p-q),L=F=>H.map(h=>F[h]);
      return H.length?`<h3 class="hx-d">${P.l}</h3>`+HeatMap.map({h:H.map(h=>p2(h%24)),name,day:P.l,ra:R.ravg,best:x.s.day===bd?best:null,q:L(P.q),a:L(P.v),...(P.fq?{fq:L(P.fq)}:{}),...(P.fv?{fa:L(P.fv)}:{})}):'';}).join('')+(TS?DayPlan.scores(TS,nH*60+nM):'');
    $('rd').innerHTML=`<section class="card"><div class="tiles rd-grid">
      ${tile('⏱️','Right now',nowTxt,(wait?'open now, waiting for the first queue report':stale?(wT&&wT.s==='open'?'advertised open today, but the feeds show nothing running yet. ':'')+'Last reading '+new Date(now.day+'T12:00:00').toLocaleDateString('en-GB',{weekday:'short',day:'numeric',month:'short'})+' at '+now.at:now?'as of '+now.at+' local time':'')+'<span class="acc2">🎯 Queue forecast accuracy '+(R.qacc?`<b class="tx-${R.qacc[0]>=80?'quiet':R.qacc[0]>=65?'moderate':R.qacc[0]>=50?'busy':'vbusy'}">${R.qacc[0]}%</b> over ${R.qacc[1]} day${R.qacc[1]>1?'s':''}`:'needs a few days of history')+'</span>',now&&now.state==='open'&&!stale?'tx-'+LV(now.wait):'','rd-nowtile')}
      ${tile('🕒',best&&best.q?'Quietest time left today':'Best time to ride today',best?best.h||'Not today':'–',!best?'needs a few days of history, or no open day is announced':best.h?(best.q?'usual':'expected')+` queue about <b>${best.w} min</b>`:`next: ${new Date(best.d+'T12:00:00').toLocaleDateString('en-GB',{weekday:'short',day:'numeric',month:'short'})}${best.later?' at <b>'+best.later+'</b>':''}`,best&&best.h?'tx-quiet':'')}
      ${tile('📊','Average wait',t0.avg?Math.round(t0.avg)+' min':'–',shown[0][1].toLowerCase()+' while running'+'<span class="acc2">🔥 Peak wait <b>'+(t0.peak?t0.peak+' min':'–')+'</b></span>')}
      ${tile('✅','Availability',t0.av==null?'–':Math.round(t0.av)+'%',(t0.plan&&!t0.ran&&!t0.shut?'planned closure':'of the time it should have run')+'<span class="acc2">🎯 Forecast accuracy '+(R.aacc?`<b class="tx-${R.aacc[0]>=90?'quiet':R.aacc[0]>=80?'moderate':R.aacc[0]>=70?'busy':'vbusy'}">${R.aacc[0]}%</b> over ${R.aacc[1]} day${R.aacc[1]>1?'s':''}`:'needs a few days of history')+'</span>',t0.av==null?'':'tx-'+AV(t0.av),'rd-avtile')}
      ${tile('🔧','Temporary delay',t0.down+' min',shown[0][1].toLowerCase(),'','rd-dltile')}
      ${R.pop?tile('👥','Popularity','#'+R.pop[1]+' <span style="font-size:14px;font-weight:600;color:var(--mute)">of '+R.pop[2]+'</span>','score '+R.pop[0]+'/100 over '+R.pop[3]+' day'+(R.pop[3]>1?'s':''),'','rd-poptile'):''}
    </div></section>${bestCard()}
    <section class="card"><h2>Queues and availability through the day</h2><div class="sub" id="rd-daysub"></div>
      <div class="chips rd-periods" id="rd-daychips"></div><div class="chart" style="height:260px"><canvas id="rd-day"></canvas></div><div class="lleg" id="rd-leg"></div><p class="an-short">💜 Here to help you plan, not to criticise. Parks want every ride running, and most pauses come down to weather or safety checks.</p></section>${fcCard()}
    <section class="card"><h2>By period</h2><div class="sub">Availability is the share of opening hours the ride was actually running. Planned closures excluded. Click a period to see it day by day.</div>
      <div class="tablewrap"><table class="rd-tbl"><thead><tr><th>Period</th><th class="n">Avg wait</th><th class="n">Peak</th><th class="n">Availability</th><th class="n">Temporary delay</th><th class="n">Days ran</th><th class="n">Shut all day</th><th class="n">Planned closure</th></tr></thead><tbody id="rd-rows"></tbody></table></div>
      <div id="rd-trend" style="display:none"><h3 style="margin:18px 0 6px">Day by day</h3><div class="chart" style="height:240px"><canvas id="rd-days"></canvas></div></div></section>`;
    $('rd-rows').innerHTML=shown.map((p,i)=>{const s=p[4];return `<tr data-i="${i}"${i===0?' class="on"':''}><td>${p[1]}</td>`+
      `<td class="n">${s.avg?`<span class="chip lv-${LV(s.avg)}">${Math.round(s.avg)} min</span>`:'–'}</td><td class="n">${s.peak?s.peak+' min':'–'}</td>`+
      `<td class="n">${s.av==null?'–':`<span class="chip lv-${AV(s.av)}">${Math.round(s.av)}%</span>`}</td><td class="n">${s.down} min</td>`+
      `<td class="n">${s.ran}</td><td class="n">${s.shut||''}</td><td class="n">${s.plan||''}</td></tr>`;}).join('');
    /* through-the-day chart: today and yesterday */
    const acc=hex(c('--accent')),grey=c('--mute');
    function lineLegend(sets){return sets.map(s=>`<span><svg width="26" height="10" aria-hidden="true"><line x1="1" y1="5" x2="25" y2="5" stroke="${s.borderColor}" stroke-width="3" stroke-linecap="round"${s.borderDash?` stroke-dasharray="${s.borderDash.join(' ')}"`:''}/></svg>${s.label}</span>`).join('');}
    const pToday=new Date().toLocaleDateString('en-CA',{timeZone:D.tz||undefined}),dLab=d=>d===pToday?'Today':new Date(d+'T12:00:00').toLocaleDateString('en-GB',{weekday:'short',day:'numeric',month:'short'});
    const dayOpts=[];if(R.s0)dayOpts.push([dLab(R.s0.day),R.s0]);if(R.s1)dayOpts.push([dLab(R.s1.day),R.s1]);
    let dchart=null;
    function drawDay(i){const o=dayOpts[i];if(!o)return;$('rd-daysub').textContent='How long the queue for '+name+' at '+D.label+' was (left axis) and how much of each hour it was running (right axis) on '+new Date(o[1].day+'T12:00:00').toLocaleDateString('en-GB',{weekday:'long',day:'numeric',month:'long'})+'.';
      document.querySelectorAll('#rd-daychips button').forEach((b,j)=>b.classList.toggle('on',j===i));
      if(dchart)dchart.destroy();
      /* forecast for the day (made from earlier days): one value per hour, drawn as a dashed line, carried on past the latest reading */
      const fc=o[1].fc||null,pts=holes(o[1].pts),labs=pts.map(p=>p[0]);
      if(!labs.length&&fc)Object.keys(fc).sort().forEach(h=>labs.push(String(h).padStart(2,'0')+':00'));
      if(fc&&labs.length){const lastH=+labs[labs.length-1].slice(0,2);Object.keys(fc).map(Number).filter(h=>h>lastH).sort((a,b)=>a-b).forEach(h=>labs.push(String(h).padStart(2,'0')+':00'));}
      const act=labs.map((t,i)=>i<pts.length&&pts[i][1]!==undefined?pts[i][1]:null);
      const sets=[{label:'Queue (actual)',data:act,
        borderColor:acc,borderWidth:3,fill:true,spanGaps:false,backgroundColor:ctx=>ctx.chart.chartArea?fade(ctx.chart.ctx,ctx.chart.chartArea,acc):'transparent',pointRadius:0,pointHoverRadius:5,tension:.3}];
      const nf=(F,t,r5=R5)=>{if(!F)return null;const h=t.slice(0,2);if(F[h]!=null)return r5(F[h]);const ks=Object.keys(F);if(!ks.length)return null;let b=ks[0];ks.forEach(k=>{if(Math.abs(+k-+h)<Math.abs(+b-+h))b=k;});return r5(F[b]);};
      if(fc)sets.push({label:'Queue (forecast)',data:labs.map(t=>nf(fc,t)),borderColor:acc,borderDash:[6,4],borderWidth:2.5,
        fill:false,spanGaps:true,pointRadius:0,pointHoverRadius:4,tension:.3});
      /* availability through the day: actual (share of readings it was running, hour by hour) while there is data, then the forecast */
      const ah={};pts.forEach(p=>{if(p[1]===undefined)return;const h=p[0].slice(0,2);(ah[h]=ah[h]||[0,0])[0]++;if(p[1]!=null)ah[h][1]++;});
      const n=pts.length,AF=o[1].afh||R.afh||{},base=R.afc;
      const avA=labs.map((t,i)=>i<n&&ah[t.slice(0,2)]?Math.round(100*ah[t.slice(0,2)][1]/ah[t.slice(0,2)][0]):null);
      const isToday=o[1].day===pToday;
      const hasF=o[1].afh||(isToday&&base!=null);const avF=hasF?labs.map(t=>AF[t.slice(0,2)]!=null?Math.round(AF[t.slice(0,2)]):(isToday&&base!=null?Math.round(base):null)):null;
      const avc=c('--accent2');
      sets.push({label:'Availability (actual)',data:avA,borderColor:avc,backgroundColor:avc,borderWidth:2,pointRadius:0,pointHoverRadius:4,tension:.2,yAxisID:'y2',spanGaps:false,stepped:'middle'});
      if(avF&&avF.some(v=>v!=null))sets.push({label:'Availability (forecast)',data:avF,borderColor:avc,backgroundColor:avc,borderDash:[3,4],borderWidth:2,pointRadius:0,pointHoverRadius:4,yAxisID:'y2',spanGaps:true,stepped:'middle'});
      if(o[1].nodata)$('rd-daysub').textContent+=' No readings yet today: the attraction hasn\'t opened yet, or the feeds show nothing running so far.';
      $('rd-daysub').textContent+=fc?' Dashed lines are our forecast for the whole day, so you can see how close it was.'+(o[1].fm?' The hours still to come are adjusted to today\'s queues so far.':''):' Forecast lines appear once there are earlier days to learn from.';
      const accTxt=(()=>{let qa=0,qt=0,ae=0,an=0;act.forEach((v,i)=>{const f=nf(o[1].fm||fc,labs[i],x=>x);if(v!=null&&f!=null){qa+=Math.abs(f-v);qt+=v;}});
        avA.forEach((v,i)=>{if(v!=null&&avF&&avF[i]!=null){ae+=Math.abs(avF[i]-v);an++;}});
        const p=[];if(qt>0)p.push('queue '+Math.max(0,Math.round(100*(1-qa/qt)))+'%');if(an)p.push('availability '+Math.max(0,Math.round(100-ae/an))+'%');return p.length?' Forecast accuracy this day: '+p.join(', ')+'.':'';})();
      if(!(TS&&o[1].day===PT))$('rd-daysub').textContent+=accTxt; /* today's score is under the heat map */
      $('rd-leg').innerHTML=lineLegend(sets);
      dchart=new Chart($('rd-day'),{type:'line',data:{labels:labs,datasets:sets},
        options:{maintainAspectRatio:false,interaction:{mode:'index',intersect:false},plugins:{legend:{display:false},
          tooltip:{callbacks:{label:x=>{const av=x.dataset.yAxisID==='y2';return x.dataset.label+': '+(x.raw==null?(x.datasetIndex?'–':'not running'):x.raw+(av?'%':' min'));}}}},
          scales:{x:{ticks:{maxTicksLimit:12},grid:{display:false}},y:{beginAtZero:true,title:{display:true,text:'minutes'},grid:{color:c('--line')},border:{display:false}},
            y2:{position:'right',min:0,max:100,title:{display:true,text:'availability %'},grid:{display:false},border:{display:false}}}}});}
    {const g=document.querySelector('.rd-grid');if(g)g.style.setProperty('--nt',g.children.length);}  /* one row of tiles on wide screens */
    /* Temporary delay tile: tap for minutes lost to delays in each hour, actual against forecast. Readings are every 15 minutes;
       a gap between the first and last time it ran counts as a delay. The forecast is the hours it isn't expected to run. */
    let dchart2=null;
    function delayCard(){const o=dayOpts[0];if(!o||!o[1].pts.length)return;const d=o[1],P=d.pts;
      const f=P.findIndex(p=>p[1]!=null);let l=-1;P.forEach((p,i)=>{if(p[1]!=null)l=i;});
      const by={};P.forEach((p,i)=>{const h=p[0].slice(0,2);const b=by[h]=by[h]||{n:0,down:0};b.n++;if(f>=0&&i>f&&i<l&&p[1]==null)b.down++;});
      const F=d.afh||(d.day===pToday?R.afh:null)||{};const hs=[...new Set([...Object.keys(by),...Object.keys(F)])].sort();
      const labs=hs.map(h=>h+':00'),act=hs.map(h=>by[h]?Math.round(60*by[h].down/by[h].n):null);
      const fc=hs.map(h=>F[h]!=null?Math.round(60*(100-F[h])/100):(R.afc!=null&&d.day===pToday?Math.round(60*(100-R.afc)/100):null));
      const dc=c('--vbusy'),sets=[{type:'bar',label:'Delay (actual)',data:act,backgroundColor:dc,borderRadius:4,order:2},
        {type:'line',label:'Delay (forecast)',data:fc,borderColor:c('--accent'),borderDash:[5,4],borderWidth:2.5,pointRadius:2,pointBackgroundColor:c('--accent'),spanGaps:true,order:1}];
      const tot=act.reduce((a,v)=>a+(v||0),0),ftot=fc.reduce((a,v,i)=>a+(v!=null&&act[i]!=null?v:0),0);
      const leg=`<div class="lleg"><span><i style="display:inline-block;width:14px;height:10px;border-radius:2px;background:${dc};margin-right:5px"></i>Delay (actual)</span>${lineLegend([sets[1]])}</div>`;
      openSheet(`<div class="fcday"><h3>${name} at ${D.label}: temporary delays hour by hour</h3><div class="sub">${o[0]}: minutes in each hour it wasn't running after it had opened (bars), against the minutes we expected it to be down (dashed line). `+
        `About <b>${tot} min</b> in total${ftot?`, against <b>${ftot} min</b> forecast for the same hours`:''}. Closing for the day doesn't count.</div>`+
        `<div class="chart" style="height:230px"><canvas></canvas></div>${leg}<p class="an-short">💜 Here to help you plan, not to criticise. Parks want every ride running, and most pauses come down to weather or safety checks.</p></div>`,'wide');
      const box=document.querySelector('.msheet');if(dchart2)dchart2.destroy();
      dchart2=new Chart(box.querySelector('canvas'),{data:{labels:labs,datasets:sets},options:{maintainAspectRatio:false,interaction:{mode:'index',intersect:false},
        plugins:{legend:{display:false},tooltip:{callbacks:{label:x=>x.dataset.label+': '+(x.raw==null?'–':x.raw+' min')}}},
        scales:{x:{grid:{display:false},ticks:{maxTicksLimit:12}},y:{min:0,suggestedMax:15,title:{display:true,text:'minutes down'},grid:{color:c('--line')},border:{display:false}}}}});}
    {const dt=$('rd-dltile');if(dt&&dayOpts.length){dt.classList.add('tapme');dt.addEventListener('click',e=>{e.stopPropagation();delayCard();});
      dt.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();delayCard();}});}}
    /* Popularity tile: tap for every ride at the attraction, most popular first */
    function popCard(){const L=Object.entries(D.rides).filter(([n,x])=>x.pop).sort((a,b)=>a[1].pop[1]-b[1].pop[1]);if(!L.length)return;
      const rows=L.map(([n,x])=>`<li class="${n===name?'me':''}"><span class="pr-r">${x.pop[1]}</span><a href="ride.html?p=${encodeURIComponent(slug)}&r=${encodeURIComponent(n)}">${n}</a>`+
        `<span class="pr-b"><i style="width:${Math.max(3,x.pop[0])}%"></i></span><b>${x.pop[0]}</b></li>`).join('');
      openSheet(`<div class="fcday"><h3>Most popular rides at ${D.label}</h3><div class="sub">${D.popnote} ${name} is highlighted.</div><ol class="poprank">${rows}</ol></div>`,'wide');
      const me=document.querySelector('.msheet .poprank li.me');if(me){const sh=document.querySelector('.msheet');sh.scrollTop=Math.max(0,me.offsetTop-sh.clientHeight/2);}}
    {const pt=$('rd-poptile');if(pt){pt.classList.add('tapme','tapme-list');pt.addEventListener('click',e=>{e.stopPropagation();popCard();});
      pt.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();popCard();}});}}
    /* Availability tile: tap for today's hour by hour, actual against forecast, in a pop-up card */
    let achart=null;
    function availCard(){const o=dayOpts[0];if(!o||!o[1].pts.length)return;const d=o[1];
      const by={};d.pts.forEach(p=>{const h=p[0].slice(0,2);const b=by[h]=by[h]||{n:0,run:0};b.n++;if(p[1]!=null)b.run++;});
      const F=d.afh||(d.day===pToday?R.afh:null)||{};const hs=[...new Set([...Object.keys(by),...Object.keys(F)])].sort();
      const labs=hs.map(h=>h+':00');const act=hs.map(h=>by[h]?Math.round(100*by[h].run/by[h].n):null);
      const fc=hs.map(h=>F[h]!=null?Math.round(F[h]):(R.afc!=null&&d.day===pToday?Math.round(R.afc):null));
      const avc=c('--accent2'),sets=[{type:'bar',label:'Availability (actual)',data:act,backgroundColor:act.map(v=>v==null?'transparent':c('--'+AV(v))),borderRadius:4,order:2},
        {type:'line',label:'Availability (forecast)',data:fc,borderColor:avc,borderDash:[3,4],borderWidth:2.5,pointRadius:2,pointBackgroundColor:avc,stepped:'middle',spanGaps:true,order:1}];
      const ok=act.filter(v=>v!=null),avg=ok.length?Math.round(ok.reduce((a,b)=>a+b,0)/ok.length):null;
      const fk=fc.filter((v,i)=>v!=null&&act[i]!=null),fav=fk.length?Math.round(fk.reduce((a,b)=>a+b,0)/fk.length):null;
      const leg=`<div class="lleg"><span><i style="display:inline-block;width:14px;height:10px;border-radius:2px;background:${c('--quiet')};margin-right:5px"></i>Availability (actual, coloured by level)</span>${lineLegend([sets[1]])}</div>`;
      const html=`<div class="fcday"><h3>${name} at ${D.label}: availability hour by hour</h3><div class="sub">${o[0]}: the share of each hour it was running (bars) against our forecast (dashed line).`+
        (avg!=null?` It ran <b>${avg}%</b> of the hours we have readings for${fav!=null?`, against <b>${fav}%</b> forecast`:''}.`:'')+`</div>`+
        `<div class="chart" style="height:230px"><canvas></canvas></div>${leg}<p class="an-short">💜 Here to help you plan, not to criticise. Parks want every ride running, and most pauses come down to weather or safety checks.</p></div>`;
      openSheet(html,'wide');const box=document.querySelector('.msheet');if(achart)achart.destroy();
      achart=new Chart(box.querySelector('canvas'),{data:{labels:labs,datasets:sets},options:{maintainAspectRatio:false,interaction:{mode:'index',intersect:false},
        plugins:{legend:{display:false},tooltip:{callbacks:{label:x=>x.dataset.label+': '+(x.raw==null?'–':x.raw+'%')}}},
        scales:{x:{grid:{display:false},ticks:{maxTicksLimit:12}},y:{min:0,max:100,title:{display:true,text:'availability %'},grid:{color:c('--line')},border:{display:false}}}}});}
    /* Right now tile: today's queue hour by hour, actual (bars) against our forecast (dashed line) */
    let qchart=null;
    function queueCard(){const o=dayOpts[0];if(!o)return;const d=o[1],F=d.fc||{};
      const by={};(d.pts||[]).forEach(p=>{if(p[1]==null)return;const h=p[0].slice(0,2);const b=by[h]=by[h]||[0,0];b[0]+=p[1];b[1]++;});
      const hs=[...new Set([...Object.keys(by),...Object.keys(F)])].sort();if(!hs.length)return;
      const labs=hs.map(h=>h+':00'),act=hs.map(h=>by[h]?R5(by[h][0]/by[h][1]):null),fc=hs.map(h=>F[h]!=null?R5(F[h]):null),M=d.fm||F;
      const sets=[{type:'bar',label:'Queue (actual)',data:act,backgroundColor:act.map(v=>v==null?'transparent':c('--'+LV(v))),borderRadius:4,order:2},
        {type:'line',label:'Queue (forecast)',data:fc,borderColor:acc,borderDash:[6,4],borderWidth:2.5,pointRadius:2,pointBackgroundColor:acc,tension:.3,spanGaps:true,order:1}];
      /* the current position: this hour, at the live queue (or the forecast when there's no live reading) */
      const curH=new Date().toLocaleTimeString('en-GB',{timeZone:D.tz||undefined,hour:'2-digit',hour12:false}).slice(0,2),ci=d.day===pToday?hs.indexOf(curH):-1;
      let nowV=null;if(ci>=0){nowV=now&&!stale&&now.state==='open'?now.wait:(act[ci]!=null?act[ci]:fc[ci]);}
      if(ci>=0&&nowV!=null){const ink=c('--ink')||'#0b1f3a';
        sets[0].borderWidth=hs.map((h,i)=>i===ci?2.5:0);sets[0].borderColor=hs.map(()=>ink);
        sets.push({type:'line',label:'Now ('+(now&&!stale&&now.state==='open'?'live':act[ci]!=null?'this hour so far':'forecast')+')',data:hs.map((h,i)=>i===ci?nowV:null),showLine:false,
          pointRadius:8,pointHoverRadius:9,pointStyle:'circle',pointBackgroundColor:'#fff',pointBorderColor:ink,pointBorderWidth:3,borderColor:ink,order:0});}
      const ok=hs.filter(h=>by[h]).map(h=>by[h][0]/by[h][1]),avg=ok.length?Math.round(ok.reduce((a,b)=>a+b,0)/ok.length):null;
      const fk=hs.filter(h=>by[h]&&M[h]!=null).map(h=>M[h]),fav=fk.length?R5(fk.reduce((a,b)=>a+b,0)/fk.length):null;
      const leg=`<div class="lleg"><span><i style="display:inline-block;width:14px;height:10px;border-radius:2px;background:${c('--quiet')};margin-right:5px"></i>Queue (actual hourly average, coloured by level)</span>${Object.keys(F).length?lineLegend([sets[1]]):''}${sets[2]?`<span><svg width="16" height="14" aria-hidden="true"><circle cx="8" cy="7" r="5" fill="#fff" stroke="${sets[2].borderColor}" stroke-width="2.5"/></svg>${sets[2].label}: ${curH}:00, ${nowV} min</span>`:''}</div>`;
      const html=`<div class="fcday"><h3>${name} at ${D.label}: queue hour by hour</h3><div class="sub">${o[0]}: the average posted queue each hour (bars) against our forecast for the day (dashed line).`+
        (d.nodata?' No readings yet today, so only the forecast is shown.':'')+
        (avg!=null?` Average so far <b>${avg} min</b>${fav!=null?`, against <b>${fav} min</b> forecast for the same hours`:''}.`:'')+(d.fm?' The forecast for the hours still to come is adjusted to today\'s queues so far.':'')+
        (Object.keys(F).length?'':' The forecast appears once there are earlier days to learn from.')+`</div>`+
        `<div class="chart" style="height:230px"><canvas></canvas></div>${leg}</div>`;
      openSheet(html,'wide');const box=document.querySelector('.msheet');if(qchart)qchart.destroy();
      qchart=new Chart(box.querySelector('canvas'),{data:{labels:labs,datasets:sets},options:{maintainAspectRatio:false,interaction:{mode:'index',intersect:false},
        plugins:{legend:{display:false},tooltip:{callbacks:{label:x=>x.dataset.label+': '+(x.raw==null?'–':x.raw+' min')}}},
        scales:{x:{grid:{display:false},ticks:{maxTicksLimit:12}},y:{min:0,title:{display:true,text:'minutes'},grid:{color:c('--line')},border:{display:false}}}}});}
    {const nt=$('rd-nowtile');if(nt&&dayOpts.length){nt.classList.add('tapme','nohint');nt.addEventListener('click',e=>{e.stopPropagation();queueCard();});
      nt.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();queueCard();}});}}
    {const at=$('rd-avtile');if(at&&dayOpts.length){at.classList.add('tapme');at.title='';at.addEventListener('click',e=>{e.stopPropagation();availCard();});
      at.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();availCard();}});}}
    if(dayOpts.length){$('rd-daychips').innerHTML=dayOpts.length>1?dayOpts.map((o,i)=>`<button class="chipbtn" type="button">${o[0]}</button>`).join(''):'';
      document.querySelectorAll('#rd-daychips button').forEach((b,i)=>b.addEventListener('click',()=>drawDay(i)));drawDay(0);}
    else{$('rd-day').parentElement.outerHTML='<p class="sub">It has not run today.</p>';}
    /* 30-day calendar: tap a day for its hour-by-hour forecast (queue and availability). A card under the calendar,
       or a sheet from the bottom on phones. Queues scale the first day's hourly forecast by each day's crowd factor. */
    let fchart=null;
    function showFcDay(i){const w=D.week[i];if(!w||w.s!=='open')return;
      document.querySelectorAll('.mfc-go').forEach(x=>x.classList.toggle('sel',+x.dataset.i===i));
      const lab=new Date(w.d+'T12:00:00').toLocaleDateString('en-GB',{weekday:'long',day:'numeric',month:'long'});
      let h0=9,h1=18;if(w.oc&&w.oc[0]&&w.oc[1]){h0=+w.oc[0].slice(0,2);h1=+w.oc[1].slice(0,2)+(+w.oc[1].slice(3)>0?1:0);if(h1<=h0)h1+=24;}
      else{const ks=Object.keys(R.afh||QF(w)||{}).map(Number).sort((a,b)=>a-b);if(ks.length){h0=ks[0];h1=ks[ks.length-1]+1;}}
      const labs=[];for(let h=h0;h<h1;h++)labs.push(String(h%24).padStart(2,'0')+':00');
      const nf=(F,t)=>{if(!F)return null;const h=t.slice(0,2);if(F[h]!=null)return F[h];const ks=Object.keys(F);if(!ks.length)return null;let b=ks[0];ks.forEach(k=>{if(Math.abs(+k-+h)<Math.abs(+b-+h))b=k;});return F[b];};
      const q=QF(w)?labs.map(t=>{const v=nf(QF(w),t);return v==null?null:R5(v*(w.f||1));}):null;
      const av=labs.map(t=>{const v=nf(R.afh,t);return v!=null?Math.round(v):Math.round(R.afc);});
      const avc=c('--accent2'),sets=[];
      /* a day we already have readings for (today): what actually happened, hour by hour, as solid lines */
      const od=(typeof dayOpts!=='undefined'?dayOpts:[]).find(o=>o[1].day===w.d);
      if(od&&od[1].pts.length){const by={};od[1].pts.forEach(p=>{const h=p[0].slice(0,2);const b=by[h]=by[h]||{n:0,run:0,q:[]};b.n++;if(p[1]!=null){b.run++;b.q.push(p[1]);}});
        const qa=labs.map(t=>{const b=by[t.slice(0,2)];return b&&b.q.length?Math.round(b.q.reduce((x,y)=>x+y,0)/b.q.length):null;});
        const aa=labs.map(t=>{const b=by[t.slice(0,2)];return b?Math.round(100*b.run/b.n):null;});
        sets.push({label:'Queue (actual)',data:qa,borderColor:acc,borderWidth:3,fill:false,pointRadius:0,pointHoverRadius:4,tension:.3,spanGaps:false});
        sets.push({label:'Availability (actual)',data:aa,borderColor:avc,backgroundColor:avc,borderWidth:2,pointRadius:0,pointHoverRadius:4,yAxisID:'y2',stepped:'middle',spanGaps:false});}
      if(q&&q.some(v=>v!=null))sets.push({label:'Queue (forecast)',data:q,borderColor:acc,borderDash:[6,4],borderWidth:2.5,fill:false,pointRadius:0,pointHoverRadius:4,tension:.3,spanGaps:true});
      sets.push({label:'Availability (forecast)',data:av,borderColor:avc,backgroundColor:avc,borderDash:[3,4],borderWidth:2,pointRadius:0,pointHoverRadius:4,yAxisID:'y2',stepped:'middle'});
      const qs=q?q.filter(v=>v!=null):[],pk=qs.length?Math.max(...qs):null,pkh=pk!=null?labs[q.indexOf(pk)]:'';
      const html=`<div class="fcday"><h3>${lab}</h3><div class="sub">Our forecast hour by hour${w.oc?`, attraction open ${w.oc[0]} to ${w.oc[1]}`:''}. `+
        (pk!=null?`Queues should peak around <b>${pk} min</b> at ${pkh}. `:'')+`Expected running <b>${Math.round(R.afc)}%</b> of the day.</div>`+
        (od?`<div class="sub">Solid lines are what has happened so far today, hour by hour.</div>`:'')+`<div class="chart" style="height:230px"><canvas></canvas></div><div class="lleg">${lineLegend(sets)}</div></div>`;
      let box;if(matchMedia('(max-width:700px)').matches){openSheet(html,'wide');box=document.querySelector('.msheet');}
      else{box=$('mfc-day');box.innerHTML=html;}
      if(fchart)fchart.destroy();
      fchart=new Chart(box.querySelector('canvas'),{type:'line',data:{labels:labs,datasets:sets},
        options:{maintainAspectRatio:false,interaction:{mode:'index',intersect:false},plugins:{legend:{display:false},
          tooltip:{callbacks:{label:x=>x.dataset.label+': '+(x.raw==null?'–':x.raw+(x.dataset.yAxisID==='y2'?'%':' min'))}}},
          scales:{x:{ticks:{maxTicksLimit:12},grid:{display:false}},y:{beginAtZero:true,title:{display:true,text:'minutes'},grid:{color:c('--line')},border:{display:false}},
            y2:{position:'right',min:0,max:100,title:{display:true,text:'availability %'},grid:{display:false},border:{display:false}}}}});}
    document.querySelectorAll('.mfc-go').forEach(el=>{const go=()=>showFcDay(+el.dataset.i);el.addEventListener('click',go);
      el.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();go();}});});
    /* day-by-day chart for the chosen period, once there is more than one day */
    let tchart=null;
    function drawTrend(i){const s=shown[i][4];document.querySelectorAll('#rd-rows tr').forEach((tr,j)=>tr.classList.toggle('on',j===i));
      if(s.ds.length<2){$('rd-trend').style.display='none';return;}$('rd-trend').style.display='';
      if(tchart)tchart.destroy();
      const lab=s.ds.map(d=>new Date(d+'T12:00:00').toLocaleDateString('en-GB',{day:'numeric',month:'short'}));
      tchart=new Chart($('rd-days'),{data:{labels:lab,datasets:[
        {type:'bar',label:'Average wait (min)',data:s.ds.map(d=>R.days[d][5]==='ran'?R.days[d][0]:null),backgroundColor:s.ds.map(d=>c('--'+LV(R.days[d][0]))),borderRadius:5,yAxisID:'y'},
        {type:'line',label:'Availability %',data:s.ds.map(d=>{const x=R.days[d];return x[5]==='planned'||!x[3]?null:Math.min(100,Math.round(100*x[2]/x[3]));}),
         borderColor:acc,backgroundColor:acc,borderWidth:2,pointRadius:3,tension:.3,yAxisID:'y2',spanGaps:true}]},
        options:{maintainAspectRatio:false,interaction:{mode:'index',intersect:false},
          plugins:{legend:{position:'bottom',labels:{usePointStyle:true,boxWidth:8}},tooltip:{callbacks:{afterBody:it=>{const x=R.days[s.ds[it[0].dataIndex]];return x[5]==='planned'?'Planned closure (not counted)':x[5]==='shut'?'Shut all day':'';}}}},
          scales:{x:{grid:{display:false},ticks:{maxTicksLimit:14}},y:{beginAtZero:true,title:{display:true,text:'minutes'},grid:{color:c('--line')},border:{display:false}},
            y2:{position:'right',min:0,max:100,title:{display:true,text:'%'},grid:{display:false},border:{display:false}}}}});}
    document.querySelectorAll('#rd-rows tr').forEach((tr,i)=>tr.addEventListener('click',()=>drawTrend(i)));
    drawTrend(0);
  }
})();
"""


def qfc_for(slug, target, days, all_metrics, cfg):
    """Each ride's forecast queue to show, hour by hour, for one date (exact minutes)."""
    return {n: {h: round(v, 2) for h, v in byh.items()} for n, byh in shown_forecast(slug, target, days, all_metrics, cfg).items()}


def popular_rides(slug, days, all_metrics):
    """The attraction's rides, most popular first: [(name, rank)]. The day plan's only link to how popularity is measured,
    so a better measure (queue x riders per hour, say) can replace it here. Rides that never had a queue can't be ranked."""
    pop = popularity(slug, days, all_metrics)
    return [(n, v[1]) for n, v in sorted(pop.items(), key=lambda kv: kv[1][1]) if v[0] > 0]


LONG_RIDE = re.compile(r"(cinema|theat|\b4-?d\b|film|movie|simulator|studio tour)", re.I)
SLOW_RIDE = re.compile(r"(boat|cruise|river|voyage|safari|\btrain\b|\btour\b|express)", re.I)


def ride_minutes(slug, name, kind, cfg):
    """Typical minutes on the ride itself. No feed publishes this, so it's by type of ride unless config "ride_minutes" has it."""
    mine = {norm(k): v for k, v in (cfg.get("ride_minutes") or {}).get(slug, {}).items()}
    if norm(name) in mine:
        return mine[norm(name)]
    if kind == "thrill":
        return 3
    return 12 if LONG_RIDE.search(name) else 8 if SLOW_RIDE.search(name) else 5


def day_plan(slug, p, days, all_metrics, cfg, after=None):
    """Data for the day plan (assets/dayplan.js): opening hours and, for the most popular rides, the forecast queue in each
    hour. Covers today until closing time, then the next open day, or with `after` (a plan from here) the open day that follows it.
    {"msg": ...} when there's nothing to plan with."""
    tz = p.get("tz")
    now = park_now(slug, tz)
    today = now.date().isoformat()
    have = [d for d in days if slug in all_metrics[d]]
    sched = sorted((d, v) for (s, d), v in advertised_hours().items() if s == slug and d >= today and v[4].tzinfo and v[4] > now and (not after or d > after["day"]))
    if not have:
        nxt = f" It next opens on {nice_date(sched[0][0])}." if sched else ""
        return {"msg": "No queue times recorded here yet, so there's nothing to plan with. The plan appears once the attraction has been open for a day." + nxt}
    est = False
    if sched:
        day, (_, _, _, o_dt, c_dt) = sched[0]
        o = o_dt.hour * 60 + o_dt.minute
        c = o + round((c_dt - o_dt).total_seconds() / 60)
    elif REOPENS.get(slug, "") > today:
        return {"msg": f"Closed for the season. It reopens on {date.fromisoformat(REOPENS[slug]).strftime('%A %-d %B %Y')}."}
    elif published(slug)[1]:
        return {"msg": "The next opening day hasn't been announced yet. The plan appears as soon as it is."}
    else:  # no published hours at all: go by when its rides ran on recent days
        mins = lambda t: int(t[:2]) * 60 + int(t[3:5])
        rec = [all_metrics[d][slug] for d in have[-LOOKBACK_DAYS:] if (now.date() - date.fromisoformat(d)).days <= LOOKBACK_DAYS and d < today]
        if not rec:
            return {"msg": "This attraction doesn't publish its opening hours, so there is no plan yet."}
        o, c, est = min(mins(m["first"]) for m in rec) // 30 * 30, -(-max(mins(m["last"]) for m in rec) // 30) * 30, True
        if c - o > 16 * 60:  # a feed that never stops says nothing about when the attraction is open
            return {"msg": "This attraction doesn't publish its opening hours, and its feed runs around the clock, so there is no plan yet."}
        day = (date.fromisoformat(after["day"]) + timedelta(days=1)).isoformat() if after else today if now.hour * 60 + now.minute < c else (now.date() + timedelta(days=1)).isoformat()
        if likely_shut(date.fromisoformat(day)):
            day = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
    qf = qfc_for(slug, day, days, all_metrics, cfg)
    fc = avail_forecast(slug, (now.date() + timedelta(days=1)).isoformat(), days, all_metrics)
    status = {norm(k): v for k, v in tpw().get(slug, {}).get("live", {}).items()}
    lm = all_metrics[have[-1]][slug]
    live = bool(lm.get("open_now") and have[-1] == today == day)
    meta = {norm(r["ride"]): r for d in have[-LOOKBACK_DAYS:] for r in all_metrics[d][slug]["now"]}
    hours = range(o // 60, (c - 1) // 60 + 1)
    # what has happened so far today, hour by hour, to set against the forecast (Daz, 22 Dec)
    fday = avail_forecast(slug, day, days, all_metrics)["hourly"]
    sofar = {norm(r["ride"]): r for r in lm["rides"]} if have[-1] == today == day else {}
    hour_of = lambda t: int(t[:2]) + (24 if int(t[:2]) * 60 + int(t[3:5]) < o and c > 24 * 60 else 0)
    seen = Counter(hour_of(x["t"]) for x in lm["timeline"] if hour_of(x["t"]) * 60 + int(x["t"][3:5]) >= o) if sofar else {}
    rides = []
    ranked = popular_rides(slug, days, all_metrics)
    ranked += [(n, None) for n in sorted(fc["expect"] - {n for n, _ in ranked})]  # never had a queue: in the route, not the top 5
    for name, rank in ranked:
        r = meta.get(norm(name), {})
        if (name not in fc["expect"] or status.get(norm(name)) == "REFURBISHMENT" or r.get("kind") == "show" or r.get("nopick")
                or re.search(r"single rider", name, re.I) or any(name.startswith(x["n"] + ":") for x in rides)):  # another queue for the same ride
            continue
        q = {h: qf.get(name, {}).get(f"{h % 24:02d}") for h in hours}
        q = {h: v for h, v in q.items() if v is not None}
        if not q:
            continue
        fh = fc["hourly"].get(name, {})
        x = {"n": name, **({"rk": f"{rank}{'th' if 10 <= rank % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(rank % 10, 'th')}"} if rank else {"u": 1}),
             "k": r.get("kind", "family"), "ra": r.get("ravg", 0), "pos": [r.get("lat"), r.get("lon")], "m": ride_minutes(slug, name, r.get("kind"), cfg), "h": q,
             "x": [h for h in q if fh.get(f"{h % 24:02d}", 100) < 50]}  # hours it's more likely shut than running
        af = {h: round(fday[name][f"{h % 24:02d}"]) for h in hours if f"{h % 24:02d}" in fday.get(name, {})}
        if af:
            x["af"] = af
        if seen:
            s = sofar.get(norm(name), {})
            by = defaultdict(list)
            for t, w in s.get("series", []):
                by[hour_of(t)].append(w)
            x["ar"] = {h: round(100 * sum(w is not None for w in by[h]) / len(by[h])) if by.get(h) else 0 for h in hours if h in seen}
            x["a"] = {h: round(statistics.mean(w for w in by[h] if w is not None), 1) for h in x["ar"] if x["ar"][h]}
            morning = s.get("fc_hourly") or {}
            x["mf"] = {h: morning[f"{h % 24:02d}"] for h in x["ar"] if f"{h % 24:02d}" in morning}
        if live:
            x.update(w=r.get("wait"), s=r.get("state"))
        rides.append(x)
    if est and len(rides) < 3:
        return {"msg": "Too few rides are running to plan a day around, and no opening hours are published. The plan appears once more rides open."}
    if all(r.get("u") for r in rides):
        return {"msg": "This attraction's feed hasn't shown any queues yet, so we can't tell which rides are most popular."}
    out = {"slug": slug, "label": p["label"], "tz": tz, "day": day, "L": nice_date(day), "o": o, "c": c, "est": est, "n": fc["n"],
           "end": int((datetime.combine(date.fromisoformat(day), datetime.min.time(), now.tzinfo) + timedelta(minutes=c)).timestamp() * 1000),
           "start": p.get("entrance") or [p.get("lat"), p.get("lon")], "rides": rides}
    if after:
        out["e1"] = after["end"]  # when this becomes the next day to plan
    if live:
        out["live"] = int(lm["last"][:2]) * 60 + int(lm["last"][3:5])
    return out


DPL_CSS = HEAT_CSS + _asset("dayplan.css")
DPL_JS = HEAT_JS + _asset("dayplan.js") + """
window.dpSkip=(p,n)=>Prof.has(p,'ridden',n)||Prof.has(p,'no',n);window.dpFav=(p,n)=>Prof.has(p,'fav',n);window.dpHas=(p,k,n)=>Prof.has(p,k,n);window.dpList=(p,k)=>Prof.list(p,k);window.dpMarks=Marks;window.dpHead=p=>Prof.one(p,'go');window.dpAt=p=>(Prof.one(p,'at')||{}).n;
/* Worked out in the browser on every visit from the latest data (Daz, 22 Dec): the page may be a cached copy, so the newest
   readings are fetched on opening, on coming back to the page and every 5 minutes. If that fails, the page's own data is used. */
/* saved plans (Daz, 22 Dec), on this device: "attraction@date" -> the plan, until that day's closing time */
window.dpPlans={all(){let o={};try{o=JSON.parse(localStorage.getItem('qt_plan')||'{}')||{};}catch(e){}for(const k in o)if(!(o[k].x>Date.now()))delete o[k];return o;},
  save(o){try{localStorage.setItem('qt_plan',JSON.stringify(o));}catch(e){}},get(s,d){return this.all()[s+'@'+d]||null;},put(S){const o=this.all();o[S.s+'@'+S.d]=S;this.save(o);return S;},
  drop(k){const o=this.all();delete o[k];this.save(o);}};
/* the plan data for one date (Daz, 24 Dec: choose your visit date): the next two open days come ready made, later ones are worked out from
   each ride's forecast and that day's crowd factor (plan_ahead() in build.py). null = no hours for it */
window.dpFor=(j,d)=>{const A=[j.dp,j.dp2].find(x=>x&&x.day===d);if(A)return A;const F=j.fw,i=F?F.d.findIndex(x=>x[0]===d):-1;if(i<0||j.dp.msg||d<=j.dp.day)return null;
  const [,o,c,f,end]=F.d[i],M={},T=j.dp;[j.dp2,j.dp].forEach(x=>x&&(x.rides||[]).forEach(r=>M[r.n]=r));const hs=[];for(let h=Math.floor(o/60);h<=Math.floor((c-1)/60);h++)hs.push([h,String(h%24).padStart(2,'0')]);
  const rides=F.r.map(([n,q,v])=>{const m=M[n],h={},af={};if(!m)return null;hs.forEach(([k,p])=>{if(q[p]!=null)h[k]=Math.round(q[p]*f*100)/100;if(v[p]!=null)af[k]=v[p];});
    return {n,...(m.rk?{rk:m.rk}:{u:1}),k:m.k,ra:m.ra,pos:m.pos,m:m.m,h,af,x:Object.keys(h).map(Number).filter(k=>af[k]!=null&&af[k]<50)};}).filter(r=>r&&Object.keys(r.h).length);
  return {slug:T.slug,label:T.label,tz:T.tz,day:d,L:new Date(d+'T12:00').toLocaleDateString('en-GB',{weekday:'long',day:'numeric',month:'long',year:'numeric'}).replace(',',''),o,c,est:T.est,n:T.n,end:end*1000,start:T.start,rides,e1:i?F.d[i-1][4]*1000:T.end};};
/* day: the date being planned, when it isn't the next one */
function dayPlan(D,base,slug,day){const el=document.getElementById('dayplan');if(!el||!D)return;const o={base,nohours:base==='../',inhead:!base,save:!base}; /* attraction pages have the hours on the Park information card, Your day has the date and hours in its header (Daz, 22 Dec) */
  try{o.kind=localStorage.getItem('qt_dpk')||'';}catch(e){}
  o.onset=(k,v)=>{if(k==='kind')try{localStorage.setItem('qt_dpk',v);}catch(e){}};const go=()=>DayPlan.render(el,D,o);
  let sf=0;el.addEventListener('focusin',e=>{if(e.target.matches('select'))sf=Date.now();});
  const auto=()=>{const a=document.activeElement;if(a&&a.matches('select')&&el.contains(a)&&Date.now()-sf<60000)return;go();}; /* never close a menu the visitor has open */
  const fresh=()=>fetch(base+'day/'+encodeURIComponent(slug)+'.json?v='+Date.now(),{cache:'no-store'}).then(r=>r.ok?r.json():null)
    .then(j=>{if(!el.isConnected)return;if(j&&j.dp)D=day&&dpFor(j,day)||(day&&D.day===day?D:j.dp);auto();}).catch(()=>{if(el.isConnected)auto();});
  clearInterval(window._dpt);window._dpt=setInterval(fresh,300000);window.dayPlanAgain=go;window._dpf=fresh;go();fresh();
  /* inside the attraction: start from where the visitor is, and make it their attraction for today */
  if(window.QTGeo&&D.start)QTGeo.get(p=>{o.here=p;auto();if(DayPlan.metres(p,D.start)<1200&&window.QTHome&&!QTHome.get()&&D.label)QTHome.set(slug,D.label,true);},{fresh:true});}
document.addEventListener('visibilitychange',()=>{if(!document.hidden&&window._dpf)window._dpf();});
window.addEventListener('pageshow',e=>{if(e.persisted&&window._dpf)window._dpf();});
"""


def plan_ahead(slug, p, dp, days, all_metrics, cfg, n=45):
    """What the browser needs to plan any of the next n days (Daz, 24 Dec: "choose your visit date"), small enough to load every time:
    each ride's forecast by hour with the day's crowd factor taken out, and [date, opens, closes, factor, closing time] for every day
    whose hours we know. A day's queue is the ride's figure times the factor, just as ride_queue_forecast() works it out. `last` is the
    last day with published hours: an earlier day that isn't listed is a closed one, a later one isn't announced yet."""
    now = park_now(slug, p.get("tz"))
    first = (now.date() + timedelta(days=1)).isoformat()
    f0 = expected_factor(date.fromisoformat(first), slug, p, all_metrics, cfg)[0]
    hourly = avail_forecast(slug, first, days, all_metrics)["hourly"]
    q = qfc_for(slug, first, days, all_metrics, cfg)
    names = [r["n"] for r in dp["rides"]]
    rides = [[k, {h: round(v / f0, 4) for h, v in q.get(k, {}).items()}, {h: round(v) for h, v in hourly.get(k, {}).items()}] for k in names]
    out, last = [], None
    for i in range(n):
        d = now.date() + timedelta(days=i)
        adv = advertised_hours().get((slug, d.isoformat()))
        if adv and adv[4].tzinfo:
            o, end = adv[3].hour * 60 + adv[3].minute, int(adv[4].timestamp())
            cl = o + round((adv[4] - adv[3]).total_seconds() / 60)
            last = d.isoformat()
        elif dp["est"] and not likely_shut(d):
            o, cl = dp["o"], dp["c"]
            end, last = int((datetime.combine(d, datetime.min.time(), now.tzinfo) + timedelta(minutes=cl)).timestamp()), d.isoformat()
        else:
            continue
        out.append([d.isoformat(), o, cl, round(expected_factor(d, slug, p, all_metrics, cfg)[0], 4), end])
    return {"r": rides, "d": out, "last": last}


def visit_days(fcs, counts, days, all_metrics):
    """docs/day/ahead.json: every attraction's forecast for the days ahead, for the best ones to visit on a date and the calendar.
    w = expected average queue by day from `from` (null = closed, -1 = not announced), h = hours, a = expected ride availability."""
    out, start = {}, None
    for slug, fc in fcs.items():
        start = fc["days"][0]["d"]
        seen = [d for d in days if slug in all_metrics[d]]
        if not fc["has_history"] or not fc["has_schedule"] and (date.fromisoformat(start) - date.fromisoformat(seen[-1])).days > LOOKBACK_DAYS:
            continue  # no published hours and no recent readings: it may well be shut for the season
        hours = sorted({x["hours"] for x in fc["days"] if x["hours"]})
        av = next((x["av"] for x in fc["days"] if x.get("av") is not None), None)
        out[slug] = {"a": av, "n": counts.get(slug, 0), "h": hours, "i": [hours.index(x["hours"]) if x["hours"] else -1 for x in fc["days"]],
                     "w": [-1 if x["tbc"] else None if x["open"] is False else x["wait"] for x in fc["days"]]}
    return {"from": start, "p": out}


def day_data(slug, p, days, all_metrics, cfg):
    """Everything the "Your day" page shows for one attraction: today's status, the day plan, the queue forecast
    hour by hour and the ride availability forecast hour by hour for the next 7 days."""
    tz = p.get("tz")
    now = park_now(slug, tz)
    today = now.date().isoformat()
    have = [d for d in days if slug in all_metrics[d]]
    ss = park_schedule_status(slug, tz)
    wk, fc = week_ahead(slug, days, all_metrics)
    live = {norm(k): v for k, v in tpw().get(slug, {}).get("live", {}).items()}
    lm = all_metrics[have[-1]][slug] if have else None
    open_now = bool(lm and lm.get("open_now") and have[-1] == today)
    meta = {norm(r["ride"]): r for r in (lm["now"] if lm else [])}
    # the day the queue forecast covers: today while it's still to come or under way, otherwise the next open day
    qday, qlab, oc = None, "", None
    for x in wk:
        adv = advertised_hours().get((slug, x["date"]))
        if x["state"] != "open":
            continue
        if x["date"] == today and adv and adv[4].tzinfo and now > adv[4]:
            continue  # today's opening hours are over
        qday, oc = x["date"], x["oc"]
        break
    if qday:
        qlab = "today" if qday == today else "tomorrow" if (date.fromisoformat(qday) - now.date()).days == 1 else date.fromisoformat(qday).strftime("%A %-d %B")
    qf = qfc_for(slug, qday, days, all_metrics, cfg) if qday else {}
    if oc:
        o_h, c_h = int(oc[0][:2]), int(oc[1][:2]) + (1 if oc[1][3:] != "00" else 0)
        hours = [f"{h:02d}" for h in range(o_h, max(c_h, o_h + 1))]
    else:
        hours = sorted({h for v in qf.values() for h in v})
    expect = {k for k in fc["rides"] if k in fc["expect"] and live.get(norm(k)) != "REFURBISHMENT"}
    def ok(name):
        r = meta.get(norm(name), {})
        return r.get("kind") != "show" and not r.get("nopick")
    qrows = []
    for name, byh in qf.items():
        if name not in expect or not ok(name):
            continue
        vals = {h: byh[h] for h in hours if h in byh}
        if vals:
            r = meta.get(norm(name), {})
            qrows.append([name, r.get("kind", "family"), r.get("ravg", 0), vals])
    qrows.sort(key=lambda x: -statistics.mean(x[3].values()))
    gap = first_report_gap(slug, lm)
    adv = advertised_hours().get((slug, today))
    oh = ([int(x.timestamp() * 1000) for x in adv[3:5]] if adv and adv[3].tzinfo and not open_now and gap != "silent"
          and (not lm or datetime.fromisoformat(lm["last_ts"]) < adv[3]) else None)
    if ss.get("state") == "open" or open_now:
        status = f"Open now · today {ss['hours']}" if ss.get("hours") else "Open now"
        if gap:
            status += " · no queue data yet" if gap == "waiting" else " · no live data"
    elif ss.get("state") == "before":
        status = f"Opens today at {ss['hours'][:5]} · today {ss['hours']}"
    elif ss.get("state") == "after":
        status = "Closed for the day" + (f" · opens {ss['next']}" if ss.get("next") else "")
    elif ss.get("state") == "closed_today":
        status = "Closed today" + (f" · opens {ss['next']}" if ss.get("next") else "")
    else:
        status = "Hours not published"
    # availability: the same data as the park page heatmap's tap-a-day view
    def span(x):
        if x["oc"]:
            a, b = int(x["oc"][0][:2]), int(x["oc"][1][:2]) + (1 if x["oc"][1][3:] != "00" else 0)
            return [f"{h:02d}" for h in range(a, max(b, a + 1))]
        return sorted({h for v in fc["hourly"].values() for h in v})
    adays = [{"d": x["date"], "l": date.fromisoformat(x["date"]).strftime("%a %-d"), "L": date.fromisoformat(x["date"]).strftime("%A %-d %B"),
              "st": x["state"], "h": span(x) if x["state"] == "open" else [], "oc": f'{x["oc"][0]}–{x["oc"][1]}' if x["oc"] else ""} for x in wk]
    arides = sorted(([n, round(fc["rides"][n]), {h: round(v) for h, v in fc["hourly"].get(n, {}).items()}] for n in expect if ok(n)), key=lambda x: x[1])
    dp = day_plan(slug, p, days, all_metrics, cfg)
    dp2 = None if dp.get("msg") else day_plan(slug, p, days, all_metrics, cfg, after=dp)  # the open day after it, to plan ahead (Daz, 22 Dec)
    return {"slug": slug, "label": p["label"], "tz": tz, "today": today, "status": status, "open": open_now, "learn": fc["n"],
            "plan": {"slug": slug, "open": False, "oh": oh, "rides": []}, "dp": dp, "dp2": dp2, "fw": None if dp.get("msg") else plan_ahead(slug, p, dp, days, all_metrics, cfg), "nr": len([k for k in fc["rides"] if k in fc["expect"] and live.get(norm(k)) != "REFURBISHMENT"]), "q": {"day": qday, "lab": qlab, "oc": f"{oc[0]}–{oc[1]}" if oc else "", "hours": hours, "rows": qrows},
            "a": {"days": adays, "rides": arides}, "afc": list(avail_fc_card(slug, days, all_metrics, parts=True, link_prefix="") or ("", None))}


HOME_JS = r"""<script>(function(){
/* The visitor's home attraction for today ("Your day"): kept on this device until midnight, shown at the top of every page. */
/* One place for the visitor's location, so the iPhone only asks once: a fix is kept for 3 hours and shared by every page;
   pages only ask on their own the very first time (or when the browser already allows it silently); a "no" is remembered. */
window.QTGeo={
  cached(maxAge){try{const c=JSON.parse(localStorage.getItem('qt_here')||'null');if(c&&Date.now()-c.t<maxAge)return c.p;}catch(e){}return null;},
  get(cb,o,fail){o=o||{};fail=fail||function(){};const c=this.cached(o.fresh||o.ask?300000:3*3600000);if(c){cb(c);if(!o.fresh)return;}
    if(!navigator.geolocation){if(!c)fail();return;}
    let st={};try{st=JSON.parse(localStorage.getItem('qt_geo')||'{}');}catch(e){}
    const req=()=>navigator.geolocation.getCurrentPosition(g=>{const p=[g.coords.latitude,g.coords.longitude];
        try{localStorage.setItem('qt_here',JSON.stringify({t:Date.now(),p}));localStorage.setItem('qt_geo',JSON.stringify({asked:1}));}catch(e){}cb(p);},
      er=>{if(er&&er.code===1){try{localStorage.setItem('qt_geo',JSON.stringify({asked:1,denied:1}));}catch(e){}}if(!c)fail();},{maximumAge:120000,timeout:10000});
    if(o.ask){req();return;}
    const auto=()=>{if(st.denied||st.asked){const old=this.cached(24*3600000);if(old&&!c)cb(old);else if(!c)fail();return;}
      try{localStorage.setItem('qt_geo',JSON.stringify({asked:1}));}catch(e){}req();};
    if(navigator.permissions&&navigator.permissions.query)navigator.permissions.query({name:'geolocation'}).then(r=>{if(r.state==='granted')req();else auto();},auto);
    else auto();}};
const base=/\/(parks|days|availability|forecast|rides)\/[^/]*$/.test(location.pathname)?'../':'';
let h=null;try{h=JSON.parse(localStorage.getItem('qt_home')||'null');}catch(e){}
if(h&&!(h.exp>Date.now()))h=null;
/* a plan saved for today makes that attraction today's, so it's there in the morning (Daz, 22 Dec) */
if(!h)try{const o=JSON.parse(localStorage.getItem('qt_plan')||'{}'),t=new Date().toLocaleDateString('sv-SE'),S=Object.values(o).filter(v=>v.d===t&&v.x>Date.now()&&!v.q).sort((a,b)=>b.made-a.made)[0];if(S)h={slug:S.s,label:S.l,exp:S.x,auto:true,plan:true};}catch(e){}
window.QTHome={get:()=>h,set(slug,label,auto){const e=new Date();e.setHours(24,0,0,0);h={slug,label,exp:e.getTime(),auto:!!auto};
  try{localStorage.setItem('qt_home',JSON.stringify(h));}catch(x){}paint();},clear(){h=null;try{localStorage.removeItem('qt_home');}catch(x){}paint();}};
/* the visit date they've set, with the attraction once picked (Daz, 24 Dec): kept until that date has passed there */
window.QTVisit={get(){let v=null;try{v=JSON.parse(localStorage.getItem('qt_visit')||'null');}catch(e){}if(!v||!v.d)return null;let t;try{t=new Date().toLocaleDateString('sv-SE',{timeZone:v.tz||undefined});}catch(e){t=new Date().toLocaleDateString('sv-SE');}if(v.d<t){this.set(null);return null;}return v;},
  set(v){try{if(v)localStorage.setItem('qt_visit',JSON.stringify(v));else localStorage.removeItem('qt_visit');}catch(e){}}};
const today=()=>h;
function paint(){let c=document.getElementById('homechip');const v=QTVisit.get(),h=today()||(v&&v.s?{slug:v.s,label:v.l,d:v.d}:null);
  if(/day\.html$/.test(location.pathname))return;
  if(!h){if(c)c.remove();return;}
  if(!c){c=document.createElement('a');c.id='homechip';c.className='homechip';
    const t=document.querySelector('.topbar .pills')||document.querySelector('.hero .wrap');if(!t)return;t.prepend(c);}
  c.href=base+'day.html?p='+encodeURIComponent(h.slug)+(h.d?'&d='+h.d:'');c.innerHTML='<span class="ni">🏠</span> <span class="nl"><b></b></span><span class="hx"> · Your day →</span>';c.querySelector('b').textContent=h.label;}
paint();
/* the plain "Your day" link (not "Today in full", days/today.html) isn't needed once the chip shows; nor the chip on the Your day page itself */
if(document.getElementById('homechip'))document.querySelectorAll('a.pill[href="day.html"],a.pill[href$="/day.html"]').forEach(a=>a.style.display='none');
})();</script>"""


# Once a visitor has picked an attraction in "Your day" (qt_home, which expires at local midnight), opening the site
# (a fresh visit or the home-screen app) goes straight to that page. Links inside the site still reach the home page,
# because those visits come from our own pages (Daz, 21 Dec).
DAY_REDIRECT_JS = ("<script>(function(){try{var h=JSON.parse(localStorage.getItem('qt_home')||'null');"
                   "if(!h||!(h.exp>Date.now())){var o=JSON.parse(localStorage.getItem('qt_plan')||'{}'),t=new Date().toLocaleDateString('sv-SE');h=null;"
                   "for(var k in o)if(o[k].d===t&&o[k].x>Date.now()&&!o[k].q&&(!h||o[k].made>h.made))h={slug:o[k].s,made:o[k].made};}"
                   "if(!h){var v=JSON.parse(localStorage.getItem('qt_visit')||'null');if(v&&v.s&&v.d===new Date().toLocaleDateString('sv-SE'))h={slug:v.s};}"
                   "if(!h||location.hash)return;"
                   "var r=document.referrer;if(r&&r.indexOf(location.origin)===0)return;"
                   "window._going=1;try{sessionStorage.setItem('qt_in',r||'');}catch(e){}"  # Your day then counts this as the start of the visit (usage.js)
                   "location.replace('day.html?p='+encodeURIComponent(h.slug));}catch(e){}})();</script>")


HOME_CSS = (".homechip{display:inline-flex;align-items:center;gap:4px;padding:6px 12px;border-radius:999px;background:#fff;color:#0f1e33!important;"
            "font-size:13px;font-weight:600;text-decoration:none;margin:0 8px 10px 0;box-shadow:0 2px 10px rgba(0,0,0,.12)}"
            ".hero .wrap>.homechip{display:flex;width:max-content;max-width:100%}.topbar .homechip{margin:0 6px 0 0}")


DAYP_CSS = """
#dp-days .dt-x{padding-left:11px;padding-right:11px}.cal{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:4px;margin-top:8px}.cal u{text-decoration:none;text-align:center;font-size:12px;font-weight:600;color:var(--mute)}
.cal button{font:inherit;font-size:15px;font-weight:700;height:44px;padding:0;border-radius:10px;border:1px solid var(--line);background:var(--card);color:var(--ink);cursor:pointer;border-bottom-width:4px}.cal button:disabled{opacity:.35;cursor:default}.cal button.on{background:var(--accent);color:#fff}
.cal .c-quiet{border-bottom-color:var(--quiet)}.cal .c-moderate{border-bottom-color:var(--moderate)}.cal .c-busy{border-bottom-color:var(--busy)}.cal .c-vbusy{border-bottom-color:var(--vbusy)}.cal .c-shut{color:var(--mute);background:var(--soft);font-weight:400;text-decoration:line-through}
.cal-h{display:flex;justify-content:space-between;align-items:center;margin-top:12px}.cal-h b{font-size:16px}.cal-h button{width:44px;height:40px}.cal-k{font-size:12.5px;color:var(--mute);margin:10px 0 0}.cal-k i{display:inline-block;width:14px;height:4px;border-radius:2px;margin:0 4px 3px 10px}.cal-k i:first-child{margin-left:0}
.bv{display:grid;grid-template-columns:24px minmax(0,1fr) auto;gap:2px 10px;align-items:center;width:100%;font:inherit;text-align:left;color:inherit;background:none;border:0;border-top:1px solid var(--line);padding:12px 0;cursor:pointer}.bv:first-of-type{border-top:0}.bv .rk{font-weight:800;color:var(--accent);font-size:17px}.bv>span b{display:block;font-size:15.5px;line-height:1.3}.bv .bq b.chip{display:inline-block;font-size:13px;min-width:46px;text-align:center}.bv small{color:var(--mute);font-size:13px}.bv .bq{text-align:right;font-size:13px;line-height:1.6;white-space:nowrap}
#dp-days{margin-top:12px}#dp-days:empty{display:none}#dp-sub{margin:12px 0 0;font-size:14.5px}#dp-sub b{color:var(--ink)}#dp-sub:empty{display:none}.yd #dp-days .pill{padding:8px 13px}
.yd .hero{padding:14px 0 40px;min-height:128px;box-sizing:border-box}.yd .hero h1{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);margin:0}.yd .hero:after{height:70px;bottom:-46px}.yd .hero-art{opacity:.6;right:0;bottom:12px;width:min(300px,72vw)}
.yd .pill{background:var(--card);color:var(--ink);border:1px solid var(--line)}.yd .pill.solid{background:var(--accent);color:#fff;border-color:var(--accent)}
.dp-go{display:grid;grid-template-columns:minmax(0,1fr) 20px;gap:12px;align-items:center;width:100%;font:inherit;text-align:left;color:inherit;background:var(--card);border:1.5px solid var(--accent);border-radius:14px;padding:13px 16px;margin-top:12px;cursor:pointer}.dp-go .pc-a{transform:rotate(-45deg);margin:0}.dp-go small{color:var(--accent)!important;font-weight:600}
.dp-lk{display:flex;justify-content:space-between;align-items:center;margin:10px 2px 0;font-size:14px}.dp-lk button{font:inherit;background:none;border:0;color:var(--mute);padding:6px 0;cursor:pointer}.dp-pick+#dp-list{margin-top:10px}
.dp-sv{margin:0 0 12px}.dp-sv>div{display:flex;align-items:stretch;gap:6px;margin-top:6px}.dp-sv .dp-o{border:1px solid var(--line);border-radius:12px}.dp-x{font:inherit;width:44px;flex:none;border:1px solid var(--line);border-radius:12px;background:var(--card);color:var(--mute);cursor:pointer}
.dp-pick{display:flex;gap:8px;flex-wrap:wrap;align-items:center}.dp-cur{font-size:16px;margin-right:4px}
.dp-sh .dp-opts{max-height:40vh}#dp-list{margin-top:10px}#dp-q{width:100%;font:inherit;font-size:16px;padding:9px 12px;border-radius:12px;border:1px solid var(--line);background:var(--card);color:var(--ink)}
.dp-opts{margin-top:8px;max-height:52vh;overflow:auto;border:1px solid var(--line);border-radius:12px;-webkit-overflow-scrolling:touch}
.dp-o{display:flex;justify-content:space-between;gap:10px;width:100%;text-align:left;font:inherit;font-size:15px;padding:11px 14px;border:0;border-bottom:1px solid var(--line);background:var(--card);color:var(--ink);cursor:pointer;touch-action:manipulation}
.dp-o span{color:var(--mute);font-size:13px;flex:none}.dp-o.on{background:color-mix(in srgb,var(--accent) 12%,var(--card))}.dp-o:last-child{border-bottom:0}.dp-opts:not(.q) .dp-o.dp-far{display:none!important}.dp-pick select{font:inherit;font-size:14px;font-weight:600;padding:7px 12px;border-radius:12px;border:1px solid var(--line);background:var(--card);color:var(--ink);max-width:100%}
.dp-status{font-size:15px}
.dp-tabs{display:flex;gap:6px;flex-wrap:wrap;margin:8px 0}.dp-tabs button[disabled]{opacity:.45}
.dp-k{display:inline-block;font-size:10px;font-weight:700;color:var(--mute);margin-left:4px}
"""


DAYP_JS = r"""
const $=id=>document.getElementById(id),E=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const AVC=v=>v>=97?'quiet':v>=92?'moderate':v>=85?'busy':'vbusy';

function metres(a,b){const R0=6371000,r=x=>x*Math.PI/180,dl=r(b[0]-a[0]),dn=r(b[1]-a[1]);const h=Math.sin(dl/2)**2+Math.cos(r(a[0]))*Math.cos(r(b[0]))*Math.sin(dn/2)**2;return 2*R0*Math.asin(Math.sqrt(h));}
/* the country picked on the main page's map, as on the today page (Daz, 22 Dec); null = none picked */
const MAPC=(()=>{let c='';try{c=localStorage.getItem('qt_country')||'';}catch(e){}return PARKS.some(p=>p.k===c)?c:null;})();
const dayName=(d,L,tz)=>{const f=n=>new Date(Date.now()+n*864e5).toLocaleDateString('sv-SE',{timeZone:tz||undefined});return d===f(0)?'Today':d===f(1)?'Tomorrow':new Date(d+'T12:00').toLocaleDateString('en-GB',{weekday:'short',day:'numeric',month:'short'});};
/* plans saved on this device, so none is lost by looking at another attraction or country */
function savedList(){const o=Object.entries(dpPlans.all()).sort((a,b)=>a[1].d<b[1].d?-1:a[1].d>b[1].d?1:b[1].made-a[1].made);if(!o.length)return '';
  return `<div class="dp-sv"><b>📌 Your saved plans</b>${o.map(([k,S])=>`<div><button type="button" class="dp-o" data-s="${E(S.s)}" data-d="${S.d}"><b>${E(S.l)}</b><span>${dayName(S.d)}</span></button><button type="button" class="dp-x" data-x="${E(k)}" aria-label="Delete the plan for ${E(S.l)}" title="Delete this plan">✕</button></div>`).join('')}</div>`;}
/* the list of attractions, in a card that Change in the header opens (Daz, 22 Dec), or on the page while none is picked */
function picker(cur){
  const L=MAPC?[...PARKS].sort((a,b)=>(b.k===MAPC)-(a.k===MAPC)):PARKS;
  return savedList()+`<a class="card dsel" href="index.html#mapcard"><span class="pc-i">🗺️</span><span class="pc-t"><b>${E(MAPC?PARKS.find(p=>p.k===MAPC).c:'All countries')}</b><small>Click here to change</small></span><span class="pc-a"></span></a>`+
  `<div class="dp-pick"><button type="button" class="chipbtn" id="dp-loc">📍 Use my location</button><span class="sub" id="dp-locmsg">Puts the nearest first</span></div>`+
  `<div id="dp-list"><input id="dp-q" type="search" placeholder="Search attractions…" autocomplete="off" aria-label="Search attractions">`+
  `<div class="dp-opts">${L.map(x=>`<button type="button" class="dp-o${x.s===cur?' on':''}${MAPC&&x.k!==MAPC?' dp-far':''}" data-s="${E(x.s)}"><b>${E(x.l)}</b><span>${E(x.c)}</span></button>`).join('')}</div></div>`;}
/* choose a visit date (Daz, 24 Dec): a calendar coloured by how busy the attraction is expected to be, where we have its forecast */
let AHEAD=null;const ahead=()=>AHEAD=AHEAD||fetch('day/ahead.json?v='+Date.now()).then(r=>r.ok?r.json():null).catch(()=>null).then(j=>{if(!j)AHEAD=null;return j;});
const LVL=w=>w<15?'quiet':w<25?'moderate':w<40?'busy':'vbusy',iso=d=>d.toLocaleDateString('sv-SE'),noon=s=>new Date(s+'T12:00'),nice=(d,y)=>noon(d).toLocaleDateString('en-GB',{weekday:'long',day:'numeric',month:'long',...(y?{year:'numeric'}:{})}).replace(',',''),
  dayNo=(A,d)=>Math.round((Date.parse(d)-Date.parse(A.from))/864e5);
function calSheet(){const V=QTVisit.get(),t0=iso(new Date()),end=iso(new Date(Date.now()+365*864e5));let m=noon((V?V.d:t0).slice(0,8)+'01');
  openSheet('<h4>📅 Choose your visit date</h4><div id="cal"></div>','dp-sh');
  const draw=A=>{const box=$('cal');if(!box)return;const X=A&&CUR?A.p[CUR]:null,y=m.getFullYear(),mo=m.getMonth(),n=new Date(y,mo+1,0).getDate(),lead=(new Date(y,mo,1).getDay()+6)%7;let c='',lv=0;
    for(let i=1;i<=n;i++){const d=iso(new Date(y,mo,i,12)),w=X?X.w[dayNo(A,d)]:undefined,shut=w===null,k=w>=0&&w!==null?LVL(w):'';if(k)lv=1;
      c+=`<button type="button" data-day="${d}" class="${k?'c-'+k:shut?'c-shut':''}${V&&V.d===d?' on':''}"${d<t0||d>end||shut?' disabled':''} aria-label="${nice(d)}${shut?', closed':''}">${i}</button>`;}
    box.innerHTML=`<div class="cal-h"><button type="button" class="chipbtn" data-m="-1" aria-label="Previous month"${iso(m)<=t0?' disabled':''}>‹</button><b>${m.toLocaleDateString('en-GB',{month:'long',year:'numeric'})}</b><button type="button" class="chipbtn" data-m="1" aria-label="Next month"${iso(new Date(y,mo+1,1,12))>end?' disabled':''}>›</button></div>`+
      `<div class="cal">${['M','T','W','T','F','S','S'].map(x=>`<u>${x}</u>`).join('')}${'<span></span>'.repeat(lead)}${c}</div>`+(lv?'<p class="cal-k">'+[['quiet','Quiet'],['moderate','Moderate'],['busy','Busy'],['vbusy','Very busy']].map(([k,t])=>`<i class="bg-${k}"></i>${t}`).join('')+'</p>':'')+
      (V?'<button type="button" class="tl-m" data-clear>✕ Clear date</button>':'');};
  let A=null;draw();ahead().then(j=>{A=j;draw(A);});
  $('cal').addEventListener('click',ev=>{const b=ev.target.closest('button');if(!b)return;ev.stopPropagation();if(b.dataset.m){m=new Date(m.getFullYear(),m.getMonth()+ +b.dataset.m,1,12);draw(A);}else if(b.dataset.clear!=null)setDate('');else setDate(b.dataset.day);});}
let CUR=null; /* the attraction on the page */
function setDate(d){if(window.closeSheet)closeSheet();const p=PARKS.find(x=>x.s===CUR);
  if(!d){const V=QTVisit.get();if(V&&V.s){const o=dpPlans.all(),S=o[V.s+'@'+V.d];if(S){S.q=1;dpPlans.save(o);}} /* its plan stays in the saved list */QTVisit.set(null);if(p&&!QTHome.get())QTHome.set(p.s,p.l,false);}
  else QTVisit.set({d,...(p?{s:p.s,l:p.l}:{})});
  history.replaceState(null,'','day.html'+(p?'?p='+encodeURIComponent(p.s)+(d?'&d='+d:''):''));render(CUR);}
/* no attraction picked: the best ones to visit that day, ranked as on the forecast day pages (Daz, 24 Dec) */
function bestDay(d){ahead().then(A=>{const el=$('dp-best');if(!el)return;const i=A?dayNo(A,d):-1,here=QTGeo.cached&&QTGeo.cached(3*3600000),nr=here&&nearest(here),cc=MAPC||(nr?nr[1].k:null);
  const all=A?PARKS.filter(x=>A.p[x.s]&&(!cc||x.k===cc)).map(x=>({x,a:A.p[x.s],w:A.p[x.s].w[i]})):[],on=all.filter(o=>o.w>=0&&o.w!==null&&o.w!==undefined).map(o=>({...o,q:R5(o.w)})),tbc=all.filter(o=>o.w===-1||o.w===undefined).length;
  const g=o=>o.a.i[i]<0?3:o.a.a==null?2:o.a.n<2?1:0, /* those that don't publish hours come last: they may be shut */
    place=(o,f)=>on.filter(z=>g(z)===g(o)&&f(z)<f(o)).length;on.forEach(o=>o.t=place(o,z=>-z.a.a)+place(o,z=>z.q));
  on.sort((a,b)=>g(a)-g(b)||a.t-b.t||a.q-b.q||a.x.l.localeCompare(b.x.l));
  const where=cc?' in '+(PARKS.find(p=>p.k===cc).c.replace(/^(UK|USA|Netherlands)$/,'the $1')):'';
  if(!on.length){el.innerHTML=`<h2>🏆 Best attractions on ${nice(d)}</h2><p class="sub">${!A?'The forecasts could not be loaded. Please try again.':tbc?`Opening hours${where} haven't been announced for this date yet. They usually appear about a month ahead. We've kept your date, so check back nearer the time.`:`No attractions${where} are open on this date.`}</p>`;return;}
  el.innerHTML=`<h2>🏆 Best attractions on ${nice(d)}</h2><p class="sub">Our forecast${where}: best mix of high ride availability and short queues first. Tap one to plan it.</p>`+
    on.map((o,k)=>`<button type="button" class="bv" data-s="${E(o.x.s)}"${k<5?'':' hidden'}><span class="rk">${k+1}</span><span><b>${E(o.x.l)}</b><small>${cc?'':E(o.x.c)+' · '}${o.a.i[i]>=0?o.a.h[o.a.i[i]]:'Hours not published'}</small></span><span class="bq">⏳ <b class="chip lv-${LVL(o.w)}">${o.q} min</b>${o.a.a==null?'':`<br>🛠️ <b class="chip lv-${AVC(o.a.a)}">${o.a.a}%</b>`}</span></button>`).join('')+
    (on.length>5?`<button type="button" class="tl-m" data-more>Show all ${on.length}</button>`:'')+(tbc?`<p class="sub">${tbc} more ${tbc===1?"hasn't":"haven't"} announced hours for this date.</p>`:'');
  el.onclick=ev=>{const b=ev.target.closest('button');if(!b)return;if(b.dataset.more!=null){el.querySelectorAll('.bv[hidden]').forEach(x=>x.hidden=false);b.remove();}else choose(b.dataset.s,false,d);};});}
function pickSheet(){openSheet(`<h4>🏠 Choose your attraction</h4>${picker(CUR)}`,'wide dp-sh');wirePicker();}
function days(D){const w=$('dp-days');w.innerHTML='';const V=QTVisit.get(),date=()=>{const far=D&&D.pick&&D.pick!==D.dp&&D.pick!==D.dp2?D.pick.day:'',d=far||(V&&(!D||V.d!==D.dp.day&&V.d!==(D.dp2||{}).day)&&V.d),on=far||d&&(!D||D.pick.day===d);b(d?noon(d).toLocaleDateString('en-GB',{weekday:'short',day:'numeric',month:'short'}):'Choose date',!!(far||d&&!D),d&&!on?()=>setDate(d):calSheet);if(V){b('✕ Clear date',false,()=>setDate(''));w.lastChild.classList.add('dt-x');}},b=(t,on,f)=>{const x=document.createElement('button');x.type='button';x.className='pill'+(on?' solid':'');x.textContent=t;x.setAttribute('aria-pressed',on);x.onclick=f;w.appendChild(x);};
  if(!D&&!CUR){const t=n=>iso(new Date(Date.now()+n*864e5)),q=V&&(V.d===t(0)||V.d===t(1));[['Today',t(0)],['Tomorrow',t(1)]].forEach(([l,d])=>b(l,!!V&&V.d===d,()=>setDate(d))); /* no attraction yet: the day decides which are best */
    b(V&&!q?noon(V.d).toLocaleDateString('en-GB',{weekday:'short',day:'numeric',month:'short'}):'Choose date',!!V&&!q,calSheet);if(V)b('✕ Clear date',false,()=>setDate(''));return;}
  if(!D||!D.dp||D.dp.msg||!D.dp2){date();return;}
  const go=d=>()=>{history.replaceState(null,'','day.html?p='+encodeURIComponent(D.slug)+(d?'&d='+d:V?'&d='+D.dp.day:''));D.pick=d?D.dp2:D.dp;D.miss=null;show(D);},n=dayName(D.dp2.day||'',0,D.tz),m=dayName(D.dp.day,0,D.tz);
  b(m,D.pick===D.dp,go(''));b(D.dp2.msg?(m==='Today'?'Tomorrow':'Next day'):m==='Today'&&n!=='Tomorrow'?'Next open: '+n:n,D.pick===D.dp2,go(D.dp2.day||'next'));date();}
/* where: one button that opens the park list, so "when" is always in reach underneath (Daz, 24 Dec) */
function where(slug){const p=PARKS.find(x=>x.s===slug),w=$('dp-where');
  w.innerHTML=`<button type="button" class="dp-go" id="dp-pick"><span class="pc-t"><b>${p?E(p.l):'Choose an attraction'}</b><small>${p?'Click here to change':MAPC?E(PARKS.find(x=>x.k===MAPC).c):'All countries'}</small></span><span class="pc-a"></span></button>`+
    (p?`<p class="dp-lk"><a href="parks/${E(slug)}.html">Attraction dashboard →</a><button type="button" id="dp-clr">✕ Clear</button></p>`:'');
  $('dp-pick').onclick=e=>{e.stopPropagation();pickSheet();};
  if(p)$('dp-clr').onclick=()=>{const o=dpPlans.all();for(const k in o)o[k].q=1;dpPlans.save(o);QTHome.clear();{const V=QTVisit.get();if(V)QTVisit.set({d:V.d});} /* saved plans stay in the list, but no longer open by themselves; a visit date stays set */history.replaceState(null,'','day.html');render(null);};}
function wireSaved(V){if(V)V.addEventListener('click',ev=>{const b=ev.target.closest('button');if(!b)return;if(b.dataset.x){dpPlans.drop(b.dataset.x);b.parentNode.remove();if(!V.querySelector('div'))V.remove();}else choose(b.dataset.s,false,b.dataset.d);});}
function wirePicker(){const L=$('dp-list');
  L.addEventListener('click',ev=>{const b=ev.target.closest('.dp-o');if(b){ev.preventDefault();choose(b.dataset.s,false);}});
  wireSaved(L.parentNode.querySelector('.dp-sv'));
  if(MAPC)countries(()=>PARKS.find(p=>p.k===MAPC).c);
  $('dp-q').addEventListener('input',()=>{const q=$('dp-q').value.trim().toLowerCase();L.querySelector('.dp-opts').classList.toggle('q',!!q);L.querySelectorAll('.dp-o').forEach(b=>{b.style.display=!q||b.textContent.toLowerCase().includes(q)?'':'none';});});
  $('dp-loc').onclick=()=>{$('dp-locmsg').textContent='Finding you…';locate(true);};
  const here=QTGeo.cached&&QTGeo.cached(3*3600000);if(here){sortNear(here);$('dp-locmsg').textContent='Nearest first';}}
/* one country's attractions, with a link to show the rest for now */
function countries(of){const L=document.querySelector('.dp-opts'),bs=[...L.querySelectorAll('.dp-o')],by={};PARKS.forEach(x=>by[x.s]=x);const cc=of(bs);let all=false;
  let t=$('dp-allc');if(!t){t=document.createElement('button');t.type='button';t.id='dp-allc';t.className='chipbtn';t.style.margin='8px 0 0';L.after(t);}
  const apply=()=>{bs.forEach(b=>b.classList.toggle('dp-far',!all&&by[b.dataset.s].c!==cc));t.textContent=all?`Only show ${cc}`:'Show all countries';};
  t.onclick=()=>{all=!all;apply();};apply();}
function nearest(p){let best=null;for(const q of PARKS){if(q.lat==null)continue;const d=metres(p,[q.lat,q.lon]);if(!best||d<best[0])best=[d,q];}return best;}
function sortNear(p){const L=document.querySelector('.dp-opts');if(!L)return;
  const km=x=>x.lat==null?1e9:metres(p,[x.lat,x.lon])/1000,by={};PARKS.forEach(x=>by[x.s]=x);
  const bs=[...L.querySelectorAll('.dp-o')];bs.sort((a,b)=>km(by[a.dataset.s])-km(by[b.dataset.s]));
  bs.forEach(b=>{const x=by[b.dataset.s],d=km(x);b.querySelector('span').textContent=x.c+(d<1e8?` · ${d<10?d.toFixed(1):Math.round(d).toLocaleString('en-GB')} km`:'');L.appendChild(b);});
  // the country picked on the map, else the visitor's own (that of the nearest attraction), with a link to show the rest (Daz, 21 and 22 Dec)
  countries(bs=>MAPC?PARKS.find(p=>p.k===MAPC).c:bs.length?by[bs[0].dataset.s].c:null);
  L.scrollTop=0;}
function locate(manual){QTGeo.get(p=>{
    sortNear(p);
    const n=nearest(p),m=$('dp-locmsg');if(n&&n[0]<NEAR_M)choose(n[1].s,true);else if(manual&&m)m.textContent='Nearest first';},
    {ask:!!manual},()=>{const m=$('dp-locmsg');if(manual&&m)m.textContent='Location was not allowed. Pick your attraction from the list.';});}
const DAY=s=>new URLSearchParams(location.search).get('d')||'',later=d=>d>new Date().toLocaleDateString('sv-SE'); /* planning another day doesn't change where they are today */
function choose(slug,auto,d){const p=PARKS.find(x=>x.s===slug);if(!p)return;const V=QTVisit.get();if(V&&!auto&&(!d||d===V.d)&&(!V.s||!CUR||DAY()===V.d)){d=V.d;QTVisit.set({d,s:p.s,l:p.l});} /* the visit date goes with the attraction they pick */
  if(window.closeSheet)closeSheet();scrollTo(0,0);if(!later(d||''))QTHome.set(slug,p.l,auto);history.replaceState(null,'','day.html?p='+encodeURIComponent(slug)+(d?'&d='+d:''));render(slug);}
function render(slug){
  const top=$('dp-top'),V=QTVisit.get();CUR=slug||null;where(slug);days(null);
  if(!slug){$('dp-title').textContent='Your day';$('dp-sub').innerHTML=V?'':'Pick a day to see the best attractions to visit.';
    top.innerHTML=(V?'<section class="card" id="dp-best"><p class="sub">Loading…</p></section>':'')+(savedList()?`<section class="card">${savedList()}</section>`:'');$('dp-body').innerHTML='';wireSaved(top.querySelector('.dp-sv'));if(V)bestDay(V.d);return;}
  (window._tq=window._tq||[]).push(['park',slug+'|day']); /* anonymous count, usage.js */
  $('dp-body').innerHTML='<div class="card"><p class="sub">Loading…</p></div>';
  fetch('day/'+encodeURIComponent(slug)+'.json?v='+Date.now()).then(r=>{if(!r.ok)throw new Error('HTTP '+r.status);return r.json();}).then(D=>{try{const d=DAY(),P=d&&dpFor(D,d);D.pick=P||(d==='next'&&D.dp2)||(d>D.today?noPlan(D,d):D.dp);if(d&&!P&&d!=='next')D.miss=dpPlans.get(D.slug,d);{const V=QTVisit.get();if(V&&V.s===D.slug&&D.tz&&V.tz!==D.tz)QTVisit.set({...V,tz:D.tz});}show(D);}catch(e){fail(e);}}).catch(fail);
}
/* a date we can't plan, and why: closed, or hours not announced yet. The date stays set either way */
function noPlan(D,d){const F=D.fw,shut=F&&F.last&&d<F.last,nx=shut&&F.d.find(x=>x[0]>d);
  return {day:d,none:1,L:nice(d,1),msg:shut?`${D.label} is closed on ${nice(d)}.${nx?` It next opens on ${nice(nx[0])}.`:''}`:!F&&D.dp.msg?D.dp.msg:`${D.label} hasn't announced its opening hours for ${nice(d)} yet. They usually appear about a month ahead. We've kept your date, and your plan will appear here once they're out.`};}
function fail(e){$('dp-body').innerHTML='<div class="card"><p class="sub">Sorry, this attraction could not be shown. Please send a screenshot of this message.</p><p class="sub" style="font-size:12px">'+E((e&&(e.message||e))||'unknown error')+'</p></div>';}
window.addEventListener('error',ev=>{try{if(/^Loading/.test($('dp-body').textContent))fail(ev.error||ev.message);}catch(x){}});
function show(D){
  const P=PARKS.find(x=>x.s===D.slug)||{};
  const dp=D.pick,ahead=dp!==D.dp;days(D);
  document.title='Your day · '+D.label;$('dp-title').textContent='Your day at '+D.label;
  if(D.plan.oh&&/^Opens/.test(D.status)&&Date.now()>=D.plan.oh[0]&&Date.now()<D.plan.oh[1])D.status='Open now · today '+(D.q.oc||'')+' · no queue data yet';
  /* header: the day being planned and its hours, then the attraction's status (Daz, 22 Dec) */
  const hd=dp=>{const f=o=>new Date().toLocaleString(o.l||'en-GB',{timeZone:D.tz||undefined,...o.o}),day=f({l:'sv-SE',o:{year:'numeric',month:'2-digit',day:'2-digit'}}),HM=m=>String(Math.floor(m/60)%24).padStart(2,'0')+':'+String(m%60).padStart(2,'0');
    const over=D.plan.oh&&/^Open now/.test(D.status)&&Date.now()>=D.plan.oh[1],st=dp&&dp.day>day&&ahead?'Planning ahead':over||dp&&dp.day>day&&/^Open now/.test(D.status)?'Closed for the day':dp&&dp.L?D.status.split(' · ')[0]:D.status;
    $('dp-sub').innerHTML=(dp&&dp.L?`<b>${dp.day===day?'Today, ':dayName(dp.day,0,D.tz)==='Tomorrow'?'Tomorrow, ':''}${E(dp.L.replace(/ \d{4}$/,''))}${dp.none?'':` · <span style="white-space:nowrap">${dp.est?'about ':''}${HM(dp.o)}–${HM(dp.c)}</span>`}</b><br>`:'')+`${E(st)} · local time <b>${f({o:{hour:'2-digit',minute:'2-digit'}})}</b>`;};
  hd(dp);
  $('dp-top').innerHTML='';
  const learn=D.learn<3?' Still learning: only a few days recorded so far.':'';
  /* a day they'd planned that is no longer listed as open: say so, with what they had */
  let html=D.miss?`<section class="card"><h2>📌 Your plan for ${E(D.miss.L)}</h2><p class="sub">${E(D.label)} no longer shows as open that day, so check with them before you travel. You had planned: ${D.miss.r.map(r=>E(r[0])).join(', ')}.</p></section>`:'';
  html+=`<section class="card" id="dayplan"></section>`;
  /* every ride in the standard heat map, longest forecast queue first; the first 5, then the rest (Daz, 23 Dec) */
  const mean=h=>{const v=Object.values(h);return v.reduce((a,b)=>a+b,0)/(v.length||1);},live=dp&&dp.day===D.today&&!ahead,
    rs=dp&&dp.rides?dp.rides.slice().sort((a,b)=>mean(b.h)-mean(a.h)).map(r=>[r.n,DayPlan.strip(r,dp)]):!ahead&&D.q.day?D.q.rows.map(([n,k,ra,v])=>[n,HeatMap.map({h:D.q.hours,name:n,ra,fq:D.q.hours.map(h=>v[h])})]):[];
  html+=`<section class="card" id="dp-maps"><h2>⏱️ Queues and availability, hour by hour</h2>`+(rs.length?`<p class="sub">${live?'':`Forecast for ${E(dp&&dp.L?dp.L.replace(/ \d{4}$/,''):D.q.lab)}. `}${HeatMap.key({fc:!HeatMap.begun(dp)})}${learn}</p>`+
    rs.map(([n,m],i)=>`<div class="rb"${i<5?'':' hidden'}><a href="ride.html?p=${encodeURIComponent(D.slug)}&r=${encodeURIComponent(n)}">${E(n)}</a>${m}</div>`).join('')+(rs.length>5?`<button type="button" class="tl-m" id="dp-all">Show all ${rs.length} rides</button>`:''):
    `<p class="sub">${D.q.day?'Not enough queue history yet for a forecast.':'No opening hours are announced for the next 7 days, so there is no queue forecast yet.'}</p>`)+'</section>';
  /* availability: the same ride-by-day heatmap as the attraction page; tap a cell for that day hour by hour */
  html+=D.afc&&D.afc[0]?D.afc[0]:'';
  if(dp.none)html=html.replace(/<section class="card" id="dp-maps">[\s\S]*?<\/section>/,''); /* nothing to forecast without hours */
  $('dp-body').innerHTML=html;
  if($('dp-all'))$('dp-all').onclick=e=>{document.querySelectorAll('#dp-maps .rb[hidden]').forEach(x=>x.hidden=false);e.target.remove();};
  if(D.afc&&D.afc[1])initAfc($('avail-fc'),D.afc[1]);
  $('dayplan').addEventListener('dpl',e=>hd(e.currentTarget._D));
  dayPlan(dp,'',D.slug,dp.day);
}
const want=new URLSearchParams(location.search).get('p'),home=QTHome.get(),visit=QTVisit.get(),next=Object.values(dpPlans.all()).filter(v=>!v.q).sort((a,b)=>a.d<b.d?-1:a.d>b.d?1:b.made-a.made)[0];
if(want&&PARKS.find(x=>x.s===want)){const p=PARKS.find(x=>x.s===want);if(visit&&!DAY()&&(!visit.s||visit.s===want)){QTVisit.set({...visit,s:p.s,l:p.l});history.replaceState(null,'','day.html?p='+encodeURIComponent(want)+'&d='+visit.d);}
  if((!home||home.slug!==want)&&!later(DAY()))QTHome.set(want,p.l,false);render(want);}
else if(visit&&!(home&&home.auto&&!home.plan)){if(visit.s&&PARKS.some(x=>x.s===visit.s))choose(visit.s,false,visit.d);else render(null);} /* the visit they've set, unless they're standing in an attraction today */
else if(home){render(home.slug);}
else if(next&&PARKS.some(x=>x.s===next.s))choose(next.s,true,next.d); /* nothing for today: the plan they have saved */
else{render(null);locate(false);}
"""


def day_planner_page(cfg):
    parks = [{"s": s, "l": p["label"], "c": CHIP_NAME.get(country_of(p), country_of(p)), "k": country_of(p), "lat": p.get("lat"), "lon": p.get("lon")}
             for s, p in sorted(park_info().items(), key=lambda kv: kv[1]["label"].lower())]
    # a small picture with a back button, then where, then when (Daz, 24 Dec)
    hero = '<a class="ch-b" href="index.html" aria-label="Main page" title="Main page">←</a><h1 id="dp-title">Your day</h1>'
    body = f'<style>{MINI_CSS}{CARDS_CSS}{DAYS_CSS}{DAYP_CSS}{DPL_CSS}</style><section class="card"><h2>📍 Where are you going?</h2><div id="dp-where"></div></section><section class="card"><h2>📅 When are you going?</h2><div class="pills" id="dp-days"></div><p class="sub" id="dp-sub"></p></section><div id="dp-top"></div><div id="dp-body"></div>'
    script = ('<script>const PARKS=' + json.dumps(parks, ensure_ascii=False) + ';const NEAR_M=2000;'
              + PROFILE_JS + AFC_JS + DPL_JS + DAYP_JS + '</script>')
    return page("Plan your theme park day: which rides to do first", hero, body, cfg, script, body_class="wide yd",
                desc="Pick a theme park and get a free plan for the day: which rides to head to first and the best time to join each queue, from live queues and our forecast.",
                path="day.html")


def ride_page(cfg):
    hero = ('<div class="ch"><a class="ch-b" id="rd-back" href="index.html" aria-label="Back to the attraction" title="Back to the attraction">←</a>'
            '<div><h1 id="rd-title">Ride</h1><p class="lead" id="rd-sub"></p></div>'
            '<a class="ch-b" id="rd-home" href="day.html" aria-label="Plan my day here" title="Plan my day here">🏠</a></div>')
    body = f'<style>{RIDE_CSS}{DAYP_CSS}{DPL_CSS}{CARDS_CSS}</style><div id="rd-photo"></div><div id="rd"><div class="card"><p class="sub">Loading…</p></div></div>'
    script = f'<script src="{CHART_JS}"></script><script>' + CHART_HELPERS + PROFILE_JS + DPL_JS + RIDE_JS.replace("SITE_ADDRESS", SITE_URL) + '</script>'
    # one address serves every ride, so RIDE_JS sets the title, description and preferred address for the ride being shown
    return page("Ride queue times and availability", hero, body, cfg, script, body_class="wide rp")


def privacy_page(cfg):
    """docs/privacy.html: what the site stores and sends. Keep it true: update it when a page starts using something new.
    Google also asks for this link before the YouTube uploader's sign-in can be switched on."""
    hero = ('<h1>Privacy</h1>'
            '<div class="pills"><a class="pill" href="index.html">← All attractions</a></div>')
    body = f"""<section class="card"><h2>The short version</h2>
<p>Theme Park Clock has no accounts for visitors, no adverts and no tracking cookies. We count how the site is used, but only as anonymous
totals. We don't collect your name, email address or exact location, and we don't sell or share personal data.</p>
<h2 id="counts">What we count</h2>
<p>To see what's useful and what's missing, we add up daily totals: visits, pages and attractions opened, buttons used, the hour, the
country, the type of device (phone, tablet or computer) and the site a visit came from. We also count page errors, and searches here that
find nothing (the words only, so please don't type personal details). There is no cookie or ID, we can't tell one visitor from another, and
we never store your IP address. The totals are kept with Cloudflare and only we can see them.</p>
<p><span></span> <button type="button" class="chipbtn" data-nocount>Don't count my visits</button></p>
<h2>What stays on your device</h2>
<p>Your browser remembers your choices, such as your country, favourite rides, saved plans, visit date, the attraction you picked for the day and, if you
allow it, your last location and drive times. It keeps these on your own device and we can't see them. Clearing this site's data in your
browser removes them.</p>
<h2>Your location</h2>
<p>We only use your location if you allow it, to sort attractions by distance and estimate drive times. To work out a drive time,
your browser sends your position to the free <a href="https://project-osrm.org/" rel="noopener">OSRM</a> route service. We don't receive or keep it.
You can switch location off in your browser's settings at any time.</p>
<h2>Services that deliver the site</h2>
<p>The site is hosted by <a href="https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement" rel="noopener">GitHub</a>
and delivered through <a href="https://www.cloudflare.com/privacypolicy/" rel="noopener">Cloudflare</a>. Fonts come from
<a href="https://policies.google.com/privacy" rel="noopener">Google</a>, and some pages load their charts
from the public library jsDelivr.
Like any website, these services see your IP address when your browser asks them for a page or file. Links to other sites are covered by those sites' own policies.</p>
<h2>YouTube</h2>
<p>We use YouTube API Services for one thing: uploading our own videos to our own channel. That tool doesn't use, collect or store any
information about visitors or viewers. YouTube's use of data is covered by the
<a href="https://policies.google.com/privacy" rel="noopener">Google Privacy Policy</a>.</p>
<h2>Questions</h2>
<p>Leave a comment on our <a href="{YOUTUBE_URL}" rel="noopener">YouTube channel</a>. Last changed 24 December 2026.</p></section>"""
    return page("Privacy · " + cfg.get("site_title", ""), hero, body, cfg, path="privacy.html")


def terms_page(cfg):
    """docs/terms.html: the site's disclaimer as a page of its own, because Google's app setup asks for a terms link."""
    hero = ('<h1>Terms of use</h1>'
            '<div class="pills"><a class="pill" href="index.html">← All attractions</a></div>')
    body = f"""<section class="card"><h2>Using Theme Park Clock</h2>
<p>Theme Park Clock is a free, independent guide to help you plan your day. You're welcome to use it for that.</p>
<h2>A guide only</h2>
<p>Queue times, opening hours, ride availability and forecasts are collected automatically or estimated. They are shared in good faith,
but they may contain errors or be out of date. Always check official sources before you travel.</p>
<p>We accept no responsibility for decisions made using this site or our videos. Nothing here limits any rights you have by law.</p>
<h2>Not affiliated with any attraction</h2>
<p>We are not connected to, or endorsed by, any attraction shown here. Names and trademarks belong to their owners. Parks work hard to
keep every ride running, and our availability figures are there to help you plan, not to criticise.</p>
<h2>Data and photos</h2>
<p>These come from the sources listed at the bottom of every page and remain covered by those sources' own terms and licences.</p>
<h2>Privacy</h2>
<p>See our <a href="privacy.html">privacy page</a>. Last changed 22 December 2026.</p></section>"""
    return page("Terms of use · " + cfg.get("site_title", ""), hero, body, cfg, path="terms.html")


def main():
    cfg = load_config()
    PARK_TZ.update({p["slug"]: p.get("tz") for p in (cfg.get("parks") if isinstance(cfg.get("parks"), list) else [])})
    labels = park_labels()
    days = db.days()
    os.makedirs(os.path.join(OUT, "days"), exist_ok=True)
    # day pages older than the two years of data we keep (db.KEEP_DAYS) are removed too
    _cut = (date.today() - timedelta(days=730)).isoformat()
    for f in glob.glob(os.path.join(OUT, "days", "????-??-??.html")) + glob.glob(os.path.join(OUT, "availability", "????-??-??.html")):
        if os.path.basename(f)[:10] < _cut:
            os.remove(f)
            shutil.rmtree(f[:-5], ignore_errors=True)  # a day page's ride files
    os.makedirs(os.path.join(OUT, "data"), exist_ok=True)

    all_metrics = {d: analyse_day(d, cfg) for d in days}
    # drop auto-added duplicates of configured attractions (e.g. "flamingoland" next to "flamingo-land")
    squash = lambda x: re.sub(r"[^a-z0-9]", "", x.lower())
    mine = {squash(e["slug"]): e["slug"] for e in cfg.get("parks", [])}
    mine.update({squash(e["label"]): e["slug"] for e in cfg.get("parks", [])})
    all_metrics = {d: {k: v for k, v in m.items() if mine.get(squash(k), k) == k} for d, m in all_metrics.items()}
    classify_closures(days, all_metrics, cfg)
    enrich_rides(days, all_metrics, cfg)
    # A park with no rides running in the latest collection is closed right now (the collector
    # only records parks with at least one ride open). The build runs straight after collecting.
    now = datetime.now(timezone.utc)
    for d in days:
        for m in all_metrics[d].values():
            m["open_now"] = (now - datetime.fromisoformat(m["last_ts"])).total_seconds() < 40 * 60
    # each park's own latest day: parks far apart in time zones can be on different dates (Riyadh passes midnight first)
    own_last = {}
    for d in days:
        for slug in all_metrics[d]:
            own_last[slug] = d
    for d in days:
        for slug, m in all_metrics[d].items():
            if d != own_last[slug]:
                m["open_now"] = False
    for slug, d_last in own_last.items():
        m = all_metrics[d_last][slug]
        adv = advertised_hours().get((slug, d_last))
        peak = max((p["open"] for p in m["timeline"]), default=0)
        still_busy = m["timeline"] and m["timeline"][-1]["open"] >= 0.5 * peak  # most rides still running: open late today
        e_tpw = tpw().get(slug, {})
        live = e_tpw.get("live") or {}
        live_at = datetime.fromisoformat(e_tpw["live_ts"]) if e_tpw.get("live_ts") else None
        tpw_shut = bool(live) and not any(v == "OPERATING" for v in live.values()) and live_at is not None and (
            (now - live_at).total_seconds() < 40 * 60 or (adv and adv[4].tzinfo and live_at > adv[4] + timedelta(minutes=15)))
        if m["open_now"] and adv and adv[4].tzinfo and now > adv[4] + timedelta(minutes=20):
            m["open_now"] = False  # Daz's rule: past the advertised close (plus 20 min), the park is closed whatever the feeds say
        if m["open_now"] and not (adv and adv[3].tzinfo and adv[3] <= now <= adv[4]) and frozen_feed(slug, d_last, now):
            m["open_now"] = False  # every reading for 2 hours identical: the feed has frozen (common overnight on Queue-Times)
            m["frozen"] = not adv  # no published hours either, so the page can't say open or closed (Daz, 21 Dec: Petit Prince)
        if m["open_now"] and adv and adv[3].tzinfo and now < adv[3]:
            m["open_now"] = False  # before the advertised opening (early entry for hotel guests etc.): not open to the public yet
        if m["open_now"] and adv and adv[3].tzinfo and datetime.fromisoformat(m["last_ts"]) < adv[3]:
            m["open_now"] = False  # just opened, but the last report is from before opening: no data yet (Daz, 22 Dec)
        if m["open_now"]:
            pc = next((x for x in cfg.get("parks", []) if x["slug"] == slug), {})
            ss = park_schedule_status(slug, pc.get("tz"))
            if ss.get("state") == "closed_today":
                m["open_now"] = False  # the park says it is closed today: feeds left showing rides "open" are stale
            elif not ss.get("known") and not m.get("peak_wait"):
                m["open_now"] = False  # off season (no published hours) and not one queue all day: a stale feed
    for d in days:
        prev_day, next_day = day_steps(d, days)
        with open(os.path.join(OUT, "days", f"{d}.html"), "w", encoding="utf-8") as f:
            f.write(day_page(d, all_metrics[d], labels, cfg, prev_day, next_day, days, all_metrics))
        write_ride_heat(d, all_metrics[d], days, all_metrics)
    os.makedirs(os.path.join(OUT, "availability"), exist_ok=True)
    for d in days:
        prev_day, next_day = day_steps(d, days)
        html_out = day_page(d, all_metrics[d], labels, cfg, prev_day, next_day, days, all_metrics, avail=True)
        with open(os.path.join(OUT, "availability", f"{d}.html"), "w", encoding="utf-8") as f:
            f.write(html_out)
    info = park_info()
    fcs = {}
    for slug, p in info.items():
        f = forecast_park(slug, country_of(p), days, all_metrics, cfg)
        f["label"] = p["label"]
        fcs[slug] = f
    os.makedirs(os.path.join(OUT, "forecast"), exist_ok=True)
    with open(os.path.join(OUT, "forecast", "index.html"), "w", encoding="utf-8") as f:
        f.write(forecast_page(fcs, info, labels, cfg))
    os.makedirs(os.path.join(OUT, "parks"), exist_ok=True)
    for f in glob.glob(os.path.join(OUT, "parks", "*.html")):  # drop pages for attractions no longer tracked
        if os.path.basename(f)[:-5] not in info:
            os.remove(f)
    for slug, p in info.items():
        with open(os.path.join(OUT, "parks", f"{slug}.html"), "w", encoding="utf-8") as f:
            f.write(park_page(slug, p["label"], days, all_metrics, info, labels, cfg, fcs.get(slug)))
    if days:
        for name, html_out in zip(("days/today.html", "availability/index.html"), today_page(days, all_metrics, labels, cfg, fcs)):
            with open(os.path.join(OUT, name), "w", encoding="utf-8") as f:
                f.write(html_out)
    write_ride_order(days, all_metrics)
    write_forecast_days(days, all_metrics, fcs, labels, cfg)  # after the attraction pages, which add weather and availability to fcs
    with open(os.path.join(OUT, "index.html"), "w", encoding="utf-8") as f:
        f.write(index_page(days, all_metrics, labels, cfg))
    os.makedirs(os.path.join(OUT, "rides"), exist_ok=True)
    for slug in info:
        with open(os.path.join(OUT, "rides", f"{slug}.json"), "w", encoding="utf-8") as f:
            json.dump(ride_history(slug, days, all_metrics, cfg), f, separators=(",", ":"))
    with open(os.path.join(OUT, "privacy.html"), "w", encoding="utf-8") as f:
        f.write(privacy_page(cfg))
    with open(os.path.join(OUT, "terms.html"), "w", encoding="utf-8") as f:
        f.write(terms_page(cfg))
    with open(os.path.join(OUT, "ride.html"), "w", encoding="utf-8") as f:
        f.write(ride_page(cfg))
    os.makedirs(os.path.join(OUT, "day"), exist_ok=True)
    counts = {}
    for slug, p in info.items():
        D = day_data(slug, p, days, all_metrics, cfg)
        counts[slug] = D.pop("nr")
        with open(os.path.join(OUT, "day", f"{slug}.json"), "w", encoding="utf-8") as f:
            json.dump(D, f, separators=(",", ":"), ensure_ascii=False)
    with open(os.path.join(OUT, "day", "ahead.json"), "w", encoding="utf-8") as f:
        json.dump(visit_days(fcs, counts, days, all_metrics), f, separators=(",", ":"), ensure_ascii=False)
    with open(os.path.join(OUT, "day.html"), "w", encoding="utf-8") as f:
        f.write(day_planner_page(cfg))

    with open(os.path.join(OUT, "data", "daily_summary.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["date", "weekday", "park", "avg_wait", "peak_wait", "peak_time", "quiet_hour", "busy_hour",
                    "busiest_ride", "rides_with_downtime", "downtime_minutes", "temp_min", "temp_max",
                    "rain_mm", "wind_max_ms"])
        for d in days:
            for park, m in sorted(all_metrics[d].items()):
                w.writerow([d, date.fromisoformat(d).strftime("%A"), labels.get(park, park), m["avg_wait"],
                            m["peak_wait"], m["peak_time"], m["quiet_hour"], m["busy_hour"], m["busiest_ride"],
                            m["rides_with_downtime"], m["total_downtime_min"], m["temp_min"], m["temp_max"],
                            m["rain_mm"], m["wind_max"]])
    write_search_files(info, days, all_metrics)
    with open(os.path.join(OUT, "parks.json"), "w", encoding="utf-8") as f:  # names for the usage dashboard
        json.dump({s: p["label"] for s, p in sorted(info.items())}, f, ensure_ascii=False, separators=(",", ":"))
    open(os.path.join(OUT, ".nojekyll"), "w").close()
    with open(os.path.join(OUT, "version.json"), "w", encoding="utf-8") as f:
        json.dump({"build": BUILD_ID}, f)
    with open(os.path.join(OUT, "manifest.webmanifest"), "w", encoding="utf-8") as f:
        json.dump(MANIFEST, f, indent=1)
    for n in ("icon.svg", "icon-180.png", "icon-192.png", "icon-512.png", "og-image.png"):
        shutil.copyfile(os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", n),
                        os.path.join(OUT, "favicon.svg" if n == "icon.svg" else n))
    print(f"Built {len(days)} day page(s) into docs/")


if __name__ == "__main__":
    main()
