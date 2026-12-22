#!/usr/bin/env python3
"""Look at the ride photos waiting to be checked, and switch the right ones on.

    python check_photos.py                  how many are waiting; writes numbered contact sheets to /tmp/photo-check/
    python check_photos.py approve 0,2,5    shows those on the site; every other photo on the sheets is rejected

Run "approve" on the same checkout as the sheets, then commit ride_photos.json. The collector does the rest: it moves the
approved photos to docs/photos/picked.json, deletes the rejected ones, and looks for another photo for those rides later.
Needs Pillow.
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
PHOTOS = os.path.join(ROOT, "docs", "photos")
PICKS = os.path.join(ROOT, "ride_photos.json")
SHEETS = "/tmp/photo-check"
COLS, ROWS, W, H = 6, 5, 330, 285


def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except OSError:
        return {}


def waiting():
    picks = load(PICKS)
    return [(slug, ride, e["img"], e["f"]) for slug, rides in sorted(load(os.path.join(PHOTOS, "waiting.json")).items())
            for ride, e in sorted(rides.items())
            if not picks.get(slug, {}).get(ride) and e["img"] not in picks.get("_rejected", {}).get(slug, [])]


def sheets(items):
    from PIL import Image, ImageDraw, ImageFont
    os.makedirs(SHEETS, exist_ok=True)
    for f in os.listdir(SHEETS):
        os.remove(os.path.join(SHEETS, f))
    font = ImageFont.load_default(15)
    for n in range(0, len(items), COLS * ROWS):
        page = items[n:n + COLS * ROWS]
        sheet = Image.new("RGB", (COLS * W, -(-len(page) // COLS) * H), "white")
        draw = ImageDraw.Draw(sheet)
        for j, (slug, ride, img, f) in enumerate(page):
            x, y = j % COLS * W, j // COLS * H
            im = Image.open(os.path.join(PHOTOS, f)).convert("RGB")
            im.thumbnail((W - 6, H - 52))
            sheet.paste(im, (x, y))
            draw.text((x + 2, y + H - 50), f"#{n + j} {ride[:36]}\n{slug[:18]} / {img[:26]}", fill="black", font=font)
        path = os.path.join(SHEETS, f"sheet{n // (COLS * ROWS)}.jpg")
        sheet.save(path, quality=85)
        print(path)
    with open(os.path.join(SHEETS, "items.json"), "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False)


def approve(numbers):
    items, picks = load(os.path.join(SHEETS, "items.json")), load(PICKS)
    for n, (slug, ride, img, _) in enumerate(items):
        if n in numbers:
            picks.setdefault(slug, {})[ride] = {"img": img, "ok": True}
        else:
            picks.setdefault("_rejected", {}).setdefault(slug, []).append(img)
    with open(PICKS, "w", encoding="utf-8") as f:
        json.dump(picks, f, ensure_ascii=False, indent=1)
    print(f"{len(numbers)} switched on, {len(items) - len(numbers)} rejected")


if __name__ == "__main__":
    if sys.argv[1:2] == ["approve"]:
        approve({int(x) for x in "".join(sys.argv[2:]).split(",") if x})
    else:
        todo = waiting()
        print(f"{len(todo)} photos waiting")
        if todo:
            sheets(todo)
