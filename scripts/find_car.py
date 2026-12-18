#!/usr/bin/env python3
import argparse
import collections
import datetime as dt
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

BASE = "https://traffic.shtrack.net"
UA = "find-my-car-skill/1.0"
SOFIA = ZoneInfo("Europe/Sofia")
UTC = dt.timezone.utc
EXTS = {".heic", ".heif", ".jpg", ".jpeg", ".png", ".dng", ".tif", ".tiff"}
CACHE = os.path.join(os.path.expanduser("~"), ".cache", "find-my-car")
MAX_KM = 30
MAX_SITES = 3
SLOW_KMH = 50
FAST_KMH = 200
TYPICAL_KMH = 110
VERIFY_LIMIT = 8


def log(*a):
    print(*a, file=sys.stderr, flush=True)


class Client:
    def __init__(self, delay):
        self.delay = delay
        self.last = 0.0
        self.requests = 0
        os.makedirs(CACHE, exist_ok=True)

    def _wait(self):
        gap = self.delay - (time.time() - self.last)
        if gap > 0:
            time.sleep(gap)
        self.last = time.time()

    def _open(self, req):
        for attempt in range(6):
            self._wait()
            try:
                self.requests += 1
                with urllib.request.urlopen(req, timeout=120) as r:
                    return json.load(r)
            except urllib.error.HTTPError as e:
                if e.code != 429:
                    raise
                wait = e.headers.get("Retry-After")
                wait = int(wait) if wait and wait.isdigit() else 30 * (attempt + 1)
                wait = min(wait, 180)
                log(f"  the site asked to slow down, waiting {wait}s")
                time.sleep(wait)
        raise SystemExit("The site keeps rate limiting. Try again in a few minutes.")

    def get(self, path, max_age=86400):
        f = os.path.join(CACHE, path.replace("/", "_"))
        if os.path.exists(f) and time.time() - os.path.getmtime(f) < max_age:
            return json.load(open(f))
        data = self._open(urllib.request.Request(f"{BASE}/{path}", headers={"User-Agent": UA}))
        json.dump(data, open(f, "w"))
        return data

    def search(self, body):
        key = hashlib.sha1(json.dumps(body, sort_keys=True).encode()).hexdigest()[:20]
        f = os.path.join(CACHE, f"search_{key}.json")
        if os.path.exists(f):
            return json.load(open(f))
        req = urllib.request.Request(
            f"{BASE}/search",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "User-Agent": UA},
        )
        data = self._open(req)
        json.dump(data, open(f, "w"))
        return data


def collect(paths):
    out = []
    for p in paths:
        p = os.path.expanduser(p)
        if os.path.isdir(p):
            for name in sorted(os.listdir(p)):
                if os.path.splitext(name)[1].lower() in EXTS:
                    out.append(os.path.join(p, name))
        elif os.path.isfile(p):
            out.append(p)
        else:
            log(f"skip {p}: not found")
    return out


def parse_exif_time(s):
    s = s.strip().replace("Z", "")
    for fmt in ("%Y:%m:%d %H:%M:%S.%f", "%Y:%m:%d %H:%M:%S"):
        try:
            return dt.datetime.strptime(s[:26], fmt)
        except ValueError:
            pass
    return None


def read_exiftool(files):
    cmd = ["exiftool", "-j", "-n", "-GPSLatitude", "-GPSLongitude", "-GPSDateTime",
           "-DateTimeOriginal", "-OffsetTimeOriginal", "-GPSSpeed", "-GPSSpeedRef"] + files
    raw = subprocess.run(cmd, capture_output=True, text=True).stdout
    photos = []
    for r in json.loads(raw or "[]"):
        when, basis = None, None
        if r.get("GPSDateTime"):
            t = parse_exif_time(str(r["GPSDateTime"]))
            if t:
                when, basis = t.replace(tzinfo=UTC), "gps"
        if not when and r.get("DateTimeOriginal"):
            t = parse_exif_time(str(r["DateTimeOriginal"]))
            off = str(r.get("OffsetTimeOriginal") or "")
            if t and len(off) == 6:
                sign = -1 if off[0] == "-" else 1
                delta = dt.timedelta(hours=int(off[1:3]), minutes=int(off[4:6])) * sign
                when, basis = (t - delta).replace(tzinfo=UTC), "camera clock"
            elif t:
                when, basis = t.replace(tzinfo=SOFIA).astimezone(UTC), "camera clock, assumed Bulgarian time"
        speed = r.get("GPSSpeed")
        if speed is not None:
            ref = str(r.get("GPSSpeedRef") or "K").upper()[:1]
            speed = float(speed) * {"K": 1, "M": 1.609344, "N": 1.852}.get(ref, 1)
        photos.append({"file": r["SourceFile"], "lat": r.get("GPSLatitude"), "lon": r.get("GPSLongitude"),
                       "utc": when, "time_basis": basis, "speed_kmh": speed})
    return photos


def read_mdls(files):
    photos = []
    for f in files:
        vals = {}
        for name in ("kMDItemLatitude", "kMDItemLongitude", "kMDItemContentCreationDate", "kMDItemSpeed"):
            v = subprocess.run(["mdls", "-raw", "-name", name, f], capture_output=True, text=True).stdout.strip()
            vals[name] = None if v in ("", "(null)") else v
        when = None
        if vals["kMDItemContentCreationDate"]:
            try:
                when = dt.datetime.strptime(vals["kMDItemContentCreationDate"][:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
            except ValueError:
                pass
        photos.append({"file": f,
                       "lat": float(vals["kMDItemLatitude"]) if vals["kMDItemLatitude"] else None,
                       "lon": float(vals["kMDItemLongitude"]) if vals["kMDItemLongitude"] else None,
                       "utc": when, "time_basis": "file creation date",
                       "speed_kmh": float(vals["kMDItemSpeed"]) if vals["kMDItemSpeed"] else None})
    return photos


def read_photos(files):
    if shutil.which("exiftool"):
        return read_exiftool(files)
    if sys.platform == "darwin" and shutil.which("mdls"):
        log("exiftool not found, reading metadata with Spotlight (mdls)")
        return read_mdls(files)
    raise SystemExit("exiftool is required. Install: brew install exiftool | apt install libimage-exiftool-perl | https://exiftool.org")


def km(a, b, c, d):
    return math.hypot((a - c) * 111.2, (b - d) * 111.2 * math.cos(math.radians(a)))


def parse_utc(s):
    return dt.datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=UTC)


def window_min(d):
    return d / SLOW_KMH * 60 + 3


def consistent(d, minutes):
    return d / FAST_KMH * 60 - 1 <= minutes <= window_min(d)


def slack(d, minutes):
    return abs(minutes - d / TYPICAL_KMH * 60)


def short(p):
    return os.path.basename(p["file"])


def main():
    ap = argparse.ArgumentParser(description="Find your car's code in the traffic.shtrack.net toll camera archive from your own geotagged photos.")
    ap.add_argument("paths", nargs="+", help="photo files or folders")
    ap.add_argument("--delay", type=float, default=4.0, help="seconds between requests to the site (default 4)")
    ap.add_argument("--json", action="store_true", help="print the result as JSON")
    args = ap.parse_args()

    files = collect(args.paths)
    if not files:
        raise SystemExit("No photos found.")
    photos = read_photos(files)

    web = Client(args.delay)
    info = web.get("info")
    points = {k: v for k, v in web.get("map.json", max_age=7 * 86400)["points"].items() if v[1] and v[2]}
    start = dt.date.fromisoformat(info["local_start"])
    end = dt.date.fromisoformat(info["local_end"])

    usable, skipped = [], []
    for p in photos:
        if p["lat"] is None or p["lon"] is None:
            skipped.append((short(p), "no GPS position in the photo"))
            continue
        if not p["utc"]:
            skipped.append((short(p), "no capture time in the photo"))
            continue
        p["local"] = p["utc"].astimezone(SOFIA)
        if not start <= p["local"].date() <= end:
            skipped.append((short(p), f"taken {p['local']:%Y-%m-%d}, the archive covers {start} to {end}"))
            continue
        sites = collections.OrderedDict()
        for d, code in sorted((km(p["lat"], p["lon"], v[1], v[2]), c) for c, v in points.items()):
            if d > MAX_KM:
                break
            key = (round(points[code][1], 3), round(points[code][2], 3))
            if key not in sites and len(sites) == MAX_SITES:
                continue
            sites.setdefault(key, []).append((code, d))
        p["cams"] = [x for group in sites.values() for x in group]
        if not p["cams"]:
            skipped.append((short(p), f"no toll camera within {MAX_KM} km"))
            continue
        usable.append(p)

    for name, why in skipped:
        log(f"skip {name}: {why}")
    if not usable:
        raise SystemExit("No usable photos. Need photos taken in the car on a toll road in Bulgaria, with location saved, inside the archive dates.")

    total = sum(len(p["cams"]) for p in usable)
    log(f"{len(usable)} usable photos, {total} camera searches, about {int(total * args.delay / 60) + 1} min")

    seen = collections.defaultdict(dict)
    for p in usable:
        for code, d in p["cams"]:
            w = dt.timedelta(minutes=window_min(d))
            body = {"cam": code, "include_cam": "", "country": "", "cls": "", "offset": 0,
                    "from_when": (p["local"] - w).strftime("%Y-%m-%dT%H:%M"),
                    "to_when": (p["local"] + w + dt.timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M")}
            hits = web.search(body).get("hits", [])
            log(f"  {short(p)}: {points[code][0]} ({code}, {d:.1f} km) -> {len(hits)} detections")
            for h in hits:
                minutes = abs((parse_utc(h[1]) - p["utc"]).total_seconds()) / 60
                if not consistent(d, minutes):
                    continue
                s = slack(d, minutes)
                best = seen[h[0]].get(p["file"])
                if not best or s < best["slack"]:
                    seen[h[0]][p["file"]] = {"slack": s, "cam": code, "name": points[code][0], "local": h[2][:19], "km": round(d, 1)}

    def days(code):
        return len({next(q["local"].date() for q in usable if q["file"] == f) for f in seen[code]})

    ranked = sorted(seen, key=lambda c: (-days(c), -len(seen[c]), sum(x["slack"] for x in seen[c].values())))
    multi = [c for c in ranked if days(c) >= 2]
    photo_days = len({p["local"].date() for p in usable})

    if multi:
        to_verify = multi[:VERIFY_LIMIT]
    elif photo_days >= 2:
        to_verify = []
        for p in usable:
            near = sorted((c for c in seen if p["file"] in seen[c]), key=lambda c: seen[c][p["file"]]["slack"])
            to_verify += [c for c in near[:4] if c not in to_verify]
    else:
        to_verify = []

    months = sorted(p["local"].strftime("%Y-%m") for p in usable)
    results = []
    for code in to_verify:
        events = web.search({"plate": code, "from": months[0], "to": months[-1], "country": "", "cls": "", "offset": 0}).get("events", [])
        evidence = []
        for p in usable:
            best = None
            for e in events:
                if e[2] not in points:
                    continue
                minutes = abs((parse_utc(e[0]) - p["utc"]).total_seconds()) / 60
                if minutes > 90:
                    continue
                d = km(p["lat"], p["lon"], points[e[2]][1], points[e[2]][2])
                if d / FAST_KMH * 60 - 1 <= minutes <= d / SLOW_KMH * 60 + 3:
                    s = slack(d, minutes)
                    if not best or d < best["km"]:
                        best = {"slack": s, "photo": short(p), "photo_time": p["local"].strftime("%Y-%m-%d %H:%M:%S"),
                                "camera": points[e[2]][0], "camera_time": e[1][:19].replace("T", " "), "km": round(d, 1)}
            if best:
                evidence.append(best)
        matched_days = len({e["photo_time"][:10] for e in evidence})
        results.append({"code": code, "link": f"{BASE}/{code}", "photos_matched": len(evidence),
                        "days_matched": matched_days, "evidence": evidence})
        log(f"  checked {code}: fits {len(evidence)} of {len(usable)} photos")
    results.sort(key=lambda r: (-r["days_matched"], -r["photos_matched"], sum(e["slack"] for e in r["evidence"])))

    best = results[0] if results and results[0]["days_matched"] >= 2 else None
    runner = results[1]["days_matched"] if len(results) > 1 else 0
    if best and best["days_matched"] > runner:
        confidence = "high" if best["days_matched"] >= 3 else "good"
    elif best:
        confidence = "ambiguous"
    else:
        confidence = "none"

    single = []
    if not best:
        for p in usable:
            near = sorted((c for c in seen if p["file"] in seen[c]), key=lambda c: seen[c][p["file"]]["slack"])[:10]
            single.append({"photo": short(p), "photo_time": p["local"].strftime("%Y-%m-%d %H:%M:%S"),
                           "candidates": [{"code": c, "camera": seen[c][p["file"]]["name"],
                                           "camera_time": seen[c][p["file"]]["local"].replace("T", " ")} for c in near]})

    out = {"confidence": confidence, "match": best, "other_candidates": results[1:4] if best else results[:4],
           "per_photo_candidates": single,
           "photos_used": [{"photo": short(p), "time": p["local"].strftime("%Y-%m-%d %H:%M:%S"), "time_basis": p["time_basis"],
                            "lat": round(p["lat"], 5), "lon": round(p["lon"], 5)} for p in usable],
           "photos_skipped": [{"photo": n, "reason": w} for n, w in skipped],
           "archive": {"from": str(start), "to": str(end)}, "requests_sent": web.requests}

    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return

    print()
    if best:
        print(f"Car code: {best['code']}   (confidence: {confidence})")
        print(f"Link:     {best['link']}")
        print(f"Fits {best['photos_matched']} of {len(usable)} photos on {best['days_matched']} different days:")
        for e in sorted(best["evidence"], key=lambda e: e["photo_time"]):
            print(f"  {e['photo']:<22} {e['photo_time']}  ->  {e['camera']} {e['camera_time'][11:]} ({e['km']} km away)")
        if confidence == "ambiguous":
            print("Another code fits the same number of days. Add photos from other days.")
    else:
        print("No code fits photos from 2 different days. Add photos from other trips.")
        for s in single:
            print(f"\nClosest detections for {s['photo']} ({s['photo_time']}):")
            for c in s["candidates"][:5]:
                print(f"  {c['code']}  {c['camera']} {c['camera_time'][11:]}")
    if skipped:
        print("\nSkipped photos:")
        for n, w in skipped:
            print(f"  {n}: {w}")


if __name__ == "__main__":
    main()
