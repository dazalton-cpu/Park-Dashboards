#!/usr/bin/env python3
"""The collected data lives in one SQLite database, data/parks.db.

The database file is kept on GitHub as an asset of the release tagged "database"
(https://github.com/<owner>/<repo>/releases/tag/database), not in the repository itself.
Each collector run downloads it, adds the new readings and uploads it again.
To look at it yourself, download parks.db.gz from that page, unzip it and open it in the free
"DB Browser for SQLite" app. The views queue_readings and weather_readings show one row per reading.

Tables
  samples   one row per park per collection (time, park, the park's local date and clock time)
  rides     one row per ride, as named by the data source
  queues    one row per ride per sample: open or not, posted wait in minutes
  weather   one row per sample: temperature, rain next hour, wind, cloud, symbol
  hours     advertised opening hours per park per day
  files     the collector's cache files (ride catalogue, weather cache), kept between runs

Command line (standard library only; push and pull use the GitHub CLI, as in the workflow)
  python db.py pull          download the database from the release (or build it from old CSV files)
  python db.py push          save cache files into it and upload it to the release
  python db.py import        add the readings in data/queues, data/weather and data/hours.csv
  python db.py export DIR    write the readings back out as one CSV per day, like the old layout
  python db.py stats         row counts and file size
"""
import csv
import glob
import gzip
import os
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
DB_PATH = os.environ.get("PARKS_DB", os.path.join(DATA, "parks.db"))
RELEASE_TAG = "database"
ASSET = "parks.db.gz"
BACKUP_ASSET = "parks-backup.db.gz"  # the database as it was at the start of each UTC day
CACHE_FILES = ["cache/met_cache.json", "cache/parks_resolved.json", "cache/themeparks_wiki.json"]

QUEUE_FIELDS = ["ts_utc", "local_time", "park", "land", "ride_id", "ride", "is_open", "wait_minutes"]
WEATHER_FIELDS = ["ts_utc", "local_time", "park", "temp_c", "precip_mm_next_1h", "wind_ms", "cloud_pct", "symbol"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
  id INTEGER PRIMARY KEY, ts_utc TEXT NOT NULL, park TEXT NOT NULL, day TEXT NOT NULL, local_time TEXT NOT NULL,
  UNIQUE (park, ts_utc));
CREATE INDEX IF NOT EXISTS samples_day ON samples (day);
CREATE TABLE IF NOT EXISTS rides (
  id INTEGER PRIMARY KEY, park TEXT NOT NULL, land TEXT NOT NULL, ride_id TEXT NOT NULL, ride TEXT NOT NULL,
  UNIQUE (park, land, ride_id, ride));
CREATE TABLE IF NOT EXISTS queues (
  sample INTEGER NOT NULL REFERENCES samples (id), pos INTEGER NOT NULL, ride INTEGER NOT NULL REFERENCES rides (id),
  is_open INTEGER NOT NULL, wait_minutes INTEGER NOT NULL, PRIMARY KEY (sample, pos)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS weather (
  sample INTEGER PRIMARY KEY REFERENCES samples (id), temp_c REAL, precip_mm_next_1h REAL,
  wind_ms REAL, cloud_pct REAL, symbol TEXT);
CREATE TABLE IF NOT EXISTS hours (
  park TEXT NOT NULL, date TEXT NOT NULL, open TEXT, close TEXT, PRIMARY KEY (park, date));
CREATE TABLE IF NOT EXISTS files (name TEXT PRIMARY KEY, body BLOB NOT NULL, saved_utc TEXT NOT NULL);
CREATE VIEW IF NOT EXISTS queue_readings AS
  SELECT s.ts_utc, s.day, s.local_time, s.park, r.land, r.ride_id, r.ride, q.is_open, q.wait_minutes
  FROM queues q JOIN samples s ON s.id = q.sample JOIN rides r ON r.id = q.ride;
CREATE VIEW IF NOT EXISTS weather_readings AS
  SELECT s.ts_utc, s.day, s.local_time, s.park, w.temp_c, w.precip_mm_next_1h, w.wind_ms, w.cloud_pct, w.symbol
  FROM weather w JOIN samples s ON s.id = w.sample;
"""

_CONN = None


def conn():
    global _CONN
    if _CONN is None:
        os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
        _CONN = sqlite3.connect(DB_PATH)
        _CONN.executescript(SCHEMA)
    return _CONN


def _s(v):
    """Values as the old CSV files held them: text, with empty for missing."""
    if v is None:
        return ""
    return str(v)


def _num(v):
    if v in (None, ""):
        return None
    try:
        return float(v)
    except ValueError:
        return None


def _sample(c, ts_utc, park, day, local_time):
    c.execute("INSERT OR IGNORE INTO samples (ts_utc, park, day, local_time) VALUES (?,?,?,?)",
              (ts_utc, park, day, local_time))
    return c.execute("SELECT id FROM samples WHERE park=? AND ts_utc=?", (park, ts_utc)).fetchone()[0]


def add_queues(day, rows, commit=True):
    """rows: dicts with QUEUE_FIELDS, in the order the source listed them. day: the park's local date.
    A sample that already has readings is skipped, so importing the same rows twice is harmless."""
    c = conn()
    sids, rids, pos = {}, {}, {}
    for r in rows:
        sk = (r["park"], r["ts_utc"])
        if sk not in sids:
            sid = _sample(c, r["ts_utc"], r["park"], day, r["local_time"])
            done = c.execute("SELECT 1 FROM queues WHERE sample=? LIMIT 1", (sid,)).fetchone()
            sids[sk], pos[sk] = (None if done else sid), 0
        if sids[sk] is None:
            continue
        rk = (r["park"], r.get("land") or "", _s(r.get("ride_id")), r.get("ride") or "")
        if rk not in rids:
            c.execute("INSERT OR IGNORE INTO rides (park, land, ride_id, ride) VALUES (?,?,?,?)", rk)
            rids[rk] = c.execute("SELECT id FROM rides WHERE park=? AND land=? AND ride_id=? AND ride=?", rk).fetchone()[0]
        c.execute("INSERT INTO queues (sample, pos, ride, is_open, wait_minutes) VALUES (?,?,?,?,?)",
                  (sids[sk], pos[sk], rids[rk], int(r["is_open"]), int(r.get("wait_minutes") or 0)))
        pos[sk] += 1
    if commit:
        c.commit()


def add_weather(day, rows, commit=True):
    c = conn()
    for r in rows:
        sid = _sample(c, r["ts_utc"], r["park"], day, r["local_time"])
        c.execute("INSERT OR IGNORE INTO weather VALUES (?,?,?,?,?,?)",
                  (sid, _num(r.get("temp_c")), _num(r.get("precip_mm_next_1h")), _num(r.get("wind_ms")),
                   _num(r.get("cloud_pct")), r.get("symbol") or ""))
    if commit:
        c.commit()


def days():
    """Every local date that has queue readings, oldest first."""
    return [d for (d,) in conn().execute(
        "SELECT DISTINCT s.day FROM samples s WHERE EXISTS (SELECT 1 FROM queues q WHERE q.sample = s.id) ORDER BY s.day")]


def queue_rows(day):
    """One dict per reading for a local date, in the shape and order of the old data/queues/<day>.csv."""
    cur = conn().execute(
        "SELECT s.ts_utc, s.local_time, s.park, r.land, r.ride_id, r.ride, q.is_open, q.wait_minutes "
        "FROM queues q JOIN samples s ON s.id = q.sample JOIN rides r ON r.id = q.ride "
        "WHERE s.day = ? ORDER BY q.sample, q.pos", (day,))
    return [dict(zip(QUEUE_FIELDS, map(_s, row))) for row in cur]


def weather_rows(day):
    cur = conn().execute(
        "SELECT s.ts_utc, s.local_time, s.park, w.temp_c, w.precip_mm_next_1h, w.wind_ms, w.cloud_pct, w.symbol "
        "FROM weather w JOIN samples s ON s.id = w.sample WHERE s.day = ? ORDER BY w.rowid", (day,))
    return [dict(zip(WEATHER_FIELDS, map(_s, row))) for row in cur]


def hours_rows():
    cur = conn().execute("SELECT park, date, open, close FROM hours ORDER BY park, date")
    return [dict(zip(["park", "date", "open", "close"], map(_s, row))) for row in cur]


def save_hours(rows):
    c = conn()
    c.executemany("INSERT OR REPLACE INTO hours VALUES (?,?,?,?)",
                  [(r["park"], r["date"], r.get("open", ""), r.get("close", "")) for r in rows])
    c.commit()


# ---------- cache files ----------

def store_files():
    c = conn()
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for name in CACHE_FILES:
        p = os.path.join(DATA, name)
        if os.path.exists(p):
            with open(p, "rb") as f:
                c.execute("INSERT OR REPLACE INTO files VALUES (?,?,?)", (name, f.read(), now))
    c.commit()


def restore_files():
    for name, body in conn().execute("SELECT name, body FROM files"):
        p = os.path.join(DATA, name)
        if not os.path.exists(p):
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as f:
                f.write(body)


# ---------- moving the old CSV files in ----------

def _read_csv(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def import_csv(data_dir=DATA):
    n = 0
    for p in sorted(glob.glob(os.path.join(data_dir, "queues", "*.csv"))):
        rows = _read_csv(p)
        add_queues(os.path.basename(p)[:-4], rows, commit=False)
        n += len(rows)
    for p in sorted(glob.glob(os.path.join(data_dir, "weather", "*.csv"))):
        add_weather(os.path.basename(p)[:-4], _read_csv(p), commit=False)
    hp = os.path.join(data_dir, "hours.csv")
    if os.path.exists(hp):
        save_hours(_read_csv(hp))
    conn().commit()
    return n


def export_csv(out_dir):
    for d in days():
        for kind, fields, rows in (("queues", QUEUE_FIELDS, queue_rows(d)), ("weather", WEATHER_FIELDS, weather_rows(d))):
            os.makedirs(os.path.join(out_dir, kind), exist_ok=True)
            with open(os.path.join(out_dir, kind, f"{d}.csv"), "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=fields)
                w.writeheader()
                w.writerows(rows)
    with open(os.path.join(out_dir, "hours.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["park", "date", "open", "close"])
        w.writeheader()
        w.writerows(hours_rows())


# ---------- keeping the file on the GitHub release ----------

def _gh(*args, check=True):
    return subprocess.run(["gh", *args], check=check, capture_output=True, text=True)


def _gunzip(src, dst):
    with gzip.open(src, "rb") as fi, open(dst + ".tmp", "wb") as fo:
        shutil.copyfileobj(fi, fo)
    sqlite3.connect(dst + ".tmp").execute("PRAGMA integrity_check").fetchone()  # raises if it isn't a database
    os.replace(dst + ".tmp", dst)


def pull():
    """Download the database. Falls back to the daily backup, then to building it from CSV files."""
    if os.path.exists(DB_PATH):
        print("Using the database already in", DB_PATH)
    else:
        os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
        tmp = os.path.join(DATA, "_download")
        for asset in (ASSET, BACKUP_ASSET):
            shutil.rmtree(tmp, ignore_errors=True)
            r = _gh("release", "download", RELEASE_TAG, "-p", asset, "-D", tmp, check=False)
            if r.returncode == 0:
                try:
                    _gunzip(os.path.join(tmp, asset), DB_PATH)
                    print("Downloaded", asset)
                    break
                except Exception as e:
                    print(f"{asset} could not be read: {e}", file=sys.stderr)
            else:
                print(f"No {asset} on the release: {r.stderr.strip()}", file=sys.stderr)
        shutil.rmtree(tmp, ignore_errors=True)
        if not os.path.exists(DB_PATH):
            print("Starting the database from the CSV files in data/")
    conn()
    if os.path.exists(os.path.join(DATA, "queues")):  # old-style files left in the repo or written by an older collector: fold them in (duplicates are ignored)
        print("Imported", import_csv(), "queue readings from CSV files")
    restore_files()


def push():
    store_files()
    c = conn()
    c.commit()
    c.execute("PRAGMA optimize")
    gz = DB_PATH + ".gz"
    with open(DB_PATH, "rb") as fi, gzip.open(gz, "wb", compresslevel=6) as fo:
        shutil.copyfileobj(fi, fo)
    if _gh("release", "view", RELEASE_TAG, check=False).returncode != 0:
        _gh("release", "create", RELEASE_TAG, "--title", "Queue database",
            "--notes", "The collected queue times, weather and opening hours, as a SQLite database "
                       "(parks.db.gz, updated every collection). Unzip it and open it in DB Browser for SQLite. "
                       "parks-backup.db.gz is a copy from the start of the day.",
            "--latest=false")
    assets = _gh("release", "view", RELEASE_TAG, "--json", "assets", "--jq", ".assets[] | .name + \" \" + .updatedAt").stdout
    backup_day = next((ln.split()[1][:10] for ln in assets.splitlines() if ln.startswith(BACKUP_ASSET + " ")), "")
    today = datetime.now(timezone.utc).date().isoformat()
    if ASSET in assets and backup_day != today:
        # keep yesterday's file as the backup before replacing it
        tmp = os.path.join(DATA, "_backup")
        shutil.rmtree(tmp, ignore_errors=True)
        if _gh("release", "download", RELEASE_TAG, "-p", ASSET, "-D", tmp, check=False).returncode == 0:
            os.replace(os.path.join(tmp, ASSET), os.path.join(tmp, BACKUP_ASSET))
            _gh("release", "upload", RELEASE_TAG, os.path.join(tmp, BACKUP_ASSET), "--clobber")
        shutil.rmtree(tmp, ignore_errors=True)
    _gh("release", "upload", RELEASE_TAG, gz, "--clobber")
    print(f"Uploaded {ASSET} ({os.path.getsize(gz) / 1e6:.1f} MB compressed, {os.path.getsize(DB_PATH) / 1e6:.1f} MB)")


def stats():
    c = conn()
    for t in ("samples", "rides", "queues", "weather", "hours", "files"):
        print(f"{t:8} {c.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]:>10}")
    d = days()
    print("days    ", f"{d[0]} to {d[-1]} ({len(d)})" if d else "none")
    print("size    ", f"{os.path.getsize(DB_PATH) / 1e6:.1f} MB")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "stats"
    if cmd == "pull":
        pull()
    elif cmd == "push":
        push()
    elif cmd == "import":
        print("Imported", import_csv(sys.argv[2] if len(sys.argv) > 2 else DATA), "queue readings")
    elif cmd == "export":
        export_csv(sys.argv[2])
    elif cmd == "stats":
        stats()
    else:
        sys.exit(__doc__)
