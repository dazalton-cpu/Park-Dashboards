#!/usr/bin/env python3
"""Freely licensed ride photos from Wikidata / Wikimedia Commons.

For each attraction in config.json: find its Wikidata item, list the rides Wikidata says are part of it (or located in it)
that have a main image, and save a small copy of each image with the photographer and licence. Only images under a free
licence (CC0, public domain, CC BY, CC BY-SA) are kept. build.py matches them to our ride names by name.

Wikidata only knows a few rides per park, so ride_photos.json adds hand-picked Commons files, keyed by our own ride names:
{slug: {ride: {"img": Commons file name, "ok": true once someone has looked at it and it shows that ride}}}. fetch_picked()
downloads them; build.py shows only the ones marked ok. A ride set to null shows no photo at all (the automatic match was wrong).

Run from collect.py with a time budget; each park is looked up again after a week.
Output: docs/photos/<park slug>/<n>.jpg, docs/photos/photos.json (automatic) and docs/photos/picked.json (hand-picked)
"""
import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "docs", "photos")
MANIFEST = os.path.join(OUT, "photos.json")
PICKS = os.path.join(ROOT, "ride_photos.json")
PICKED = os.path.join(OUT, "picked.json")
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


def fetch_picked(budget_s=60):
    """Download the hand-picked photos in ride_photos.json that we don't have yet."""
    t0 = time.time()
    with open(PICKS, encoding="utf-8") as f:
        want = {(slug, e["img"]) for slug, rides in json.load(f).items() for e in rides.values() if e}
    try:
        with open(PICKED, encoding="utf-8") as f:
            have = json.load(f)
    except (OSError, ValueError):
        have = {}
    todo = sorted((s, i) for s, i in want if i not in have.get(s, {}))
    if not todo:
        return
    got = 0
    try:
        for n in range(0, len(todo), 50):
            infos = image_infos(sorted({i for _, i in todo[n:n + 50]}))
            for slug, img in todo[n:n + 50]:
                if time.time() - t0 > budget_s:
                    return
                info = infos.get(img)
                if not info:  # remember it, so we don't ask again every 15 minutes
                    have.setdefault(slug, {})[img] = None
                    print(f"photos: {slug}: {img}: missing or not free", file=sys.stderr)
                    continue
                fn = f'{slug}/{hashlib.sha1(img.encode()).hexdigest()[:10]}.jpg'
                os.makedirs(os.path.join(OUT, slug), exist_ok=True)
                try:
                    body = get(info["thumb"], raw=True)
                except urllib.error.HTTPError as e:
                    if e.code in (429, 503):  # asked to slow down: carry on next run
                        raise
                    print(f"photos: {slug}: {img}: {e}", file=sys.stderr)
                    continue
                with open(os.path.join(OUT, fn), "wb") as f:
                    f.write(body)
                have.setdefault(slug, {})[img] = {"f": fn, "by": info["by"], "lic": info["lic"], "page": info["page"]}
                got += 1
                time.sleep(0.5)
    finally:  # keep what we have even if Wikimedia asks us to slow down
        with open(PICKED, "w", encoding="utf-8") as f:
            json.dump(have, f, ensure_ascii=False, indent=0, sort_keys=True)
        print(f"photos: {got} of {len(todo)} hand-picked photos downloaded")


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
                    with open(os.path.join(OUT, fn), "wb") as f:
                        f.write(get(info["thumb"], raw=True))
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
