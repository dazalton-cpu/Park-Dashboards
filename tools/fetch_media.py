"""One-off helper (GitHub Actions): download chosen freely licensed Wikimedia Commons videos/audio, make small
review copies (480p MP4 with sound, plus the sound as OGG) and save them in the "media-candidates" release so the
reel scripts can be checked against them. Usage: fetch_media.py "File A.webm|File B.ogg" OUTDIR [full]
With "full", videos are kept at 1080p (names start "hd_"). Photos are always kept as they are.
To keep only part of a video, add its start and end in seconds: "File A.webm@37-52"."""
import hashlib, os, subprocess, sys, time, urllib.parse, urllib.request

UA = "ThemeParkClockReels/1.0 (https://themeparkclock.co.uk)"


def url(name, transcode=None):
    n = name.replace(" ", "_")
    h = hashlib.md5(n.encode()).hexdigest()
    q = urllib.parse.quote(n)
    base = f"https://upload.wikimedia.org/wikipedia/commons/{h[0]}/{h[:2]}/{q}"
    if transcode:
        return f"https://upload.wikimedia.org/wikipedia/commons/transcoded/{h[0]}/{h[:2]}/{q}/{q}.{transcode}"
    return base


def fetch(u, path):
    for i in range(4):
        try:
            req = urllib.request.Request(u, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=300) as r, open(path, "wb") as f:
                while True:
                    b = r.read(1 << 20)
                    if not b:
                        break
                    f.write(b)
            return True
        except Exception as e:
            print("retry", u, e); time.sleep(20 * (i + 1))
    return False


def main(names, out, full=False):
    os.makedirs(out, exist_ok=True)
    for name in [n.strip() for n in names.split("|") if n.strip()]:
        cut = ["-t", "300"]
        if "@" in name and name.rsplit("@", 1)[1].replace("-", "").isdigit():
            name, part = name.rsplit("@", 1)
            a, b = map(int, part.split("-"))
            cut = ["-ss", str(a), "-t", str(b - a)]
        stem = os.path.splitext(name.replace(" ", "_"))[0][:60]
        src = os.path.join(out, "src")
        video = name.lower().endswith((".webm", ".ogv", ".mp4", ".mpg"))
        if name.lower().endswith((".jpg", ".jpeg", ".png")):
            ok = fetch(url(name), os.path.join(out, "photo_" + stem + os.path.splitext(name)[1].lower()))
            print("OK" if ok else "FAILED", name)
            time.sleep(3)
            continue
        ok = (video and fetch(url(name, "1080p.vp9.webm" if full else "480p.vp9.webm"), src)) or fetch(url(name), src)
        if not ok:
            print("FAILED", name); continue
        if video:
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", src, *cut, "-vf", "scale=-2:'min(1080,ih)'" if full else "scale=-2:480",
                            "-c:v", "libx264", "-preset", "veryfast", "-crf", "19" if full else "26", "-c:a", "aac", "-b:a", "128k",
                            os.path.join(out, ("hd_" if full else "") + stem + ".mp4")], check=False)
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", src, *cut, "-vn", "-ac", "2", "-ar", "44100",
                        "-c:a", "libvorbis", "-q:a", "6", os.path.join(out, stem + ".ogg")], check=False)
        os.remove(src)
        print("OK", name)
        time.sleep(3)


main(sys.argv[1], sys.argv[2], "full" in sys.argv[3:])
