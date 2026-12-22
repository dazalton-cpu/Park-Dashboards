#!/usr/bin/env python3
"""Freely licensed ride photos from Wikidata / Wikimedia Commons.

For each attraction in config.json: find its Wikidata item, list the rides Wikidata says are part of it (or located in it)
that have a main image, and save a small copy of each image with the photographer and licence. Only images under a free
licence (CC0, public domain, CC BY, CC BY-SA) are kept. build.py matches them to our ride names by name.

Wikidata only knows a few rides per park, so ride_photos.json adds hand-picked Commons files, keyed by our own ride names:
{slug: {ride: {"img": Commons file name, "ok": true once someone has looked at it and it shows that ride}}}. fetch_picked()
downloads them; build.py shows only the ones marked ok. A ride set to null shows no photo at all (the automatic match was wrong).
"_rejected" lists files that were looked at and turned down. find_new() looks for photos for rides that appear on the live list
without one; check_photos.py is how those get looked at.

Run from collect.py with a time budget; each park is looked up again after a week.
Output: docs/photos/<park slug>/<n>.jpg, docs/photos/photos.json (automatic) and docs/photos/picked.json (hand-picked)
"""
import hashlib
import html
import io
import functools
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "docs", "photos")
MANIFEST = os.path.join(OUT, "photos.json")
PICKS = os.path.join(ROOT, "ride_photos.json")
PICKED = os.path.join(OUT, "picked.json")
WAITING = os.path.join(OUT, "waiting.json")
LOOKED = os.path.join(OUT, "looked.json")
UA = "ParkDashboards/1.0 (https://github.com/dazalton-cpu/Park-Dashboards; ride photo lookup)"
WD_API = "https://www.wikidata.org/w/api.php"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
REFRESH_DAYS = 7
MAX_PER_PARK = 80
THUMB_W = 640
FREE = re.compile(r"^(cc0|public domain|pd|cc by(-sa)?)(?![-\w])", re.I)  # never NC (non-commercial) or ND


def get(url, params=None, accept="application/json", raw=False):
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    for i in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                body = r.read()
            return body if raw else json.loads(body)
        except urllib.error.HTTPError as e:
            if e.code in (429, 503) and i < 2:
                time.sleep(5 * (i + 1))
                continue
            raise


PARK_TYPES = {"Q194195", "Q2416723", "Q740326", "Q1144661", "Q15077324", "Q61861453"}
LANGS = ("en", "fr", "de", "nl", "es", "it", "sv", "da", "pl")


def entities(ids, props="labels|claims|descriptions"):
    out = {}
    for i in range(0, len(ids), 50):
        j = get(WD_API, {"action": "wbgetentities", "ids": "|".join(ids[i:i + 50]), "props": props,
                         "languages": "|".join(LANGS), "format": "json"})
        out.update(j.get("entities", {}))
    return out


def claim_ids(ent, prop):
    return [c["mainsnak"]["datavalue"]["value"]["id"] for c in ent.get("claims", {}).get(prop, [])
            if c["mainsnak"].get("datavalue", {}).get("type") == "wikibase-entityid"]


def find_park(label, country):
    """Wikidata item for a park: the first search hit that is an amusement or theme park."""
    for name in dict.fromkeys([label, re.sub(r"\s*\(.*?\)", "", label)]):
        hits = get(WD_API, {"action": "wbsearchentities", "search": name, "language": "en", "type": "item",
                            "limit": 7, "format": "json"}).get("search", [])
        if not hits:
            continue
        ents = entities([h["id"] for h in hits], "claims|descriptions")
        for h in hits:  # keep search order: the best name match first
            e = ents.get(h["id"], {})
            if set(claim_ids(e, "P31")) & PARK_TYPES or "park" in (h.get("description") or "").lower():
                return h["id"]
    return None


def park_rides(qid):
    """Wikidata items that are part of, or located in, the park and have a main image."""
    ids = []
    for prop in ("P361", "P276", "P131"):
        j = get(WD_API, {"action": "query", "list": "search", "srsearch": f"haswbstatement:{prop}={qid} haswbstatement:P18",
                         "srlimit": 200, "format": "json"})
        ids += [h["title"] for h in j.get("query", {}).get("search", [])]
    out = {}
    for q, e in entities(list(dict.fromkeys(ids))).items():
        imgs = e.get("claims", {}).get("P18", [])
        if not imgs:
            continue
        img = imgs[0]["mainsnak"].get("datavalue", {}).get("value")
        names = {v["value"] for v in e.get("labels", {}).values()}
        if img and names:
            out[q] = {"names": names, "img": img}
    return out


def image_info(filename):
    return image_infos([filename]).get(filename)


def image_infos(filenames):
    """{file name: photo details} for up to 50 Commons files in one request; files that are missing or not free are left out."""
    j = get(COMMONS_API, {"action": "query", "format": "json", "titles": "|".join("File:" + f for f in filenames),
                          "prop": "imageinfo", "iiprop": "url|extmetadata", "iiurlwidth": THUMB_W})
    norm = {n["from"]: n["to"] for n in j["query"].get("normalized", [])}
    pages = {p["title"]: p for p in j["query"]["pages"].values()}
    infos = {f: page_info(pages.get(norm.get("File:" + f, "File:" + f)) or {}) for f in filenames}
    return {f: i for f, i in infos.items() if i}


def page_info(page):
    ii = (page.get("imageinfo") or [None])[0]
    if not ii:
        return None
    md = ii.get("extmetadata") or {}
    lic = html.unescape(re.sub("<[^>]+>", "", (md.get("LicenseShortName") or {}).get("value", ""))).strip()
    if not FREE.match(lic):
        return None
    artist = html.unescape(re.sub("<[^>]+>", "", (md.get("Artist") or {}).get("value", ""))).strip()
    return {"thumb": ii.get("thumburl") or ii.get("url"), "page": ii.get("descriptionurl"),
            "lic": lic, "by": re.sub(r"\s+", " ", artist)[:80] or "Unknown"}


def visitors(ent):
    """Latest annual visitor number on a Wikidata item (P1174, dated by P585), as [number, year] or None."""
    best = None
    for c in ent.get("claims", {}).get("P1174", []):
        try:
            n = float(c["mainsnak"]["datavalue"]["value"]["amount"])
        except (KeyError, TypeError, ValueError):
            continue
        y = 0
        for q in c.get("qualifiers", {}).get("P585", []):
            try:
                y = int(q["datavalue"]["value"]["time"][1:5])
            except (KeyError, TypeError, ValueError):
                pass
        if n > 0 and (best is None or y > best[1]):
            best = [int(n), y]
    return best


def website(ent):
    """The attraction's official website (Wikidata P856), preferred value first, or None."""
    cl = [c for c in ent.get("claims", {}).get("P856", []) if c.get("rank") != "deprecated"]
    cl.sort(key=lambda c: c.get("rank") != "preferred")
    for c in cl:
        v = (c.get("mainsnak", {}).get("datavalue") or {}).get("value")
        if isinstance(v, str) and v.startswith(("http://", "https://")):
            return v.replace("http://", "https://", 1)
    return None


def update_visitors(man):
    """Fill in annual visitor numbers for parks whose Wikidata item we know (refreshed with the weekly photo check)."""
    todo = {slug: rec["qid"] for slug, rec in man["parks"].items()
            if rec.get("qid") and (rec.get("visitors_checked") != rec.get("checked") or "website" not in rec)}
    if not todo:
        return False
    ents = entities(sorted(set(todo.values())), props="claims")
    for slug, qid in todo.items():
        man["parks"][slug]["visitors"] = visitors(ents.get(qid, {}))
        man["parks"][slug]["website"] = website(ents.get(qid, {}))
        man["parks"][slug]["visitors_checked"] = man["parks"][slug].get("checked")
    print(f"photos: visitor numbers for {sum(1 for s in todo if man['parks'][s]['visitors'])} of {len(todo)} parks")
    return True


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def dump(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=0, sort_keys=True)


def save_photo(body, fn):
    """Save a photo at the size the site shows it, so the whole site stays inside GitHub Pages' free 1 GB."""
    path = os.path.join(OUT, fn)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        from PIL import Image, ImageOps
        im = ImageOps.exif_transpose(Image.open(io.BytesIO(body))).convert("RGB")
        im.thumbnail((THUMB_W, 800))
        im.save(path, "JPEG", quality=78, optimize=True, progressive=True)
    except ImportError:  # without Pillow, keep the photo as it came
        with open(path, "wb") as f:
            f.write(body)


def download(slug, img, info):
    """Save one Commons photo and return what the site needs to show and credit it, or None if it can't be had."""
    fn = f'{slug}/{hashlib.sha1(img.encode()).hexdigest()[:10]}.jpg'
    try:
        body = get(info["thumb"], raw=True)
        save_photo(body, fn)
    except urllib.error.HTTPError as e:
        if e.code in (429, 503):  # asked to slow down: carry on next run
            raise
        print(f"photos: {slug}: {img}: {e}", file=sys.stderr)
        return None
    except (OSError, ValueError) as e:  # a file Pillow can't read
        print(f"photos: {slug}: {img}: {e}", file=sys.stderr)
        return None
    time.sleep(0.5)
    return {"f": fn, "by": info["by"], "lic": info["lic"], "page": info["page"]}


def fetch_picked(budget_s=60):
    """Download the hand-picked photos in ride_photos.json that we don't have yet, and forget the ones no longer in it."""
    t0 = time.time()
    picks = {s: r for s, r in load(PICKS, {}).items() if not s.startswith("_")}
    want = {(slug, e["img"]) for slug, rides in picks.items() for e in rides.values() if e}
    have = load(PICKED, {})
    waiting = load(WAITING, {})
    have = {s: {i: v for i, v in d.items() if (s, i) in want} for s, d in have.items()}
    for slug, rides in waiting.items():  # just approved: we have the photo already
        for e in rides.values():
            if (slug, e["img"]) in want:
                have.setdefault(slug, {})[e["img"]] = {k: e[k] for k in ("f", "by", "lic", "page")}
    todo = sorted((s, i) for s, i in want if i not in have.get(s, {}))
    got = 0
    try:
        for n in range(0, len(todo), 50):
            infos = image_infos(sorted({i for _, i in todo[n:n + 50]}))
            for slug, img in todo[n:n + 50]:
                if time.time() - t0 > budget_s:
                    return
                info = infos.get(img)
                if not info:
                    print(f"photos: {slug}: {img}: missing or not free", file=sys.stderr)
                ph = download(slug, img, info) if info else None  # None is kept too, so we don't ask every 15 minutes
                have.setdefault(slug, {})[img] = ph
                got += bool(ph)
    finally:  # keep what we have even if Wikimedia asks us to slow down
        dump(PICKED, {s: d for s, d in have.items() if d})
        if todo:
            print(f"photos: {got} of {len(todo)} hand-picked photos downloaded")


# --- New rides: when a ride on an attraction's live list has no photo, look for one on Commons. What we find waits in
# docs/photos/waiting.json, shown nowhere, until someone has looked at it (check_photos.py).

NOT_A_RIDE = re.compile(r"grotto|\bmeet\b|meet-|shuttle|playground|play area|photo|parking|scare|haunt|character|\bshow\b|locker|"
                        r"restroom|story ?time|\btalk\b|single rider|parade|fireworks|festival", re.I)
NOT_A_PHOTO = re.compile(r"\.(webm|ogv|pdf|svg|djvu|gif|tiff?|ogg|mp3|stl)$", re.I)
UNLIKELY = re.compile(r"logo|layout|\bmap\b|construction|closed|\bsign\b|queue|shop|entrance|plaque|demoli|ticket|removed|\d{4}s\b", re.I)
SMALL_WORDS = set("the a an of le la les de der die das el los las des du l and und et y at in to on by for with het een "
                  "ride coaster rollercoaster roller experience attraction adventure".split())
LOOK_AGAIN_DAYS = 90


def words(text):
    text = "".join(c for c in unicodedata.normalize("NFKD", text or "") if not unicodedata.combining(c)).lower()
    return [w for w in re.findall(r"[a-z0-9]+", re.sub("['\u2019]", "", text)) if w not in SMALL_WORDS]


def ride_names(ride):
    """The ride's name in full, then without a subtitle or trademark."""
    return list(dict.fromkeys([ride, re.split(r"\s[-\u2013|]\s|[:(\u00ae\u2122]|,? presented by", ride)[0].strip()]))


def best_file(ride, park_words, files):
    """The Commons file whose name fits the ride best, or None. The whole name must be in the file's name."""
    for name in ride_names(ride):
        t = words(name)
        if len("".join(t)) < 4 or set(t) <= park_words:
            continue
        hits = []
        for f in files:
            w = words(re.sub(r"\.\w+$", "", f))
            if NOT_A_PHOTO.search(f) or not any(w[i:i + len(t)] == t for i in range(len(w))):
                continue
            extra = sum(1 for x in w if x not in park_words and not x.isdigit()) - len(t)
            hits.append((5 * bool(UNLIKELY.search(f)) + extra, f))
        if hits:
            return min(hits)[1]
    return None


@functools.lru_cache(maxsize=None)
def files_from(start):
    """Commons file names that begin with these words. A plain A to Z list, so it answers when the search is too busy."""
    j = get(COMMONS_API, {"action": "query", "format": "json", "list": "allimages", "aiprefix": start, "ailimit": 500,
                          "aiprop": ""})
    return [f["name"].replace("_", " ") for f in j.get("query", {}).get("allimages", [])]


def search_files(ride, park, waits=(5, 0)):
    """Names of Commons files that may show this ride at this park, and whether the search answered."""
    ride = re.sub("[\u00ae\u2122]", "", ride).strip()
    for wait in waits:
        j = get(COMMONS_API, {"action": "query", "format": "json", "list": "search", "srsearch": f'"{ride}" "{park}"',
                              "srnamespace": 6, "srlimit": 50, "srprop": ""})
        if "error" not in j:
            return [h["title"][5:] for h in j.get("query", {}).get("search", [])], True
        time.sleep(wait)
    # The search is often too busy for shared computers like GitHub's. The A to Z list doesn't know which park a file
    # belongs to, so the park's name must be in the file's name too.
    need = set(words(park)) - {"park", "theme", "resort", "world"}
    return [f for f in files_from(ride) + files_from(park) if need and need <= set(words(f))], False


def find_new(cfg, budget_s=40, most=6):
    """Look for photos for up to `most` rides that have none, those open now first. Each ride is tried again after 90 days."""
    t0 = time.time()
    looked, waiting = load(LOOKED, {}), load(WAITING, {})
    picks = load(PICKS, {})
    no = {(s, i) for s, imgs in picks.get("_rejected", {}).items() for i in imgs}
    waiting = {s: {r: e for r, e in d.items() if not picks.get(s, {}).get(r) and (s, e["img"]) not in no}
               for s, d in waiting.items()}
    today, stale = date.today().isoformat(), (date.today() - timedelta(days=LOOK_AGAIN_DAYS)).isoformat()
    todo = []
    for p in cfg.get("parks", []):
        slug = p["slug"]
        for ride, r in load(os.path.join(ROOT, "docs", "rides", slug + ".json"), {}).get("rides", {}).items():
            if (r.get("photo") or r.get("kind") == "show" or NOT_A_RIDE.search(ride) or picks.get(slug, {}).get(ride)
                    or ride in waiting.get(slug, {}) or looked.get(slug, {}).get(ride, "") > stale):
                continue
            todo.append(((r.get("now") or {}).get("state") != "open", looked.get(slug, {}).get(ride, ""), slug, ride, p["label"]))
    found, searching = 0, True
    try:
        for _, _, slug, ride, label in sorted(todo)[:most]:
            if time.time() - t0 > budget_s:
                break
            park = re.sub(r"\s*\(.*?\)", "", label)
            files, answered = search_files(ride_names(ride)[-1], park, (5, 0) if searching else ())
            if searching and not answered:
                print("photos: the Commons search is too busy; using the A to Z list", file=sys.stderr)
            searching = answered
            img = best_file(ride, set(words(label)), [f for f in files if (slug, f) not in no])
            info = image_info(img) if img else None
            ph = download(slug, img, info) if info else None
            if ph:
                waiting.setdefault(slug, {})[ride] = dict(ph, img=img, found=today)
                found += 1
            looked.setdefault(slug, {})[ride] = today
            time.sleep(1)
    finally:
        dump(LOOKED, looked)
        dump(WAITING, {s: d for s, d in waiting.items() if d})
        if todo:
            print(f"photos: {len(todo)} rides without a photo left to look for; found {found} to check")


def tidy():
    """Delete photo files nothing refers to any more (rejected, replaced, or from an attraction's old Wikidata item)."""
    man, have, waiting = load(MANIFEST, None), load(PICKED, None), load(WAITING, {})
    if man is None or have is None:
        return
    used = {r["f"] for p in man["parks"].values() for r in p.get("rides", [])}
    used |= {v["f"] for d in have.values() for v in d.values() if v} | {e["f"] for d in waiting.values() for e in d.values()}
    for d in os.scandir(OUT):
        if d.is_dir():
            for f in os.scandir(d.path):
                if f"{d.name}/{f.name}" not in used:
                    os.remove(f.path)


def update(cfg, budget_s=90):
    t0 = time.time()
    try:
        with open(MANIFEST, encoding="utf-8") as f:
            man = json.load(f)
    except (OSError, ValueError):
        man = {"parks": {}}
    wikidata = {p["slug"]: p["wikidata"] for p in cfg.get("parks", []) if p.get("wikidata")}
    for slug, qid in wikidata.items():  # the id was set or corrected by hand: drop what the wrong item gave us
        if slug in man["parks"] and man["parks"][slug].get("qid") != qid:
            del man["parks"][slug]
    stale = (date.today() - timedelta(days=REFRESH_DAYS)).isoformat()
    todo = [p for p in cfg.get("parks", []) if (man["parks"].get(p["slug"]) or {}).get("checked", "") < stale]
    changed = False
    try:
        changed = update_visitors(man)
    except Exception as e:
        print(f"photos: visitor numbers: {e}", file=sys.stderr)
    for p in todo:
        if time.time() - t0 > budget_s:
            break
        slug = p["slug"]
        rec = {"checked": date.today().isoformat(), "qid": None, "rides": []}
        try:
            qid = p.get("wikidata") or find_park(p["label"], p.get("country"))
            rec["qid"] = qid
            if qid:
                old = {r["img"]: r for r in (man["parks"].get(slug) or {}).get("rides", [])}
                os.makedirs(os.path.join(OUT, slug), exist_ok=True)
                for q, e in list(park_rides(qid).items())[:MAX_PER_PARK]:
                    if time.time() - t0 > budget_s * 1.5:
                        break
                    if e["img"] in old and os.path.exists(os.path.join(OUT, old[e["img"]]["f"])):
                        r = dict(old[e["img"]], names=sorted(e["names"]))
                        rec["rides"].append(r)
                        continue
                    info = image_info(e["img"])
                    if not info:
                        continue
                    fn = f'{slug}/{hashlib.sha1(e["img"].encode()).hexdigest()[:10]}.jpg'
                    save_photo(get(info["thumb"], raw=True), fn)
                    rec["rides"].append({"names": sorted(e["names"]), "img": e["img"], "f": fn, "by": info["by"],
                                         "lic": info["lic"], "page": info["page"], "qid": q})
                    time.sleep(0.3)
        except Exception as e:  # one park failing must not stop the collector
            print(f"photos: {slug}: {e}", file=sys.stderr)
            continue
        rec["visitors"] = (man["parks"].get(slug) or {}).get("visitors")
        man["parks"][slug] = rec
        changed = True
        print(f"photos: {slug}: {rec['qid']} {len(rec['rides'])} photos")
    if changed:
        os.makedirs(OUT, exist_ok=True)
        with open(MANIFEST, "w", encoding="utf-8") as f:
            json.dump(man, f, ensure_ascii=False, indent=0, sort_keys=True)


if __name__ == "__main__":
    with open(os.path.join(ROOT, "config.json"), encoding="utf-8") as f:
        update(json.load(f), budget_s=float(sys.argv[1]) if len(sys.argv) > 1 else 90)
