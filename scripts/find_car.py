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
HIGH_CHANCE = 0.05
GOOD_CHANCE = 0.3
FREQUENT_SHARE = 0.2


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


def tod(local):
    return int(local[11:13]) * 60 + int(local[14:16]) + int(local[17:19]) / 60


def profile(code, events, usable, seen, points, days_total):
    by_cam = collections.defaultdict(list)
    for e in events:
        by_cam[e[2]].append(e)
    evidence, missed = [], []
    for p in usable:
        day = p["local"].strftime("%Y-%m-%d")
        clock = p["local"].hour * 60 + p["local"].minute + p["local"].second / 60
        best, other_days = None, set()
        for cam, d in p["cams"]:
            for e in by_cam.get(cam, ()):
                if e[1][:10] == day:
                    minutes = abs((parse_utc(e[0]) - p["utc"]).total_seconds()) / 60
                    if consistent(d, minutes) and (not best or slack(d, minutes) < best["slack"]):
                        best = {"slack": slack(d, minutes), "photo": short(p), "photo_time": p["local"].strftime("%Y-%m-%d %H:%M:%S"),
                                "camera": points[cam][0], "camera_time": e[1][:19].replace("T", " "), "km": round(d, 1)}
                else:
                    gap = abs(tod(e[1]) - clock)
                    if consistent(d, min(gap, 1440 - gap)):
                        other_days.add(e[1][:10])
        if best:
            best["other_days_here"] = len(other_days)
            best["chance_per_day"] = (len(other_days) + 0.5) / days_total
            best["window_cars"] = sum(1 for c in seen if p["file"] in seen[c])
            evidence.append(best)
        elif sum(p["counts"].values()):
            missed.append(short(p))
    per_day = {}
    for ev in evidence:
        k = ev["photo_time"][:10]
        if k not in per_day or ev["chance_per_day"] < per_day[k]["chance_per_day"]:
            per_day[k] = ev
    picked = list(per_day.values())
    chance = None
    if len(picked) >= 2:
        chance = min(a["window_cars"] * math.prod(b["chance_per_day"] for b in picked if b is not a) for a in picked)
        chance = float(f"{chance:.2g}")
    classes = collections.Counter(e[4] for e in events if e[4])
    return {"code": code, "link": f"{BASE}/{code}", "photos_matched": len(evidence), "days_matched": len(per_day),
            "chance_matches": chance, "photos_missed": missed, "evidence": evidence,
            "profile": {"detections": len(events), "days_active": len({e[1][:10] for e in events}),
                        "cameras": len({e[2] for e in events}),
                        "frequent": len({e[1][:10] for e in events}) / days_total > FREQUENT_SHARE,
                        "category": classes.most_common(1)[0][0] if classes else None}}


def main():
    ap = argparse.ArgumentParser(description="Find your car's code in the traffic.shtrack.net toll camera archive from your own geotagged photos.")
    ap.add_argument("paths", nargs="+", help="photo files or folders")
    ap.add_argument("--delay", type=float, default=4.0, help="seconds between requests to the site (default 4)")
    ap.add_argument("--json", action="store_true", help="print the result as JSON")
    ap.add_argument("--country", default="", help="only consider cars with this plate country, for example BG")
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
        p["counts"] = {}
        for code, d in p["cams"]:
            w = dt.timedelta(minutes=window_min(d))
            body = {"cam": code, "include_cam": "", "country": "", "cls": "", "offset": 0,
                    "from_when": (p["local"] - w).strftime("%Y-%m-%dT%H:%M"),
                    "to_when": (p["local"] + w + dt.timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M")}
            hits = [h for h in web.search(body).get("hits", []) if not args.country or h[4] == args.country.upper()]
            p["counts"][code] = len(hits)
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

    days_total = (end - start).days + 1
    results = []
    for code in to_verify:
        events = web.search({"plate": code, "from": info["months"][0], "to": info["months"][-1],
                             "country": "", "cls": "", "offset": 0}).get("events", [])
        r = profile(code, events, usable, seen, points, days_total)
        results.append(r)
        log(f"  checked {code}: fits {r['photos_matched']} of {len(usable)} photos, "
            f"chance matches {r['chance_matches']}, active on {r['profile']['days_active']} days")
    results.sort(key=lambda r: (r["chance_matches"] if r["chance_matches"] is not None else math.inf,
                                -r["days_matched"], -r["photos_matched"]))

    ok = [r for r in results if r["days_matched"] >= 2]
    best = ok[0] if ok else None
    if not best:
        confidence = "none"
    elif best["chance_matches"] > GOOD_CHANCE or (best["profile"]["frequent"] and best["days_matched"] < 3):
        confidence = "weak"
    elif len(ok) > 1 and ok[1]["chance_matches"] <= best["chance_matches"] * 10:
        confidence = "ambiguous"
    elif best["chance_matches"] <= HIGH_CHANCE and not (best["photos_missed"] and best["days_matched"] < 3):
        confidence = "high"
    else:
        confidence = "good"

    single = []
    if not best:
        for p in usable:
            near = sorted((c for c in seen if p["file"] in seen[c]), key=lambda c: seen[c][p["file"]]["slack"])[:10]
            single.append({"photo": short(p), "photo_time": p["local"].strftime("%Y-%m-%d %H:%M:%S"),
                           "candidates": [{"code": c, "camera": seen[c][p["file"]]["name"],
                                           "camera_time": seen[c][p["file"]]["local"].replace("T", " ")} for c in near]})

    out = {"confidence": confidence, "match": best, "other_candidates": [r for r in results if r is not best][:3],
           "per_photo_candidates": single,
           "photos_used": [{"photo": short(p), "time": p["local"].strftime("%Y-%m-%d %H:%M:%S"), "time_basis": p["time_basis"],
                            "lat": round(p["lat"], 5), "lon": round(p["lon"], 5),
                            "cameras": [{"camera": points[c][0], "id": c, "km": round(d, 1), "detections": p["counts"][c]}
                                        for c, d in p["cams"]]} for p in usable],
           "photos_skipped": [{"photo": n, "reason": w} for n, w in skipped],
           "archive": {"from": str(start), "to": str(end)}, "requests_sent": web.requests}

    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return

    print()
    if best:
        label = "Possible code" if confidence == "weak" else "Car code"
        print(f"{label}: {best['code']}   (confidence: {confidence})")
        print(f"Link:     {best['link']}")
        print(f"Fits {best['photos_matched']} of {len(usable)} photos on {best['days_matched']} different days. "
              f"About {best['chance_matches']} other cars would fit this well by chance.")
        prof = best["profile"]
        print(f"This code was seen on {prof['days_active']} days at {prof['cameras']} cameras."
              + (" Few private cars travel that much, so chance matches are likely." if prof["frequent"] else ""))
        for e in sorted(best["evidence"], key=lambda e: e["photo_time"]):
            print(f"  {e['photo']:<22} {e['photo_time']}  ->  {e['camera']} {e['camera_time'][11:]} ({e['km']} km away)")
        if best["photos_missed"]:
            print(f"Not seen near: {', '.join(best['photos_missed'])}, although those cameras were working.")
        if confidence == "weak":
            print("Too likely to be a chance match. Add photos from motorway trips on other days.")
        if confidence == "ambiguous":
            print("Another code fits almost as well. Add photos from other days.")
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
