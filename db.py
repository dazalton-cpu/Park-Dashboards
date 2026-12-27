#!/usr/bin/env python3
"""The collected data lives in one SQLite database, data/parks.db.

When the TURSO_DATABASE_URL and TURSO_AUTH_TOKEN secrets are set, the master copy is on Turso (hosted SQLite,
browsable in Turso's website) and each run sends its new rows there. A copy of the file is also kept on GitHub
as an asset of the release tagged "database" in the private repository BACKUP_REPO, because the data sources' terms
don't allow their data to be offered for download. That needs the BACKUP_TOKEN secret (a fine-grained token with
Contents: read and write on that repository); without it the release on this repository is used, as before.
Each collector run downloads it, adds the new readings and uploads it again.
To look at it yourself, download parks.db.gz from that release, unzip it and open it in the free
"DB Browser for SQLite" app. The views queue_readings and weather_readings show one row per reading.

Tables
  samples   one row per park per collection (time, park, the park's local date and clock time)
  rides     one row per ride, as named by the data source
  queues    one row per ride per sample: open or not, posted wait in minutes
  weather   one row per sample: temperature, rain next hour, wind, cloud, symbol
  hours     advertised opening hours per park per day
  ride_capacity  published riders per hour, looked up once, each with its source (loaded from capacities.csv)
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
import hashlib
import os
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
DB_PATH = os.environ.get("PARKS_DB", os.path.join(DATA, "parks.db"))
RELEASE_TAG = "database"
KEEP_DAYS = 730  # keep two years of readings, to keep the database small (Daz, 21 Dec); older days are deleted
ASSET = "parks.db.gz"
BACKUP_ASSET = "parks-backup.db.gz"  # the database as it was at the start of each UTC day
CACHE_FILES = ["cache/met_cache.json", "cache/parks_resolved.json", "cache/themeparks_wiki.json",
               "cache/poll_state.json", "cache/qt_parks.json"]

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
CREATE TABLE IF NOT EXISTS ride_capacity (
  park TEXT NOT NULL, ride TEXT NOT NULL, riders_per_hour INTEGER NOT NULL, source TEXT NOT NULL, source_url TEXT NOT NULL,
  licence TEXT NOT NULL, checked TEXT NOT NULL, PRIMARY KEY (park, ride));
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


def sample_times():
    """The UTC time of every collection that recorded any attraction, oldest first."""
    return [t for (t,) in conn().execute("SELECT DISTINCT ts_utc FROM samples ORDER BY ts_utc")]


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


# ---------- ride capacities ----------

CAP_FIELDS = ["park", "ride", "riders_per_hour", "source", "source_url", "licence", "checked"]


def load_capacities():
    """Bring the table into line with capacities.csv. The figures were looked up once; nothing fetches them again."""
    p = os.path.join(ROOT, "capacities.csv")
    if not os.path.exists(p):
        return
    rows = [tuple(int(r[k]) if k == "riders_per_hour" else r[k] for k in CAP_FIELDS) for r in _read_csv(p)]
    c = conn()
    c.execute("DELETE FROM ride_capacity")
    c.executemany("INSERT OR REPLACE INTO ride_capacity VALUES (?,?,?,?,?,?,?)", rows)
    c.commit()


def capacities():
    """{park: {ride: riders per hour}}"""
    out = {}
    for park, ride, n in conn().execute("SELECT park, ride, riders_per_hour FROM ride_capacity"):
        out.setdefault(park, {})[ride] = n
    return out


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


# ---------- Turso (hosted copy of the same database) ----------
# When the repository secrets TURSO_DATABASE_URL and TURSO_AUTH_TOKEN are set, Turso holds the master copy:
# each run first copies down anything the local file is missing, then sends up the new rows.
# Uses Turso's HTTP API (https://docs.turso.tech/sdk/http/reference), so no extra packages are needed.
# Only one collector runs at a time (the workflow's concurrency group), so ids made locally never clash.

SYNCED = [  # table, id column used to find new rows, columns
    ("samples", "id", ["id", "ts_utc", "park", "day", "local_time"]),
    ("rides", "id", ["id", "park", "land", "ride_id", "ride"]),
    ("queues", "sample", ["sample", "pos", "ride", "is_open", "wait_minutes"]),
    ("weather", "sample", ["sample", "temp_c", "precip_mm_next_1h", "wind_ms", "cloud_pct", "symbol"]),
]
_REMOTE_MAX = {}


def turso_enabled():
    return bool(os.environ.get("TURSO_DATABASE_URL") and os.environ.get("TURSO_AUTH_TOKEN"))


def _arg(v):
    if v is None:
        return {"type": "null"}
    if isinstance(v, bool) or isinstance(v, int):
        return {"type": "integer", "value": str(int(v))}
    if isinstance(v, float):
        return {"type": "float", "value": v}
    return {"type": "text", "value": str(v)}


def _val(x):
    t = x.get("type")
    if t == "null":
        return None
    if t == "integer":
        return int(x["value"])
    if t == "float":
        return float(x["value"])
    return x.get("value")


def turso(statements):
    """Run [(sql, args), ...] on Turso in one request, inside one transaction. Returns each result's rows."""
    import json
    import time
    import urllib.request
    url = os.environ["TURSO_DATABASE_URL"].strip().replace("libsql://", "https://").rstrip("/") + "/v2/pipeline"
    reqs = [{"type": "execute", "stmt": {"sql": "BEGIN"}}]
    reqs += [{"type": "execute", "stmt": {"sql": q, "args": [_arg(a) for a in args]}} for q, args in statements]
    reqs += [{"type": "execute", "stmt": {"sql": "COMMIT"}}, {"type": "close"}]
    body = json.dumps({"requests": reqs}).encode()
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, data=body, method="POST", headers={
                "Authorization": "Bearer " + os.environ["TURSO_AUTH_TOKEN"].strip(), "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=120) as r:
                out = json.load(r)["results"]
            break
        except Exception as e:
            if attempt == 3:
                raise
            print(f"Turso request failed ({e}), retrying", file=sys.stderr)
            time.sleep(5 * (attempt + 1))
    for res in out:
        if res.get("type") == "error":
            raise RuntimeError("Turso: " + res["error"].get("message", str(res["error"])))
    return [[[_val(v) for v in row] for row in res["response"]["result"]["rows"]]
            for res in out[1:-2]]


def _remote_max():
    rows = turso([(f"SELECT COALESCE(MAX({col}), 0) FROM {t}", []) for t, col, _ in SYNCED])
    return {t: r[0][0] for (t, _, _), r in zip(SYNCED, rows)}


def turso_catch_up():
    """Create the tables on Turso if needed, then copy down any rows the local file doesn't have yet."""
    if not turso_enabled():
        return
    turso([(q, []) for q in SCHEMA.split(";") if q.strip()])
    remote = _remote_max()
    c = conn()
    got = 0
    for t, col, cols in SYNCED:
        local = c.execute(f"SELECT COALESCE(MAX({col}), 0) FROM {t}").fetchone()[0]
        while local < remote[t]:
            # a few thousand rows per request; samples carry many queue rows, so step by sample id
            step = 200 if t in ("queues",) else 5000
            hi = min(remote[t], local + step)
            rows = turso([(f"SELECT {', '.join(cols)} FROM {t} WHERE {col} > ? AND {col} <= ?", [local, hi])])[0]
            c.executemany(f"INSERT OR IGNORE INTO {t} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", rows)
            got += len(rows)
            local = hi
    hours = turso([("SELECT park, date, open, close FROM hours", [])])[0]
    c.executemany("INSERT OR REPLACE INTO hours VALUES (?,?,?,?)", hours)
    c.commit()
    _REMOTE_MAX.update(_remote_max() if got else remote)
    print(f"Turso: copied down {got} rows")


def turso_push():
    """Send rows newer than Turso's copy, plus recent opening hours."""
    if not turso_enabled():
        return
    remote = _REMOTE_MAX or _remote_max()
    c = conn()
    sent = 0
    for t, col, cols in SYNCED:
        rows = c.execute(f"SELECT {', '.join(cols)} FROM {t} WHERE {col} > ? ORDER BY {col}", (remote[t],)).fetchall()
        per = max(1, 2000 // len(cols))  # rows per INSERT statement
        stmts = []
        for i in range(0, len(rows), per):
            chunk = rows[i:i + per]
            ph = ", ".join("(" + ", ".join("?" * len(cols)) + ")" for _ in chunk)
            stmts.append((f"INSERT OR IGNORE INTO {t} ({', '.join(cols)}) VALUES {ph}", [v for r in chunk for v in r]))
        for i in range(0, len(stmts), 20):  # up to ~40,000 values per request
            turso(stmts[i:i + 20])
        sent += len(rows)
    since = (datetime.now(timezone.utc).date().toordinal() - 7)
    since = datetime.fromordinal(since).date().isoformat()
    hrs = c.execute("SELECT park, date, open, close FROM hours WHERE date >= ?", (since,)).fetchall()
    if hrs:
        turso([("INSERT OR REPLACE INTO hours VALUES (?,?,?,?)", list(h)) for h in hrs])
    q = f"SELECT {', '.join(CAP_FIELDS)} FROM ride_capacity ORDER BY park, ride"
    caps = [list(x) for x in c.execute(q)]
    if caps != turso([(q, [])])[0]:  # only after capacities.csv has been edited
        turso([("DELETE FROM ride_capacity", [])] + [("INSERT INTO ride_capacity VALUES (?,?,?,?,?,?,?)", x) for x in caps])
    print(f"Turso: sent {sent} rows")



def cutoff_day():
    """The oldest day kept: anything before this is deleted."""
    return (datetime.now(timezone.utc).date() - timedelta(days=KEEP_DAYS)).isoformat()


def prune():
    """Delete readings older than KEEP_DAYS, locally and on Turso. Does nothing until there is data that old."""
    cut = cutoff_day()
    old = "SELECT id FROM samples WHERE day < ?"
    stmts = [(f"DELETE FROM queues WHERE sample IN ({old})", [cut]),
             (f"DELETE FROM weather WHERE sample IN ({old})", [cut]),
             ("DELETE FROM samples WHERE day < ?", [cut]),
             ("DELETE FROM hours WHERE date < ?", [cut])]
    c = conn()
    if not c.execute("SELECT 1 FROM samples WHERE day < ? LIMIT 1", (cut,)).fetchone() \
            and not c.execute("SELECT 1 FROM hours WHERE date < ? LIMIT 1", (cut,)).fetchone():
        return
    n = c.execute("SELECT COUNT(*) FROM samples WHERE day < ?", (cut,)).fetchone()[0]
    for q, a in stmts:
        c.execute(q, a)
    c.commit()
    c.execute("VACUUM")
    if turso_enabled():
        turso(stmts)
    print(f"Pruned {n} samples from before {cut} (keeping {KEEP_DAYS} days)")


# ---------- keeping the file on the GitHub release ----------

BACKUP_REPO = os.environ.get("BACKUP_REPO", "dazalton-cpu/ThemeParkClock-Backups")
FROM_PRIVATE = os.path.join(DATA, "_from_private")  # left by pull when this run started from the private copy


def private():
    return bool(os.environ.get("BACKUP_TOKEN"))


def _gh(*args, check=True, public=False):
    """Run the GitHub CLI against the private backup repository when its token is set, otherwise this repository."""
    env = dict(os.environ)
    if private() and not public:
        env["GH_TOKEN"] = os.environ["BACKUP_TOKEN"].strip()
        args = (*args, "-R", BACKUP_REPO)
    return subprocess.run(["gh", *args], check=check, capture_output=True, text=True, env=env)


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def retire_public_copy(gz):
    """Once the private copy has been read by a run and holds exactly what this run uploaded, delete the public release."""
    if not (private() and os.path.exists(FROM_PRIVATE)):
        return
    if _gh("release", "view", RELEASE_TAG, check=False, public=True).returncode != 0:
        return  # already gone
    tmp = os.path.join(DATA, "_verify")
    shutil.rmtree(tmp, ignore_errors=True)
    r = _gh("release", "download", RELEASE_TAG, "-p", ASSET, "-D", tmp, check=False)
    same = r.returncode == 0 and _sha256(os.path.join(tmp, ASSET)) == _sha256(gz)
    shutil.rmtree(tmp, ignore_errors=True)
    if not same:
        print("::warning::The private backup doesn't match this run's file, so the public copy stays for now.")
        return
    d = _gh("release", "delete", RELEASE_TAG, "--yes", "--cleanup-tag", check=False, public=True)
    print("Deleted the public copy of the database" if d.returncode == 0 else f"::warning::Could not delete the public copy: {d.stderr.strip()}")


def _gunzip(src, dst):
    with gzip.open(src, "rb") as fi, open(dst + ".tmp", "wb") as fo:
        shutil.copyfileobj(fi, fo)
    sqlite3.connect(dst + ".tmp").execute("PRAGMA integrity_check").fetchone()  # raises if it isn't a database
    os.replace(dst + ".tmp", dst)


def pull():
    """Download the database. Falls back to the daily backup, then to the old public copy, then to Turso."""
    if os.path.exists(DB_PATH):
        print("Using the database already in", DB_PATH)
    else:
        os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
        tmp = os.path.join(DATA, "_download")
        places = [(ASSET, False), (BACKUP_ASSET, False)] + ([(ASSET, True)] if private() else [])
        for asset, public in places:
            shutil.rmtree(tmp, ignore_errors=True)
            r = _gh("release", "download", RELEASE_TAG, "-p", asset, "-D", tmp, check=False, public=public)
            if r.returncode == 0:
                try:
                    _gunzip(os.path.join(tmp, asset), DB_PATH)
                    print("Downloaded", asset, "from", "this repository" if public or not private() else BACKUP_REPO)
                    if private() and not public and asset == ASSET:
                        open(FROM_PRIVATE, "w").close()
                    break
                except Exception as e:
                    print(f"{asset} could not be read: {e}", file=sys.stderr)
            else:
                print(f"No {asset} on the release: {r.stderr.strip()}", file=sys.stderr)
        shutil.rmtree(tmp, ignore_errors=True)
        if not os.path.exists(DB_PATH):
            if turso_enabled():
                print("No copy on the release: rebuilding the local copy from Turso")
            elif private() or _gh("release", "view", RELEASE_TAG, check=False).returncode == 0:
                # never start an empty database (and later upload it over the real one) because a download failed
                sys.exit("The database release exists but could not be downloaded. Stopping so nothing is overwritten.")
            else:
                print("Starting a new database")
    conn()
    if os.path.exists(os.path.join(DATA, "queues")):  # old-style CSV files: fold them in (duplicates are ignored)
        print("Imported", import_csv(), "queue readings from CSV files")
    turso_catch_up()
    load_capacities()
    restore_files()


def push():
    prune()
    turso_push()
    store_files()
    c = conn()
    c.commit()
    c.execute("PRAGMA optimize")
    gz = DB_PATH + ".gz"
    with open(DB_PATH, "rb") as fi, gzip.open(gz, "wb", compresslevel=6) as fo:
        shutil.copyfileobj(fi, fo)
    try:
        upload(gz)
    except subprocess.CalledProcessError as e:
        # An expired backup token must not stop the site: Turso has the readings. Never fall back to a public upload.
        if not (private() and turso_enabled()):
            raise
        print(f"::warning::The private database backup failed (has BACKUP_TOKEN expired?): {(e.stderr or '').strip()}")
        return
    retire_public_copy(gz)


def upload(gz):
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
    elif cmd == "turso-push":  # send everything Turso is missing (first load)
        turso_catch_up()
        turso_push()
    elif cmd == "prune":
        prune()
    elif cmd == "stats":
        stats()
    else:
        sys.exit(__doc__)
