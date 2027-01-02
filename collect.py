#!/usr/bin/env python3
"""Collect live queue times (Queue-Times.com) and weather (MET Norway) for each park.

Run every 10-15 minutes. Adds one reading per ride and one weather reading per park to the
SQLite database data/parks.db (see db.py), dated by the park's local date. Only open parks are recorded.
Standard library only, so it runs anywhere with Python 3.9+.
"""
import csv
import db  # readings go into data/parks.db
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import urllib.error
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
CACHE_FILE = os.path.join(DATA, "cache", "met_cache.json")
CLOSED_WEATHER_HOURS = 6  # how often the week's weather is refreshed for a park that is shut
CLOSED_WEATHER_PER_RUN = 15
PARKS_CACHE = os.path.join(DATA, "cache", "parks_resolved.json")
POLL_STATE = os.path.join(DATA, "cache", "poll_state.json")
OPEN_MARGIN_MIN = 60    # start checking a park this long before its advertised opening...
CLOSE_MARGIN_MIN = 30   # ...and stop this long after its advertised closing (the site treats it as closed
                        # 20 minutes after closing, whatever the feeds say)
NO_HOURS_CHECK_MIN = 115  # a park that publishes no hours at all is checked every 2 hours until it opens

QT_PARKS = "https://queue-times.com/parks.json"
QT_QUEUE = "https://queue-times.com/parks/{id}/queue_times.json"
TPW_URL = "https://api.themeparks.wiki/v1/entity/{id}/{what}"
TPW_CACHE = os.path.join(DATA, "cache", "themeparks_wiki.json")
MET_URL = "https://api.met.no/weatherapi/locationforecast/2.0/compact?lat={lat:.4f}&lon={lon:.4f}"

COUNTRY_TZ = {
    "United Kingdom": "Europe/London", "England": "Europe/London",
    "France": "Europe/Paris", "Netherlands": "Europe/Amsterdam",
    "Germany": "Europe/Berlin", "Belgium": "Europe/Brussels",
    "Denmark": "Europe/Copenhagen", "Spain": "Europe/Madrid", "Italy": "Europe/Rome",
    "Sweden": "Europe/Stockholm", "Norway": "Europe/Oslo", "Poland": "Europe/Warsaw", "Scotland": "Europe/London", "Wales": "Europe/London", "Northern Ireland": "Europe/London",
}

QUEUE_FIELDS = ["ts_utc", "local_time", "park", "land", "ride_id", "ride", "is_open", "wait_minutes"]
WEATHER_FIELDS = ["ts_utc", "local_time", "park", "temp_c", "precip_mm_next_1h", "wind_ms", "cloud_pct", "symbol"]


def load_config():
    with open(os.path.join(ROOT, "config.json"), encoding="utf-8") as f:
        return json.load(f)


_LIVE = {}  # ThemeParks.wiki live data is used twice per run (queues and ride status): fetch it once
_LAST_CALL = {}
PAUSE_SECONDS = 0.5  # gap between requests to the same website, to go easy on the free services


_CALLS = [0]
HOSTS = {}  # per website: {"day", "calls", "paused_until"}; saved in poll_state.json under "_hosts"
DAILY_CAP = 8000  # safety net per website per day; a normal day is well under this


class Backoff(Exception):
    pass


def polite_pause(url):
    """Space out requests, and stay away from a website that has told us to slow down."""
    host = urllib.parse.urlsplit(url).netloc
    h = HOSTS.setdefault(host, {})
    today = datetime.now(timezone.utc).date().isoformat()
    if h.get("day") != today:
        h["day"], h["calls"] = today, 0
    if h.get("paused_until", 0) > time.time():
        raise Backoff(f"{host} asked us to slow down; paused until "
                      f"{datetime.fromtimestamp(h['paused_until'], timezone.utc):%H:%M} UTC")
    if h["calls"] >= DAILY_CAP:
        raise Backoff(f"{host}: daily cap of {DAILY_CAP} requests reached")
    h["calls"] += 1
    _CALLS[0] += 1
    wait = _LAST_CALL.get(host, 0) + PAUSE_SECONDS - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    _LAST_CALL[host] = time.monotonic()


def note_refusal(url, e):
    """429 (too many requests) or 503 (overloaded): leave that website alone for a while, as long as it
    asks (Retry-After) or 30 minutes, doubling while it keeps refusing (up to 6 hours)."""
    if e.code not in (429, 503):
        return
    h = HOSTS.setdefault(urllib.parse.urlsplit(url).netloc, {})
    try:
        asked = int(e.headers.get("Retry-After", ""))
    except ValueError:
        asked = 0
    pause = min(6 * 3600, max(asked, 1800 * 2 ** h.get("strikes", 0)))
    h["strikes"] = h.get("strikes", 0) + 1
    h["paused_until"] = time.time() + pause
    print(f"{urllib.parse.urlsplit(url).netloc} answered {e.code}: pausing it for {pause // 60} minutes", file=sys.stderr)


def http_json(url, headers=None):
    if url in _LIVE:
        return _LIVE[url]
    polite_pause(url)
    req = urllib.request.Request(url, headers=headers or {"User-Agent": "park-dashboards/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            out = json.load(r), dict(r.headers)
    except urllib.error.HTTPError as e:
        note_refusal(url, e)
        raise
    if url.endswith("/live"):
        _LIVE[url] = out
    return out


def slugify(name):
    s = "".join(c.lower() if c.isalnum() else "-" for c in name)
    while "--" in s:
        s = s.replace("--", "-")
    return s.strip("-")


def resolve_parks(cfg):
    """Match config entries (plus whole countries) to Queue-Times park IDs."""
    groups, _ = http_json(QT_PARKS)
    all_parks = [p for g in groups for p in g.get("parks", [])]
    # keep Queue-Times' whole park list (name, country, id) so we can see which parks it covers without fetching it again
    try:
        os.makedirs(os.path.join(DATA, "cache"), exist_ok=True)
        with open(os.path.join(DATA, "cache", "qt_parks.json"), "w", encoding="utf-8") as f:
            json.dump([{"id": p["id"], "name": p["name"], "country": p.get("country"), "group": g.get("name")}
                       for g in groups for p in g.get("parks", [])], f, indent=0)
    except OSError:
        pass
    chosen, seen = [], set()

    for entry in cfg.get("parks", []):
        cands = all_parks
        if entry.get("country"):
            cands = [p for p in cands if p.get("country") == entry["country"]]
        cands = [p for p in cands
                 if all(m in p["name"].lower() for m in entry.get("match", []))
                 and (not entry.get("match_any") or any(m in p["name"].lower() for m in entry["match_any"]))
                 and not any(x in p["name"].lower() for x in entry.get("exclude", []))]
        if not cands:
            if entry.get("tpw_id"):
                rec = _tpw_park_record(entry)
                if rec:
                    chosen.append(rec)
                    continue
            print(f"WARNING: no Queue-Times park matches '{entry['label']}' - skipped. "
                  f"Run list_parks.py to see what is available.", file=sys.stderr)
            continue
        p = cands[0]
        if p["id"] in seen:
            continue
        seen.add(p["id"])
        rec = {**_park_record(p), "slug": entry["slug"], "label": entry["label"]}
        rec["tz"] = entry.get("tz") or rec["tz"]  # Queue-Times has the wrong zone for a few (Six Flags Mexico on Toronto time)
        chosen.append(rec)

    for country in cfg.get("include_all_parks_in_countries", []):
        for p in all_parks:
            sq = lambda x: re.sub(r"[^a-z0-9]", "", x.lower())
            if any(sq(c["label"]) == sq(p["name"]) or sq(c["slug"]) == sq(p["name"]) for c in chosen):
                continue
            if p.get("country") == country and p["id"] not in seen:
                seen.add(p["id"])
                chosen.append({**_park_record(p), "slug": slugify(p["name"]), "label": p["name"]})
    return chosen


def _tpw_park_record(entry):
    """A park Queue-Times doesn't cover: take its location from ThemeParks.wiki and its queues from there too."""
    try:
        e, _ = http_json(TPW_URL.format(id=entry["tpw_id"], what="").rstrip("/"))
    except Exception as ex:
        print(f"WARNING: ThemeParks.wiki lookup failed for {entry['label']}: {ex}", file=sys.stderr)
        return None
    loc = e.get("location") or {}
    if loc.get("latitude") is None:
        return None
    return {"id": None, "source": "tpw", "tpw_id": entry["tpw_id"], "qt_name": "", "country": entry.get("country", ""),
            "lat": float(loc["latitude"]), "lon": float(loc["longitude"]),
            "tz": e.get("timezone") or COUNTRY_TZ.get(entry.get("country", ""), "Europe/London"),
            "slug": entry["slug"], "label": entry["label"], **({"shows": False} if entry.get("shows") is False else {})}


RESORTS = {}  # ThemeParks.wiki park id -> its resort's id, for resorts with several of our parks


def load_resorts(state, ids):
    """Disney World, Universal Orlando and the like: one call for the resort returns every park in it.
    The list of resorts is refreshed once a day (one request)."""
    today = datetime.now(timezone.utc).date().isoformat()
    r = state.get("_resorts") or {}
    if r.get("date") != today:
        try:
            dest, _ = http_json("https://api.themeparks.wiki/v1/destinations")
            mine = set(ids)
            r = {"date": today, "map": {p["id"]: d["id"] for d in dest.get("destinations", [])
                                        if sum(p2["id"] in mine for p2 in d.get("parks", [])) > 1
                                        for p in d.get("parks", []) if p["id"] in mine}}
            state["_resorts"] = r
        except Exception as e:
            print(f"ThemeParks.wiki resort list failed: {e}", file=sys.stderr)
    RESORTS.update(r.get("map", {}))


def tpw_live(tpw_id):
    """A park's live data from ThemeParks.wiki, fetched for the whole resort when it shares one with other parks."""
    dest = RESORTS.get(tpw_id)
    if not dest:
        return http_json(TPW_URL.format(id=tpw_id, what="live"))[0]
    data, _ = http_json(TPW_URL.format(id=dest, what="live"))
    return {"liveData": [x for x in data.get("liveData", []) if x.get("parkId") == tpw_id]}


def fetch_tpw_rides(tpw_id, shows=True):
    """Live queue times from ThemeParks.wiki in the same shape as Queue-Times rides (no lands).
    shows=False (config "shows": false) leaves shows out, for feeds that list every show and character meet with no real queue."""
    data = tpw_live(tpw_id)
    rides = []
    for x in data.get("liveData", []):
        if x.get("entityType") not in (("ATTRACTION", "SHOW") if shows else ("ATTRACTION",)):
            continue
        wait = ((x.get("queue") or {}).get("STANDBY") or {}).get("waitTime")
        rides.append(("", {"id": x.get("id"), "name": x.get("name", ""), "is_open": x.get("status") == "OPERATING",
                           "wait_time": wait or 0}))
    return rides


def _park_record(p):
    return {
        "id": p["id"], "qt_name": p["name"], "country": p.get("country", ""),
        "lat": float(p["latitude"]), "lon": float(p["longitude"]),
        "tz": p.get("timezone") or COUNTRY_TZ.get(p.get("country", ""), "Europe/London"),
    }


def get_parks(cfg):
    """Resolve park IDs at most once a day, or straight away when the park list in config.json changes."""
    sig = json.dumps([cfg.get("parks", []), cfg.get("include_all_parks_in_countries", [])], sort_keys=True)
    try:
        with open(PARKS_CACHE, encoding="utf-8") as f:
            cached = json.load(f)
        if (cached.get("date") == datetime.now(timezone.utc).date().isoformat() and cached.get("parks")
                and cached.get("config") == sig and os.path.exists(os.path.join(DATA, "cache", "qt_parks.json"))):
            return cached["parks"]
    except (OSError, ValueError):
        pass
    parks = resolve_parks(cfg)
    os.makedirs(os.path.dirname(PARKS_CACHE), exist_ok=True)
    with open(PARKS_CACHE, "w", encoding="utf-8") as f:
        json.dump({"date": datetime.now(timezone.utc).date().isoformat(), "config": sig, "parks": parks}, f, indent=1)
    return parks


def fetch_rides(park_id):
    data, _ = http_json(QT_QUEUE.format(id=park_id))
    rides = []
    for land in data.get("lands", []):
        for r in land.get("rides", []):
            rides.append((land.get("name", ""), r))
    for r in data.get("rides", []):
        rides.append(("", r))
    return rides


def load_cache():
    try:
        with open(CACHE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_cache(cache):
    os.makedirs(os.path.dirname(CACHE_FILE), exist_ok=True)
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(cache, f)


# MET Norway symbol names, grouped into the few kinds of weather shown on the crowd forecast
SKY = [("thunder", "storm"), ("sleet", "sleet"), ("snow", "snow"), ("rain", "rain"), ("fog", "fog"),
       ("partlycloudy", "partly"), ("cloudy", "cloudy"), ("fair", "fair"), ("clearsky", "sun")]
WET = ("storm", "sleet", "snow", "rain")


def daily_weather(ts, tz):
    """{date: [kind of weather, highest temperature]} for each day of a MET Norway forecast, between 09:00 and
    18:00 park time. A day counts as wet when at least a quarter of those hours are."""
    zone, hours, temps = ZoneInfo(tz), {}, {}
    for t in ts:
        start, data = datetime.fromisoformat(t["time"].replace("Z", "+00:00")), t["data"]
        n = 1 if "next_1_hours" in data else 6 if "next_6_hours" in data else 0
        code = data.get(f"next_{n}_hours", {}).get("summary", {}).get("symbol_code", "")
        kind = next((k for name, k in SKY if name in code), None)
        for i in range(n):  # the forecast is hourly for the first days, then six hours at a time
            loc = (start + timedelta(hours=i)).astimezone(zone)
            if kind and 9 <= loc.hour < 18:
                hours.setdefault(loc.date().isoformat(), {})[loc.hour] = kind
        loc, temp = start.astimezone(zone), data.get("instant", {}).get("details", {}).get("air_temperature")
        if temp is not None and 9 <= loc.hour <= 18:
            temps.setdefault(loc.date().isoformat(), []).append(temp)
    out = {}
    for d, by in hours.items():
        kinds = list(by.values())
        wet = [k for k in kinds if k in WET]
        pick = wet if len(wet) * 4 >= len(kinds) else [k for k in kinds if k not in WET]
        out[d] = [max(sorted(set(pick)), key=pick.count), round(max(temps[d])) if d in temps else None]
    return out


def crowd_weather(ts, tz):
    """{date: [mm of rain between 09:00 and 18:00, highest temperature, strongest wind in m/s]} from a MET Norway forecast,
    for the crowd forecast (weather_factor in build.py). Only days with at least six of those hours are given."""
    zone, days = ZoneInfo(tz), {}
    for t in ts:
        start, data = datetime.fromisoformat(t["time"].replace("Z", "+00:00")), t["data"]
        n = 1 if "next_1_hours" in data else 6 if "next_6_hours" in data else 0
        mm = data.get(f"next_{n}_hours", {}).get("details", {}).get("precipitation_amount")
        for i in range(n):
            loc = (start + timedelta(hours=i)).astimezone(zone)
            if mm is not None and 9 <= loc.hour < 18:
                days.setdefault(loc.date().isoformat(), ({}, [], []))[0][loc.hour] = mm / n
        loc, now = start.astimezone(zone), data.get("instant", {}).get("details", {})
        if 9 <= loc.hour <= 18:
            _, temps, winds = days.setdefault(loc.date().isoformat(), ({}, [], []))
            if now.get("air_temperature") is not None:
                temps.append(now["air_temperature"])
            if now.get("wind_speed") is not None:
                winds.append(now["wind_speed"])
    return {d: [round(sum(r.values()), 1), max(t, default=None), max(w, default=None)] for d, (r, t, w) in days.items() if len(r) >= 6}


def keep_crowd_weather(old, new, now_local):
    """Bring the saved crowd weather up to date. Days to come take the newest forecast. Today's is fixed from 09:00, and days gone
    keep theirs, so the accuracy figures judge forecasts by what was known that morning."""
    today, out = now_local.date().isoformat(), dict(old or {})
    for d, w in new.items():
        if d > today or d == today and (now_local.hour < 9 or d not in out):
            out[d] = w
    # ordinary weather is left out once the day has gone (build.py treats a missing day as ordinary), to keep the file small
    marked = lambda w: w[0] > 1 or w[1] is not None and not 3 <= w[1] < 32 or w[2] is not None and w[2] > 12  # as weather_kinds in build.py
    cut = (now_local.date() - timedelta(days=400)).isoformat()
    return {d: w for d, w in out.items() if d >= today or d >= cut and marked(w)}


def refresh_closed_weather(parks, cfg, cache, now, done):
    """Keep the week's weather for parks that weren't checked this run, a few at a time and every 6 hours each."""
    old = lambda p: cache.get(f"{p['lat']:.4f},{p['lon']:.4f}", {})
    age = lambda p: now.timestamp() - old(p).get("fetched", 0) if "days" in old(p) else float("inf")
    todo = sorted((p for p in parks if p["slug"] not in done and age(p) >= CLOSED_WEATHER_HOURS * 3600), key=age, reverse=True)
    for park in todo[:CLOSED_WEATHER_PER_RUN]:
        try:
            fetch_weather(park, cfg, cache, now)
        except Exception as e:
            print(f"{park['label']}: weather forecast failed: {e}", file=sys.stderr)


def fetch_weather(park, cfg, cache, now):
    """MET Norway locationforecast, honouring Expires / If-Modified-Since as their terms require."""
    key = f"{park['lat']:.4f},{park['lon']:.4f}"
    entry = cache.get(key)
    min_age = cfg.get("weather_min_refresh_minutes", 30) * 60
    if entry:
        fresh_until = max(entry.get("expires", 0), entry.get("fetched", 0) + min_age)
        if now.timestamp() < fresh_until:
            return entry["data"]

    ua = f"{cfg.get('user_agent_app', 'park-dashboards/1.0')} {cfg.get('contact_for_met_norway', '')}".strip()
    headers = {"User-Agent": ua}
    if entry and entry.get("last_modified") and "crowd" in entry:
        headers["If-Modified-Since"] = entry["last_modified"]
    req = urllib.request.Request(MET_URL.format(lat=park["lat"], lon=park["lon"]), headers=headers)
    polite_pause(req.full_url)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.load(r)
            hdrs = r.headers
    except urllib.error.HTTPError as e:
        note_refusal(req.full_url, e)
        if e.code == 304 and entry:
            entry["fetched"] = now.timestamp()
            exp = e.headers.get("Expires")
            if exp:
                entry["expires"] = parsedate_to_datetime(exp).timestamp()
            return entry["data"]
        raise

    ts = data["properties"]["timeseries"]
    # use the forecast step closest to now
    best = min(ts, key=lambda t: abs(datetime.fromisoformat(t["time"].replace("Z", "+00:00")) - now))
    inst = best["data"]["instant"]["details"]
    n1 = best["data"].get("next_1_hours", {})
    summary = {
        "temp_c": inst.get("air_temperature"),
        "wind_ms": inst.get("wind_speed"),
        "cloud_pct": inst.get("cloud_area_fraction"),
        "precip_mm_next_1h": n1.get("details", {}).get("precipitation_amount"),
        "symbol": n1.get("summary", {}).get("symbol_code", ""),
    }
    try:
        week = daily_weather(ts, park["tz"])
    except Exception as e:  # the current weather still counts if the days ahead can't be read
        print(f"{park['label']}: weather for the week failed: {e}", file=sys.stderr)
        week = {}
    now_local = now.astimezone(ZoneInfo(park["tz"]))
    try:
        crowd = keep_crowd_weather((entry or {}).get("crowd"), crowd_weather(ts, park["tz"]), now_local)
    except Exception as e:
        print(f"{park['label']}: weather for the crowd forecast failed: {e}", file=sys.stderr)
        crowd = (entry or {}).get("crowd") or {}
    today = now_local.date().isoformat()
    kept = {d: w for d, w in ((entry or {}).get("days") or {}).items() if d == today}  # after 18:00 today has left the forecast
    exp = hdrs.get("Expires")
    cache[key] = {
        "data": summary,
        "days": {**kept, **week},
        "crowd": crowd,
        "fetched": now.timestamp(),
        "expires": parsedate_to_datetime(exp).timestamp() if exp else 0,
        "last_modified": hdrs.get("Last-Modified", ""),
    }
    return summary


def refresh_themeparks_wiki(cfg, parks, now, checked=None):
    """ThemeParks.wiki: full ride catalogue (with type), advertised opening hours and live ride status.

    Queue-Times only lists the rides that are part of today's operation, so closed coasters such as
    Galactica in winter never appear there. ThemeParks.wiki lists every attraction, flags restaurants
    and refurbishments, and publishes each park's schedule. Catalogue and schedule refresh daily;
    live status refreshes every run. Any failure leaves the previous data in place.
    """
    ids = {e["slug"]: e["tpw_id"] for e in cfg.get("parks", []) if e.get("tpw_id")}
    try:
        with open(TPW_CACHE, encoding="utf-8") as f:
            cache = json.load(f)
    except (OSError, ValueError):
        cache = {}
    today = now.date().isoformat()
    hours = {}
    for r in db.hours_rows():
        hours[(r["park"], r["date"])] = r
    budget = [100]  # ride-detail lookups per run, across all parks (each ride is looked up once, ever)
    for park in parks:
        tid = ids.get(park["slug"])
        if not tid:
            continue
        entry = cache.setdefault(park["slug"], {"id": tid})
        try:
            if entry.get("catalogue_date") != today or entry.get("id") != tid:
                kids, _ = http_json(TPW_URL.format(id=tid, what="children"))
                entry["catalogue"] = [{"name": c["name"], "type": c.get("entityType", ""),
                                       "lat": (c.get("location") or {}).get("latitude"),
                                       "lon": (c.get("location") or {}).get("longitude")} for c in kids.get("children", [])
                                      if park.get("shows", True) or c.get("entityType") != "SHOW"]
                entry["ids"] = {c["name"]: c["id"] for c in kids.get("children", []) if c.get("entityType") == "ATTRACTION"}
                sched, _ = http_json(TPW_URL.format(id=tid, what="schedule"))
                entry["schedule"] = [{"date": x["date"], "type": x.get("type", ""), "open": x.get("openingTime", ""),
                                      "close": x.get("closingTime", "")} for x in sched.get("schedule", [])]
                entry["catalogue_date"], entry["id"] = today, tid
            # ride details (minimum height, ride or show) for thrill / family filters: fetched once per ride,
            # a few per run so the first fill is spread out
            details = entry.setdefault("details", {})
            kids_ids = entry.get("ids", {})
            for name, eid in list(kids_ids.items()):
                if budget[0] <= 0:
                    break
                if name in details:
                    continue
                try:
                    dd, _ = http_json(f"https://api.themeparks.wiki/v1/entity/{eid}")
                    details[name] = {"min_height": dd.get("minimumHeight"), "kind": dd.get("attractionType", "")}
                except Exception:
                    details[name] = {}
                budget[0] -= 1
            if checked is None or park["slug"] in checked:  # parks not checked this run (closed) keep their last status
                live = tpw_live(tid)
                entry["live"] = {x["name"]: x.get("status", "") for x in live.get("liveData", [])
                                 if x.get("entityType") in (("ATTRACTION", "SHOW") if park.get("shows", True) else ("ATTRACTION",))}
                entry["live_ts"] = now.isoformat()
        except Exception as e:
            print(f"{park['label']}: ThemeParks.wiki fetch failed: {e}", file=sys.stderr)
        # keep a permanent record of advertised hours, so past days can be compared with them
        for x in entry.get("schedule", []):
            if x["type"] == "OPERATING" and x["date"] <= today:
                hours[(park["slug"], x["date"])] = {"park": park["slug"], "date": x["date"],
                                                    "open": x["open"], "close": x["close"]}
    os.makedirs(os.path.dirname(TPW_CACHE), exist_ok=True)
    with open(TPW_CACHE, "w", encoding="utf-8") as f:
        json.dump(cache, f, indent=1)
    db.save_hours(v for _, v in sorted(hours.items()))


def due_parks(parks, now):
    """Which parks to check this run, so we don't keep asking the services about parks that are shut.

    - A park with published hours today is checked from an hour before opening to half an hour after
      closing. Outside that, and on days it's closed, it isn't checked at all.
    - A park that publishes no hours, or not today's though its feed is known to miss some, is checked every run while open, otherwise every 2 hours.
    """
    try:
        with open(TPW_CACHE, encoding="utf-8") as f:
            tpw = json.load(f)
    except (OSError, ValueError):
        tpw = {}
    try:
        with open(POLL_STATE, encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}
    due = []
    cfg = load_config()
    hand = cfg.get("opening_hours") or {}
    fed = {e["slug"] for e in cfg.get("parks", []) if e.get("tpw_id")}
    patchy = set(cfg.get("patchy_hours") or [])  # their feed leaves out days they open, so a missing day isn't a closed one
    for park in parks:
        st = state.get(park["slug"], {})
        last = datetime.fromisoformat(st["checked"]) if st.get("checked") else None
        sched = (tpw.get(park["slug"]) or {}).get("schedule") or []
        today = now.astimezone(ZoneInfo(park["tz"])).date().isoformat()
        listed = any(x.get("date") == today and x.get("type") == "OPERATING" for x in sched)
        by_hand = (hand.get(park["slug"]) or {}).get(today) if not park.get("tpw_id") and park["slug"] not in fed else None
        if by_hand:  # no source of hours at all: go by the hours entered in config.json (Beto Carrero's feed says open all night)
            zone = ZoneInfo(park["tz"])
            o, c = (datetime.fromisoformat(f"{today}T{x}").replace(tzinfo=zone) for x in by_hand)
            c += timedelta(days=int(c <= o))
            if o - timedelta(minutes=OPEN_MARGIN_MIN) <= now <= c + timedelta(minutes=CLOSE_MARGIN_MIN):
                due.append(park)
            continue
        if not sched or park["slug"] in patchy and not listed:
            if st.get("open") or last is None or (now - last).total_seconds() >= NO_HOURS_CHECK_MIN * 60:
                due.append(park)
            continue
        t = now.timestamp()
        for x in sched:
            if x.get("date") != today or x.get("type") != "OPERATING":
                continue
            try:
                o, c = datetime.fromisoformat(x["open"]).timestamp(), datetime.fromisoformat(x["close"]).timestamp()
            except (KeyError, ValueError):
                continue
            if o - OPEN_MARGIN_MIN * 60 <= t <= c + CLOSE_MARGIN_MIN * 60:
                due.append(park)
                break
    return due, state


def save_poll_state(state):
    os.makedirs(os.path.dirname(POLL_STATE), exist_ok=True)
    with open(POLL_STATE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1, sort_keys=True)


def main():
    cfg = load_config()
    if "CHANGE-ME" in cfg.get("contact_for_met_norway", ""):
        print("WARNING: set contact_for_met_norway in config.json - MET Norway requires a contact in the User-Agent.",
              file=sys.stderr)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    parks = get_parks(cfg)
    cache = load_cache()
    recorded, weathered = 0, set()
    due, state = due_parks(parks, now)
    HOSTS.update(state.get("_hosts", {}))
    load_resorts(state, [e["tpw_id"] for e in cfg.get("parks", []) if e.get("tpw_id")])

    for park in due:
        try:
            rides = fetch_tpw_rides(park["tpw_id"], park.get("shows", True)) if park.get("source") == "tpw" else fetch_rides(park["id"])
        except Exception as e:  # one park failing should not stop the rest
            print(f"{park['label']}: queue fetch failed: {e}", file=sys.stderr)
            continue
        is_open = any(r.get("is_open") for _, r in rides)
        state[park["slug"]] = {"checked": now.isoformat(), "open": is_open}
        if not is_open:
            continue  # park closed right now

        local = now.astimezone(ZoneInfo(park["tz"]))
        day = local.date().isoformat()
        hhmm = local.strftime("%H:%M")
        rows = [{
            "ts_utc": now.isoformat(), "local_time": hhmm, "park": park["slug"],
            "land": land, "ride_id": r.get("id"), "ride": r.get("name", ""),
            "is_open": int(bool(r.get("is_open"))), "wait_minutes": r.get("wait_time") or 0,
        } for land, r in rides]
        db.add_queues(day, rows)

        try:
            w = fetch_weather(park, cfg, cache, now)
            db.add_weather(day, [{"ts_utc": now.isoformat(), "local_time": hhmm, "park": park["slug"], **w}])
        except Exception as e:
            print(f"{park['label']}: weather fetch failed: {e}", file=sys.stderr)
        weathered.add(park["slug"])
        recorded += 1

    refresh_closed_weather(parks, cfg, cache, now, weathered)
    save_cache(cache)
    refresh_themeparks_wiki(cfg, parks, now, {p["slug"] for p in due})
    for h in HOSTS.values():  # a clean run clears earlier strikes
        if h.get("paused_until", 0) < time.time() - 3600:
            h.pop("strikes", None)
    state["_hosts"] = HOSTS
    save_poll_state(state)
    print(f"{now.isoformat()}: checked {len(due)} of {len(parks)} park(s), recorded {recorded} open, "
          f"{_CALLS[0]} web requests")
    try:  # freely licensed ride photos from Wikimedia, a few parks per run, each park again after a week
        import photos
        photos.update(cfg, budget_s=90)
    except Exception as e:
        print(f"photos: skipped: {e}", file=sys.stderr)
    for step in (lambda: photos.fetch_picked(budget_s=150),  # the hand-picked ones in ride_photos.json
                 lambda: photos.find_new(cfg),  # rides on the live list with no photo yet
                 photos.tidy):
        try:
            step()
        except Exception as e:
            print(f"photos: {e}", file=sys.stderr)


if __name__ == "__main__":
    main()
