---
name: find-my-car
description: Find the code of the user's own car in the public Bulgarian toll camera archive at traffic.shtrack.net ("Пътепис" by ЩРАК / BIRD.BG), using their own photos that have GPS location and time. Use when the user asks to find their car, their car's ID or code, or their trips in shtrack, Пътепис, the BGTOLL / toll camera leak, or "the toll camera archive", or asks whether their car is in that data.
---

# Find my car in the toll camera archive

traffic.shtrack.net publishes toll camera detections in Bulgaria from 2020 on. Each car has a 16-character code in place of its licence plate, so a person cannot search by plate. This skill finds the code from the person's own photos: a photo taken in the car on a toll road says where the car was and when, and the script looks for the code that the nearby cameras recorded at that time on several different days.

Use it only for the user's own car and their own photos. If the user says the photos show another person's trip, or asks to find another person's car, do not run it.

## Step 1: Ask for photos

Ask the user for photos before anything else. Say what makes a photo usable:

- Taken inside their car while it was moving on a motorway or main road in Bulgaria (toll cameras are on these roads).
- Location was saved in the photo. Photos sent through chat apps or downloaded from social networks have no location. AirDrop, a cable, or iCloud / Google Photos "download original" keep it.
- From at least 2 different days. 3 or 4 is better. One photo is not enough for a sure answer.
- Taken inside the archive dates. The script prints the dates and skips photos outside them.

Ask for file paths or one folder. Photos stay on the user's computer. The script sends only a camera number and a time window to the site.

If the user has no such photos, suggest they look in their gallery for trips: photos through the windscreen, of a sunset on the motorway, of a road sign or a traffic jam.

## Step 2: Run the script

```bash
python3 scripts/find_car.py --json <files or folder>
```

Run it from this skill's folder. If the user's car has a Bulgarian plate, add `--country BG` to drop foreign cars from the search. It needs Python 3.9+ and `exiftool` (on macOS it can work without exiftool). If exiftool is missing, offer to install it: `brew install exiftool` or `apt install libimage-exiftool-perl`.

The script waits 4 seconds between requests because the site limits traffic. Each photo needs up to 6 searches, so 4 photos take about 2 minutes. Tell the user how long it will take. Do not lower `--delay` and do not run several copies at once. Progress goes to stderr.

## Step 3: Report

Read `confidence` in the JSON:

`match.chance_matches` is about how many other cars would fit the photos this well by chance. It uses the candidate's own history: how often it passes the same cameras at the same time of day. `match.profile` tells how much the code travels; `frequent: true` means it was seen on more than a fifth of all days, like a taxi, van or company car.

- `high` or `good`: give the code from `match.code`, the link `match.link`, and a short table from `match.evidence` (photo, photo time, camera, camera time). Mention `chance_matches`. For `good`, suggest one more photo to be sure.
- `weak`: a code fits 2 days, but chance could explain it (`chance_matches` above 0.3, or a frequent traveller matched on fewer than 3 days). Present it only as a possible code, say why it is weak, and ask for photos from motorway trips on other days. Ask the user to check the link against trips they remember before trusting it.
- `ambiguous`: two codes fit equally. Ask for photos from other days and run again.
- `none`: no code fits 2 days. List `photos_skipped` with the reasons and ask for more photos. With a single usable photo, `per_photo_candidates` lists the closest detections. Present them as candidates only.

Always list skipped photos and why. Also list photos whose cameras all show 0 `detections` in `photos_used[].cameras`: the cameras were off or missing then, so the photo could not help. If `match.photos_missed` is not empty, say the code was not seen near those photos although the cameras worked.

If the user says the matched code shows trips they never made, treat it as a chance match, not their car. Do not look further into that code.

Tell the user these limits in one or two sentences:

- The code stands for the licence plate as the camera read it. A misread plate lands under another code, and detections from before the user had this plate belong to the previous holder.
- Times are Bulgarian time. Cameras are missing or switched off in places, so some trips have gaps.

Do not open or summarise the travel history of any code other than the confirmed match.
