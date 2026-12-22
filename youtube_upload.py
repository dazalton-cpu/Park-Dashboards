"""Upload finished reels to the YouTube channel, always as PRIVATE.

  python youtube_upload.py           upload the waiting reels
  python youtube_upload.py --again ID   upload a reel that was remade after it had already gone up
  python youtube_upload.py --again ID --deleted VIDEO   upload it again because Daz deleted that YouTube video
  python youtube_upload.py --check   only test that the Google sign-in works; uploads nothing

The nightly reel job leaves each reel on this repository's "reels" release as two files:
  <id>.mp4    the video
  <id>.json   {"title": ..., "description": ..., "tags": [...], "date": "YYYY-MM-DD"}
The date is the day the reel is about. Reels whose date has passed are never uploaded.
On 25 and 26 December only the reels that fill the gap are uploaded: "availability-..." (Daz, 22 Dec).
At most MAX_A_DAY reels go up on one day, UK time (Daz, 22 Dec). Any more wait for the next run. A remade reel
sent with --again replaces an earlier one, so it doesn't count.

Before a reel is sent, <id>.youtube.json is added to the release. GitHub refuses a second file with
the same name, so a reel can't go up twice, even if two runs overlap. If an upload breaks off in a
way that leaves it unclear whether YouTube kept the video, that file stays and the reel isn't tried
again: look in YouTube Studio, and delete the file from the release to retry.

--again works only when the video on the release is newer than the one already sent, and only once per
video file. It can't remove the old video from YouTube: delete that in YouTube Studio.
With --deleted the video needn't be newer. It works once for each deleted YouTube video. Our sign-in can't look at the
channel, so only use it when Daz has said that video is gone.

There is deliberately no option to publish: Daz watches each reel in YouTube Studio and makes it
public there.

Needs GH_TOKEN and GITHUB_REPOSITORY, plus the repository secrets YOUTUBE_CLIENT_ID,
YOUTUBE_CLIENT_SECRET and YOUTUBE_REFRESH_TOKEN. Without those three it does nothing.
"""
import argparse
import http.client
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime
from zoneinfo import ZoneInfo

GITHUB_API = "https://api.github.com"
TOKEN_URL = "https://oauth2.googleapis.com/token"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
UPLOAD_SCOPES = {"https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube"}
RELEASE_TAG = "reels"
MARKER = ".youtube.json"
CATEGORY = "19"  # Travel & Events
NO_UPLOAD_DAYS = {(12, 25), (12, 26)}  # (month, day); the same as NO_VIDEO_EVENINGS in reels.py
GAP_REELS = "availability-"  # these may go up on those days; see availability_reel.py
MAX_A_DAY = 3
KEYS = ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN")


class UploadError(Exception):
    """unsure=True means YouTube may have kept the video, so it must not be sent again."""

    def __init__(self, message, unsure=False):
        super().__init__(message)
        self.unsure = unsure


def fetch(method, url, headers=None, data=None, timeout=60):
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.headers, r.read()


def reason(err):
    """Google's own explanation of a refused request (never includes our keys)."""
    try:
        body = json.loads(err.read())
        e = body.get("error")
        detail = e.get("message") if isinstance(e, dict) else f"{e}: {body.get('error_description', '')}"
    except (ValueError, AttributeError, OSError):
        detail = ""
    return f"HTTP {err.code} {detail or ''}".strip()


# --- GitHub release -------------------------------------------------------------------------------

def gh(method, url, data=None, accept="application/vnd.github+json", ctype="application/json"):
    headers = {"Authorization": f"Bearer {os.environ['GH_TOKEN']}", "Accept": accept, "Content-Type": ctype}
    if accept == "application/octet-stream":
        # Assets redirect to a storage host, which must not be sent the GitHub token.
        req = urllib.request.Request(url, headers={"Accept": accept})
        req.add_unredirected_header("Authorization", headers["Authorization"])
        with urllib.request.urlopen(req, timeout=300) as r:
            return r.read()
    body = fetch(method, url, headers, data)[1]
    return json.loads(body) if body else None


def get_release(repo):
    try:
        release = gh("GET", f"{GITHUB_API}/repos/{repo}/releases/tags/{RELEASE_TAG}")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None, {}
        raise
    assets, page = {}, 1
    while True:
        batch = gh("GET", f"{GITHUB_API}/repos/{repo}/releases/{release['id']}/assets?per_page=100&page={page}")
        assets.update({a["name"]: a for a in batch if a["state"] == "uploaded"})
        if len(batch) < 100:
            return release, assets
        page += 1


def add_marker(release, name, info):
    """Returns the new asset, or None if there already is one with this name."""
    url = release["upload_url"].split("{")[0] + "?name=" + urllib.parse.quote(name)
    try:
        return gh("POST", url, json.dumps(info, indent=1).encode())
    except urllib.error.HTTPError as e:
        if e.code == 422:
            return None
        raise


# --- YouTube --------------------------------------------------------------------------------------

def access_token():
    form = {"client_id": os.environ["YOUTUBE_CLIENT_ID"].strip(),
            "client_secret": os.environ["YOUTUBE_CLIENT_SECRET"].strip(),
            "refresh_token": os.environ["YOUTUBE_REFRESH_TOKEN"].strip(),
            "grant_type": "refresh_token"}
    try:
        body = fetch("POST", TOKEN_URL, {"Content-Type": "application/x-www-form-urlencoded"},
                    urllib.parse.urlencode(form).encode())[1]
    except urllib.error.HTTPError as e:
        raise UploadError(f"Google refused the sign-in: {reason(e)}")
    except OSError as e:
        raise UploadError(f"couldn't reach Google to sign in: {e}")
    reply = json.loads(body)
    if not UPLOAD_SCOPES & set(reply.get("scope", "").split()):
        raise UploadError("the sign-in works but doesn't allow YouTube uploads (youtube.upload)")
    return reply["access_token"]


def video_details(meta):
    title, description = meta["title"].strip(), meta.get("description", "").strip()
    if not title or len(title) > 100:
        raise UploadError(f"the title must be 1 to 100 characters, not {len(title)}")
    if len(description.encode()) > 5000:
        raise UploadError("the description is longer than 5,000 bytes")
    if re.search("[<>]", title + description):
        raise UploadError("YouTube doesn't allow < or > in the title or description")
    return {"snippet": {"title": title, "description": description, "tags": meta.get("tags", []),
                        "categoryId": CATEGORY, "defaultLanguage": "en-GB"},
            "status": {"privacyStatus": "private", "selfDeclaredMadeForKids": False}}


def upload(token, details, video):
    """Send one video and return its YouTube id."""
    auth = {"Authorization": f"Bearer {token}"}
    try:
        headers, _ = fetch("POST", UPLOAD_URL + "?uploadType=resumable&part=snippet,status",
                          {**auth, "Content-Type": "application/json; charset=UTF-8",
                           "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(len(video))},
                          json.dumps(details).encode())
        session = headers["Location"]
    except urllib.error.HTTPError as e:
        raise UploadError(f"YouTube refused the upload: {reason(e)}")
    except OSError as e:
        raise UploadError(f"couldn't reach YouTube: {e}")
    if not session:
        raise UploadError("YouTube didn't say where to send the video")
    # From here YouTube may have the whole video even when the reply is lost.
    try:
        _, body = fetch("PUT", session, {**auth, "Content-Type": "video/mp4"}, video, timeout=600)
        reply = json.loads(body)
        video_id = reply["id"]
    except urllib.error.HTTPError as e:
        raise UploadError(f"YouTube refused the video: {reason(e)}", unsure=e.code >= 500)
    except (OSError, http.client.HTTPException, ValueError, KeyError) as e:
        raise UploadError(f"the upload broke off: {e!r}", unsure=True)
    privacy = reply.get("status", {}).get("privacyStatus")
    if privacy != "private":
        print(f"::error::{video_id} came back as {privacy!r}, not private. Check it in YouTube Studio.")
    return video_id


# --------------------------------------------------------------------------------------------------

def send_reel(token, release, assets, reel_id, marker_name):
    """Upload one reel. Returns True if it was sent."""
    meta = json.loads(gh("GET", assets[reel_id + ".json"]["url"], accept="application/octet-stream"))
    if date.fromisoformat(meta["date"]) < datetime.now(ZoneInfo("Europe/London")).date():
        print(f"{reel_id}: its date has passed, skipped.")
        return False
    details = video_details(meta)
    video = gh("GET", assets[reel_id + ".mp4"]["url"], accept="application/octet-stream")
    started = datetime.now(ZoneInfo("UTC")).isoformat(timespec="seconds")
    marker = add_marker(release, marker_name, {"reel": reel_id, "started": started})
    if marker is None:
        print(f"{reel_id}: another run has already taken it, skipped.")
        return False
    try:
        video_id = upload(token, details, video)
    except UploadError as e:
        if not e.unsure:
            gh("DELETE", marker["url"])  # YouTube has nothing, so the next run may try again
        raise
    print(f"{reel_id}: uploaded as private. https://studio.youtube.com/video/{video_id}/edit")
    return True


def sent_on(assets, day):
    """How many different reels were sent for the first time on `day` (UK). Markers of reels sent again (<id>.<something>...) don't count."""
    return sum(1 for n, a in assets.items() if n.endswith(MARKER) and "." not in n[:-len(MARKER)]
               and datetime.fromisoformat(a["created_at"].replace("Z", "+00:00")).astimezone(ZoneInfo("Europe/London")).date() == day)


def main():
    ap = argparse.ArgumentParser(description="Upload finished reels to YouTube as private videos.")
    ap.add_argument("--check", action="store_true", help="only test the Google sign-in")
    ap.add_argument("--again", metavar="ID", help="upload this remade reel, although an earlier version went up")
    ap.add_argument("--deleted", metavar="VIDEO", help="with --again: YouTube id of the earlier upload Daz has deleted")
    args = ap.parse_args()
    if args.deleted and not (args.again and re.fullmatch(r"[\w-]{11}", args.deleted)):
        print("::error::--deleted needs --again and an 11-character YouTube video id.")
        return 1

    missing = [k for k in KEYS if not os.environ.get(k, "").strip()]
    if missing:
        print(f"YouTube isn't set up yet (missing {', '.join(missing)}). Nothing uploaded.")
        return 0
    try:
        token = access_token()
    except UploadError as e:
        print(f"::error::{e}")
        return 1
    if args.check:
        print("The Google sign-in works and allows uploads. Nothing uploaded.")
        return 0

    today = datetime.now(ZoneInfo("Europe/London")).date()
    quiet = (today.month, today.day) in NO_UPLOAD_DAYS
    if quiet and args.again and not args.again.startswith(GAP_REELS):
        print("Only availability reels on 25 and 26 December. Nothing uploaded.")
        return 0

    release, assets = get_release(os.environ["GITHUB_REPOSITORY"])
    if args.again:
        video, sent = assets.get(args.again + ".mp4"), assets.get(args.again + MARKER)
        if not video or args.again + ".json" not in assets or not sent:
            print(f"::error::{args.again} isn't a finished reel that has been sent before.")
            return 1
        if not args.deleted and video["updated_at"] <= sent["updated_at"]:
            print(f"::error::{args.again} hasn't been remade since it was sent.")
            return 1
        version = f"deleted-{args.deleted}" if args.deleted else video["id"]
        waiting = {args.again: f"{args.again}.{version}{MARKER}"}
    else:
        waiting = {n[:-5]: n[:-5] + MARKER for n in sorted(assets)
                   if n.endswith(".json") and not n.endswith(MARKER)
                   and n[:-5] + ".mp4" in assets and n[:-5] + MARKER not in assets
                   and (not quiet or n.startswith(GAP_REELS))}
    if not waiting:
        print("No new reels to upload.")
        return 0
    failed = False
    left = MAX_A_DAY - sent_on(assets, today)
    for reel_id, marker_name in waiting.items():
        if not args.again and left <= 0:
            print(f"{reel_id}: {MAX_A_DAY} reels have gone up today, so it waits.")
            continue
        try:
            left -= send_reel(token, release, assets, reel_id, marker_name)
        except UploadError as e:
            failed = True
            note = " It won't be retried: check YouTube Studio for it first." if e.unsure else ""
            print(f"::error::{reel_id}: {e}.{note}")
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError) as e:
            failed = True
            print(f"::error::{reel_id}: {e!r}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
