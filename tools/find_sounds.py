"""One-off helper (run in GitHub Actions; the dev sandbox is rate-limited by Wikimedia): search Wikimedia Commons for
freely licensed theme park sounds (roller coasters, screams, laughter, crowds), download the audio candidates and
write a report. Also lists (without downloading) freely licensed videos of UK parks for the reels.
Only CC0 / public domain / CC BY / CC BY-SA, so commercial use is allowed with credit."""
import json, os, re, subprocess, sys, time, urllib.parse, urllib.request

UA = "ThemeParkClockReels/1.0 (https://themeparkclock.co.uk)"
API = "https://commons.wikimedia.org/w/api.php"
OK = re.compile(r"^(cc0|public domain|pd|cc by(-sa)? [\d.]+)", re.I)
AUDIO = ["roller coaster", "rollercoaster", "Achterbahn", "amusement park", "theme park", "funfair", "fairground",
         "scream", "screaming", "laughter", "laughing", "children laughing", "crowd cheering", "crowd"]
VIDEO = ["Chessington", "Alton Towers", "Legoland Windsor", "Paultons Park", "Thorpe Park", "Blackpool Pleasure Beach",
         "Flamingo Land", "roller coaster", "rollercoaster", "theme park", "amusement park"]
OUT = sys.argv[1] if len(sys.argv) > 1 else "sounds_out"
strip = lambda s: re.sub(r"<[^>]+>", "", s or "").strip()


def get(params):
    params.update(format="json", formatversion="2")
    for i in range(5):
        try:
            req = urllib.request.Request(API + "?" + urllib.parse.urlencode(params), headers={"User-Agent": UA})
            return json.load(urllib.request.urlopen(req, timeout=60))
        except Exception as e:
            print("retry", e); time.sleep(10 * (i + 1))
    return {}


def search(q, kind, seen):
    r = get({"action": "query", "generator": "search", "gsrsearch": f"{q} filetype:{kind}", "gsrnamespace": 6,
             "gsrlimit": 50, "prop": "imageinfo|categories", "iiprop": "url|extmetadata|size|mime", "cllimit": 20})
    rows = []
    print(f"{kind} '{q}':", len((r.get("query") or {}).get("pages", [])), "results", "" if r.get("query") else json.dumps(r)[:300])
    for p in (r.get("query") or {}).get("pages", []):
        t = p["title"]
        if t in seen or not p.get("imageinfo") or t.startswith("File:LL-"):
            continue
        seen.add(t)
        ii = p["imageinfo"][0]; m = ii.get("extmetadata", {})
        lic = (m.get("LicenseShortName") or {}).get("value", "")
        rows.append({"q": q, "kind": kind, "title": t, "lic": lic, "url": ii.get("url"), "page": ii.get("descriptionurl"),
                     "size": ii.get("size"), "w": ii.get("width"), "h": ii.get("height"), "dur": ii.get("duration"),
                     "by": strip((m.get("Artist") or {}).get("value"))[:120],
                     "desc": strip((m.get("ImageDescription") or {}).get("value"))[:400],
                     "cats": [c["title"] for c in p.get("categories", [])],
                     "ok": bool(OK.match(lic)) and not re.search(r"\bNC\b|\bND\b", lic)})
    time.sleep(2)
    return rows


def main():
    os.makedirs(OUT, exist_ok=True)
    seen, audio, video = set(), [], []
    for q in AUDIO:
        audio += search(q, "audio", seen)
    for q in VIDEO:
        video += search(q, "video", seen)
    for i, row in enumerate(audio):
        if not row["ok"] or (row["size"] or 0) > 60e6:
            continue
        src = os.path.join(OUT, f"raw{i}")
        try:
            req = urllib.request.Request(row["url"], headers={"User-Agent": UA})
            open(src, "wb").write(urllib.request.urlopen(req, timeout=120).read())
            wav = os.path.join(OUT, f"s{i:03d}.wav")
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", src, "-t", "40", "-ac", "1", "-ar", "44100", wav], check=True)
            row["file"] = os.path.basename(wav)
        except Exception as e:
            row["err"] = str(e)
        finally:
            if os.path.exists(src):
                os.remove(src)
        time.sleep(1.5)
    json.dump({"audio": audio, "video": video}, open(os.path.join(OUT, "report.json"), "w"), indent=1, ensure_ascii=False)
    for row in audio + video:  # the report in the log too (artifacts can't be fetched everywhere)
        if row["ok"]:
            print("ROW", json.dumps({k: row.get(k) for k in ("kind", "title", "lic", "by", "dur", "w", "h", "size", "file", "page", "desc")},
                                    ensure_ascii=False))
    print(len(audio), "audio,", sum(1 for r in audio if r.get("file")), "downloaded;", len(video), "videos listed")


main()
