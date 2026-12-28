"""Upload finished reels to the YouTube channel, always as PRIVATE. Three kinds then turn public by themselves at a set time.

  python youtube_upload.py           upload the waiting reels
  python youtube_upload.py --again ID   upload a reel that was remade after it had already gone up
  python youtube_upload.py --again ID --deleted VIDEO   upload it again because Daz deleted that YouTube video
  python youtube_upload.py --manual ID  note that Daz has just uploaded this reel by hand; uploads nothing
  python youtube_upload.py --waiting print how many reels could go up right now (the collector asks this); uploads nothing
  python youtube_upload.py --email ID   send Daz the upload email for this reel as a test; uploads nothing
  python youtube_upload.py --check   only test that the Google sign-in works; uploads nothing

The nightly reel job leaves each reel on this repository's "reels" release as two files:
  <id>.mp4    the video
  <id>.json   {"title": ..., "description": ..., "tags": [...], "date": "YYYY-MM-DD"}
The date is the day the reel is about. Reels whose date has passed are never uploaded.
On 25 December only the reels that fill the gap are uploaded: "availability-..." (Daz, 22 Dec; the 26th is allowed since 26 Dec).
At most MAX_A_DAY new reels go up on one day, UK time (Daz, 22 Dec). A reel sent again with --again replaces an earlier
one, so it doesn't count towards that.
YouTube itself takes only so many uploads per channel in any 24 hours, replacements included: about 6 to 8 by Daz's
reckoning, and on 22 Dec it refused the 11th. So every upload counts towards MAX_IN_24H, and the rest wait.
Order: tomorrow's top parks, then the ride timeline, then the others, which leave room for those two.
A reel that has to wait, or that YouTube refuses because of its limit, is tried again by itself: the collector
(collect.yml) starts youtube.yml again when there's room. For --again that is remembered in <id>.again.json on the release.
Videos Daz uploads by hand use up YouTube's limit too, but only count here once they're noted with --manual.
--now ignores MAX_IN_24H and doesn't try again later. A reel whose .json says "hold": true only goes up with --again.

Before a reel is sent, <id>.youtube.json is added to the release. GitHub refuses a second file with
the same name, so a reel can't go up twice, even if two runs overlap. If an upload breaks off in a
way that leaves it unclear whether YouTube kept the video, that file stays and the reel isn't tried
again: look in YouTube Studio, and delete the file from the release to retry.

--again works only when the video on the release is newer than the one already sent, and only once per
video file. It can't remove the old video from YouTube: delete that in YouTube Studio.
With --deleted the video needn't be newer. It works once for each deleted YouTube video. Our sign-in can't look at the
channel, so only use it when Daz has said that video is gone.

Only the kinds of reel in PUBLISH, Daz's timetable (22 Dec), go up by themselves. Any other reel needs --again.
Going public (Daz, 22 Dec): the reels in PUBLISH are uploaded as private with YouTube's own scheduled publish time, UK clock
time. Daz can watch them first and stop them in YouTube Studio. A reel that arrives late goes public NOTICE after its
upload, so there's still time to stop it, but never once the day it's about has passed. Every other reel stays private
with no publish time, until Daz makes it public. So does a remade reel sent with --again without --deleted, because the
earlier version may still be on the channel.

After each upload Daz gets an email with the reel's details (Daz, 22 Dec). GitHub sends it: we add a comment that mentions the
repository's owner to one issue, NOTES_TITLE. The repository is public, so nothing private may go in it.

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
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

GITHUB_API = "https://api.github.com"
TOKEN_URL = "https://oauth2.googleapis.com/token"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
UPLOAD_SCOPES = {"https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube"}
RELEASE_TAG = "reels"
MARKER = ".youtube.json"
NOTES_TITLE = "YouTube uploads"  # the issue whose comments GitHub emails to Daz
CATEGORY = "19"  # Travel & Events
NO_UPLOAD_DAYS = {(12, 25)}  # (month, day); the same as NO_VIDEO_EVENINGS in reels.py
GAP_REELS = "availability-"  # these may go up then too; see availability_reel.py
MAX_A_DAY = 3
MAX_IN_24H = 6
AGAIN = ".again.json"  # a request to send a reel again that is still waiting
EVENING_REELS = ("-top5-", "-timeline-")  # made in the evening about the next day; first in the queue, in this order
UK = ZoneInfo("Europe/London")
# start of the reel's id: (days after the date it's about, UK time, only on this weekday)
PUBLISH = {"uk-top5-": (-1, time(17, 30), None), "uk-timeline-": (0, time(7), None), "availability-uk-": (0, time(9), 5)}
NOTICE = timedelta(minutes=30)  # least time between the upload and going public
KEYS = ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN")


class UploadError(Exception):
    """unsure=True means YouTube may have kept the video, so it must not be sent again."""

    def __init__(self, message, unsure=False):
        super().__init__(message)
        self.unsure = unsure


class LimitReached(UploadError):
    """YouTube takes no more uploads from the channel for now. Nothing was uploaded."""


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


def video_length(video):
    """Seconds, from the MP4's "mvhd" header, or None if it can't be read."""
    i = video.find(b"mvhd") + 4
    if i < 4 or len(video) < i + 32:
        return None
    number = lambda at, size: int.from_bytes(video[i + at:i + at + size], "big")
    scale, length = (number(20, 4), number(24, 8)) if video[i] == 1 else (number(12, 4), number(16, 4))
    return length / scale if scale else None


def email_daz(heading, snippet, video, publish, video_id=None):
    """Comment on the NOTES_TITLE issue, which GitHub emails to the repository's owner. Never raises: the upload is done."""
    try:
        repo = os.environ["GITHUB_REPOSITORY"]
        issues = f"{GITHUB_API}/repos/{repo}/issues"
        issue = next((i for i in gh("GET", issues + "?state=all&creator=github-actions%5Bbot%5D&per_page=100")
                      if i["title"] == NOTES_TITLE and "pull_request" not in i), None)
        if not issue:
            issue = gh("POST", issues, json.dumps({"title": NOTES_TITLE, "body": (
                "The upload job adds a comment here after each video it uploads to YouTube.")}).encode())
        if not issue.get("locked"):
            gh("PUT", issue["url"] + "/lock", b"{}")  # so nobody else can comment
        seconds = video_length(video)
        lines = [f"**{snippet['title']}**", heading,
                 "- **Goes public:** " + (f"{publish.astimezone(UK):%A %-d %B at %H:%M} UK time" if publish
                                          else "not by itself, it stays private"),
                 "- **Length:** " + (f"{seconds:.0f} seconds" if seconds else "unknown")]
        if video_id:
            lines += [f"- **Watch or stop it in YouTube Studio:** https://studio.youtube.com/video/{video_id}/edit",
                      f"- **Link once it's public:** https://youtube.com/shorts/{video_id}"]
        body = "\n".join([lines[0], "", lines[1], "", *lines[2:], "", "**Description:**", "",
                          *("> " + x for x in snippet["description"].splitlines()), "", f"@{repo.split('/')[0]}"])
        print("Emailed the details to Daz through GitHub:", gh("POST", issue["url"] + "/comments", json.dumps({"body": body}).encode())["html_url"])
        return True
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as e:
        print(f"::warning::The upload email couldn't be sent: {e!r}")
        return False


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


def publish_time(reel_id, day, now):
    """When this reel should turn public by itself, or None if it stays private. `day` is the date it's about."""
    plan = next((p for start, p in PUBLISH.items() if reel_id.startswith(start)), None)
    if not plan or plan[2] not in (None, day.weekday()):
        return None
    when = max(datetime.combine(day + timedelta(days=plan[0]), plan[1], UK).astimezone(timezone.utc),
               (now + NOTICE + timedelta(seconds=59)).replace(second=0, microsecond=0))
    local = when.astimezone(UK).date()
    if local > day or ((local.month, local.day) in NO_UPLOAD_DAYS and not reel_id.startswith(GAP_REELS)):
        return None
    return when


def video_details(meta, publish=None):
    title, description = meta["title"].strip(), meta.get("description", "").strip()
    if not title or len(title) > 100:
        raise UploadError(f"the title must be 1 to 100 characters, not {len(title)}")
    if len(description.encode()) > 5000:
        raise UploadError("the description is longer than 5,000 bytes")
    if re.search("[<>]", title + description):
        raise UploadError("YouTube doesn't allow < or > in the title or description")
    status = {"privacyStatus": "private", "selfDeclaredMadeForKids": False}
    if meta.get("ai"):  # a realistic AI person (presenter.py): YouTube's rules say this must be declared
        status["containsSyntheticMedia"] = True
    if publish:
        status["publishAt"] = publish.strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"snippet": {"title": title, "description": description, "tags": meta.get("tags", []),
                        "categoryId": CATEGORY, "defaultLanguage": "en-GB"},
            "status": status}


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
        why = reason(e)
        if "exceeded the number of videos" in why:
            raise LimitReached("YouTube's own upload limit is reached")
        raise UploadError(f"YouTube refused the upload: {why}")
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
    if details["status"].get("containsSyntheticMedia") and not reply.get("status", {}).get("containsSyntheticMedia"):
        print(f"::warning::YouTube didn't confirm the AI setting of {video_id}. Check it in YouTube Studio.")
    if "publishAt" in details["status"] and not reply.get("status", {}).get("publishAt"):
        print(f"::warning::YouTube didn't confirm the publish time of {video_id}. Check it in YouTube Studio.")
    return video_id


# --------------------------------------------------------------------------------------------------

def read_json(assets, name):
    return json.loads(gh("GET", assets[name]["url"], accept="application/octet-stream"))


def send_reel(token, release, assets, reel_id, marker_name):
    """Upload one reel. Returns True if it was sent."""
    meta = read_json(assets, reel_id + ".json")
    replaces = marker_name != reel_id + MARKER and ".deleted-" not in marker_name  # an earlier version may still be up
    publish = None if replaces else publish_time(reel_id, date.fromisoformat(meta["date"]), datetime.now(timezone.utc))
    details = video_details(meta, publish)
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
    goes = f"goes public {publish.astimezone(UK):%A %-d %B at %H:%M} UK time" if publish else "stays private"
    print(f"{reel_id}: uploaded as private, {goes}. \"{details['snippet']['title']}\" https://studio.youtube.com/video/{video_id}/edit")
    email_daz("Uploaded to YouTube as private.", details["snippet"], video, publish, video_id)
    return True


def sent_on(assets, day):
    """How many different reels were sent for the first time on `day` (UK). Markers of reels sent again (<id>.<something>...) don't count."""
    return sum(1 for n, a in assets.items() if n.endswith(MARKER) and "." not in n[:-len(MARKER)]
               and datetime.fromisoformat(a["created_at"].replace("Z", "+00:00")).astimezone(UK).date() == day)


def sent_since(assets, when):
    """How many uploads of any kind, replacements included, were made after `when`."""
    return sum(1 for n, a in assets.items() if n.endswith(MARKER)
               and datetime.fromisoformat(a["created_at"].replace("Z", "+00:00")) > when)


def rank(reel_id):
    return next((i for i, kind in enumerate(EVENING_REELS) if kind in reel_id), len(EVENING_REELS))


def again_marker(assets, reel_id, deleted):
    """(marker name, None) for sending this reel again, or (None, why not)."""
    video, sent = assets.get(reel_id + ".mp4"), assets.get(reel_id + MARKER)
    if not video or reel_id + ".json" not in assets:
        return None, "isn't a finished reel"
    if not sent:
        return reel_id + MARKER, None  # held back until now
    if not deleted and video["updated_at"] <= sent["updated_at"]:
        return None, "hasn't been remade since it was sent"
    name = f"{reel_id}.{f'deleted-{deleted}' if deleted else video['id']}{MARKER}"
    return (None, "has already been sent again") if name in assets else (name, None)


def find_waiting(assets, today):
    """[(reel id, marker name, sent again?)] of every reel that should go up, most urgent first."""
    out = {}
    for n in assets:
        if n.endswith(AGAIN):
            reel_id = n[:-len(AGAIN)]
            marker, _ = again_marker(assets, reel_id, read_json(assets, n).get("deleted"))
            if marker:
                out[reel_id] = (reel_id, marker, True)
    for n in assets:
        reel_id = n[:-5]
        if (n.endswith(".json") and n.startswith(tuple(PUBLISH)) and not n.endswith((MARKER, AGAIN)) and reel_id not in out
                and reel_id + ".mp4" in assets and reel_id + MARKER not in assets):
            out[reel_id] = (reel_id, reel_id + MARKER, False)
    quiet = (today.month, today.day) in NO_UPLOAD_DAYS
    ready = []
    for w in out.values():
        try:
            meta = read_json(assets, w[0] + ".json")
            if (date.fromisoformat(meta["date"]) >= today and (w[2] or not meta.get("hold"))
                    and (not quiet or w[0].startswith(GAP_REELS))):
                ready.append(w)
        except (OSError, ValueError, KeyError, TypeError) as e:
            print(f"::warning::{w[0]}: can't read its details, skipped: {e!r}", file=sys.stderr)
    return sorted(ready, key=lambda w: (rank(w[0]), w[0]))


def reserved(assets, today):
    """Places other reels must leave free: one for each of tomorrow's evening reels that hasn't gone up yet."""
    tomorrow = today + timedelta(days=1)
    if (today.month, today.day) in NO_UPLOAD_DAYS:
        return 0
    return sum(1 for kind in EVENING_REELS
               if not any(n.endswith(tomorrow.isoformat() + MARKER) and kind in n for n in assets))


def choose(assets, today, now):
    """(reels to send now, reels that wait), within both limits."""
    room = MAX_IN_24H - sent_since(assets, now - timedelta(hours=24))
    new, keep = MAX_A_DAY - sent_on(assets, today), reserved(assets, today)
    send, wait = [], []
    for w in find_waiting(assets, today):
        evening = rank(w[0]) < len(EVENING_REELS)
        if (w[2] or new > 0) and room > (0 if evening else keep):
            send.append(w)
            room -= 1
            new -= not w[2]
            keep -= evening and keep > 0 and (today + timedelta(days=1)).isoformat() in w[0]
        else:
            wait.append(w)
    return send, wait


def main():
    ap = argparse.ArgumentParser(description="Upload finished reels to YouTube as private videos.")
    ap.add_argument("--check", action="store_true", help="only test the Google sign-in")
    ap.add_argument("--again", metavar="ID", help="upload this remade reel, although an earlier version went up")
    ap.add_argument("--deleted", metavar="VIDEO", help="with --again: YouTube id of the earlier upload Daz has deleted")
    ap.add_argument("--now", action="store_true", help="with --again: try even if MAX_IN_24H is reached, and don't try again later")
    ap.add_argument("--manual", metavar="ID", help="note that Daz has just uploaded this reel by hand")
    ap.add_argument("--email", metavar="ID", help="send Daz the upload email for this reel as a test")
    ap.add_argument("--waiting", action="store_true", help="print how many reels could go up right now")
    args = ap.parse_args()
    now = datetime.now(timezone.utc)
    today = now.astimezone(UK).date()
    if args.waiting:
        print(len(choose(get_release(os.environ["GITHUB_REPOSITORY"])[1], today, now)[0]))
        return 0
    if args.email:
        assets = get_release(os.environ["GITHUB_REPOSITORY"])[1]
        meta = read_json(assets, args.email + ".json")
        video = gh("GET", assets[args.email + ".mp4"]["url"], accept="application/octet-stream")
        ok = email_daz("This is a test. Nothing was uploaded, so there are no links.", video_details(meta)["snippet"], video,
                       publish_time(args.email, date.fromisoformat(meta["date"]), now))
        return 0 if ok else 1
    if args.manual:
        release, assets = get_release(os.environ["GITHUB_REPOSITORY"])
        if args.manual + ".json" not in assets:
            print(f"::error::{args.manual} isn't a reel on the release.")
            return 1
        info = {"reel": args.manual, "manual": now.isoformat(timespec="seconds")}
        # the plain marker stops the reel being sent; if it's already there, a second one counts this upload
        if args.manual + MARKER in assets or not add_marker(release, args.manual + MARKER, info):
            add_marker(release, f"{args.manual}.manual-{now:%H%M%S}{MARKER}", info)
        if args.manual + AGAIN in assets:
            gh("DELETE", assets[args.manual + AGAIN]["url"])
        print(f"{args.manual}: noted as uploaded by hand.")
        return 0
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

    release, assets = get_release(os.environ["GITHUB_REPOSITORY"])
    if args.again:
        marker, problem = again_marker(assets, args.again, args.deleted)
        if problem:
            print(f"::error::{args.again} {problem}.")
            return 1
        if args.now:
            if date.fromisoformat(read_json(assets, args.again + ".json")["date"]) < today:
                print(f"{args.again}: its date has passed, skipped.")
                return 0
            send, wait = [(args.again, marker, True)], []
        else:  # remember the request first, so that it's kept if there's no room
            if args.again + AGAIN in assets:
                gh("DELETE", assets[args.again + AGAIN]["url"])
            assets[args.again + AGAIN] = add_marker(release, args.again + AGAIN, {"reel": args.again, "deleted": args.deleted or None})
    if not args.now:
        send, wait = choose(assets, today, now)
    for reel_id, _, _ in wait:
        print(f"{reel_id}: waits, because the upload limits leave no room for it yet.")
    if not send:
        print("No reels to upload now.")
        return 0
    failed = False
    for reel_id, marker_name, _ in send:
        try:
            send_reel(token, release, assets, reel_id, marker_name)
            if reel_id + AGAIN in assets:
                gh("DELETE", assets[reel_id + AGAIN]["url"])
        except LimitReached as e:
            print(f"::warning::{reel_id}: {e}." + ("" if args.now else " It will be tried again later."))
            break  # the others would be refused too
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
