#!/usr/bin/env python3
"""Collect live queue times (Queue-Times.com) and weather (MET Norway) for each park.

Run every 10-15 minutes. Appends rows to dated CSV files:
  data/queues/YYYY-MM-DD.csv   one row per ride per sample
  data/weather/YYYY-MM-DD.csv  one row per park per sample
Dates are the park's local date. Only open parks are recorded.
Standard library only, so it runs anywhere with Python 3.9+.
"""
import csv
import json
import os
import re
import sys
import urllib.request
import urllib.error
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
CACHE_FILE = os.path.join(DATA, "cache", "met_cache.json")
PARKS_CACHE = os.path.join(DATA, "cache", "parks_resolved.json")

QT_PARKS = "https://queue-times.com/parks.json"
QT_QUEUE = "https://queue-times.com/parks/{id}/queue_times.json"
TPW_URL = "https://api.themeparks.wiki/v1/entity/{id}/{what}"
TPW_CACHE = os.path.join(DATA, "cache", "themeparks_wiki.json")
HOURS_FILE = os.path.join(DATA, "hours.csv")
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


def http_json(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {"User-Agent": "park-dashboards/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r), dict(r.headers)


def slugify(name):
    s = "".join(c.lower() if c.isalnum() else "-" for c in name)
    while "--" in s:
        s = s.replace("--", "-")
    return s.strip("-")


def resolve_parks(cfg):
    """Match config entries (plus whole countries) to Queue-Times park IDs."""
    groups, _ = http_json(QT_PARKS)
    all_parks = [p for g in groups for p in g.get("parks", [])]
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
        chosen.append({**_park_record(p), "slug": entry["slug"], "label": entry["label"]})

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
            "slug": entry["slug"], "label": entry["label"]}


def fetch_tpw_rides(tpw_id):
    """Live queue times from ThemeParks.wiki in the same shape as Queue-Times rides (no lands)."""
    data, _ = http_json(TPW_URL.format(id=tpw_id, what="live"))
    rides = []
    for x in data.get("liveData", []):
        if x.get("entityType") not in ("ATTRACTION", "SHOW"):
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
                and cached.get("config") == sig):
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
    if entry and entry.get("last_modified"):
        headers["If-Modified-Since"] = entry["last_modified"]
    req = urllib.request.Request(MET_URL.format(lat=park["lat"], lon=park["lon"]), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.load(r)
            hdrs = r.headers
    except urllib.error.HTTPError as e:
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
    exp = hdrs.get("Expires")
    cache[key] = {
        "data": summary,
        "fetched": now.timestamp(),
        "expires": parsedate_to_datetime(exp).timestamp() if exp else 0,
        "last_modified": hdrs.get("Last-Modified", ""),
    }
    return summary


def append_rows(path, fields, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    new = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new:
            w.writeheader()
        w.writerows(rows)


def refresh_themeparks_wiki(cfg, parks, now):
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
    if os.path.exists(HOURS_FILE):
        with open(HOURS_FILE, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                hours[(r["park"], r["date"])] = r
    budget = [250]  # ride-detail lookups per run, across all parks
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
                                       "lon": (c.get("location") or {}).get("longitude")} for c in kids.get("children", [])]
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
            live, _ = http_json(TPW_URL.format(id=tid, what="live"))
            entry["live"] = {x["name"]: x.get("status", "") for x in live.get("liveData", [])
                             if x.get("entityType") in ("ATTRACTION", "SHOW")}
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
    with open(HOURS_FILE, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["park", "date", "open", "close"])
        w.writeheader()
        w.writerows(v for _, v in sorted(hours.items()))


def main():
    cfg = load_config()
    if "CHANGE-ME" in cfg.get("contact_for_met_norway", ""):
        print("WARNING: set contact_for_met_norway in config.json - MET Norway requires a contact in the User-Agent.",
              file=sys.stderr)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    parks = get_parks(cfg)
    cache = load_cache()
    recorded = 0

    for park in parks:
        try:
            rides = fetch_tpw_rides(park["tpw_id"]) if park.get("source") == "tpw" else fetch_rides(park["id"])
        except Exception as e:  # one park failing should not stop the rest
            print(f"{park['label']}: queue fetch failed: {e}", file=sys.stderr)
            continue
        if not any(r.get("is_open") for _, r in rides):
            continue  # park closed right now

        local = now.astimezone(ZoneInfo(park["tz"]))
        day = local.date().isoformat()
        hhmm = local.strftime("%H:%M")
        rows = [{
            "ts_utc": now.isoformat(), "local_time": hhmm, "park": park["slug"],
            "land": land, "ride_id": r.get("id"), "ride": r.get("name", ""),
            "is_open": int(bool(r.get("is_open"))), "wait_minutes": r.get("wait_time") or 0,
        } for land, r in rides]
        append_rows(os.path.join(DATA, "queues", f"{day}.csv"), QUEUE_FIELDS, rows)

        try:
            w = fetch_weather(park, cfg, cache, now)
            append_rows(os.path.join(DATA, "weather", f"{day}.csv"), WEATHER_FIELDS,
                        [{"ts_utc": now.isoformat(), "local_time": hhmm, "park": park["slug"], **w}])
        except Exception as e:
            print(f"{park['label']}: weather fetch failed: {e}", file=sys.stderr)
        recorded += 1

    save_cache(cache)
    refresh_themeparks_wiki(cfg, parks, now)
    print(f"{now.isoformat()}: recorded {recorded} open park(s) of {len(parks)}")


if __name__ == "__main__":
    main()
