# find-my-car

A skill for Claude Code (and other agents that read `SKILL.md`) that finds your own car in the public Bulgarian toll camera archive at [traffic.shtrack.net](https://traffic.shtrack.net/).

The archive replaces every licence plate with a 16-character code, so you cannot search for your plate. But your phone knows where your car was. Give the skill a few photos you took in the car on a motorway, with location saved, and it finds the code the nearby toll cameras recorded at those moments.

## Install

```bash
git clone https://github.com/ybelakov/find-my-car ~/.claude/skills/find-my-car
```

Then ask Claude: "find my car in the toll camera archive". It asks you for photos.

You need Python 3.9+ and [exiftool](https://exiftool.org) (`brew install exiftool`). On macOS it also works without exiftool.

## Which photos work

- Taken in your car, on a motorway or main road in Bulgaria.
- Location saved in the file. Photos from chat apps and social networks have it removed. Use AirDrop, a cable or "download original".
- From 2 or more different days. More days give a surer answer.
- Taken inside the archive dates (it starts on 2020-01-29, the script prints the current end date).

## Use without an agent

```bash
python3 scripts/find_car.py ~/Pictures/trips
```

```
Car code: 0123456789ABCDEF   (confidence: high)
Link:     https://traffic.shtrack.net/0123456789ABCDEF
Fits 4 of 4 photos on 4 different days:
  IMG_0001.HEIC  2024-07-14 09:12:05  ->  Вакарел 09:15:40 (6.3 km away)
  ...
```

## How it works

1. Reads GPS position and time from each photo.
2. Picks the 3 nearest camera sites within 30 km.
3. Asks the site which codes passed each camera around the photo time. The time window grows with the distance to the camera.
4. Keeps codes that appear for photos from different days, then checks each one against its own history.
5. Estimates how many other cars would fit this well by chance, from how often the candidate passes the same cameras at the same time of day, and marks codes that travel almost daily (taxis, vans). A match on only 2 days in busy places is reported as `weak`, not as your car.

## Privacy and fair use

- Photos never leave your computer. The script sends only a camera number and a time window to traffic.shtrack.net.
- It waits 4 seconds between requests and caches answers in `~/.cache/find-my-car`. Please keep it slow. The site is run by journalists and is free.
- Use it for your own car. The same archive holds other people's trips.

## Limits

- The code stands for the plate as the camera read it. A misread plate has another code. Detections from before you had the plate belong to the previous holder.
- Some cameras were off in some periods, so a real trip can have gaps.

Not affiliated with ЩРАК or BIRD.BG. If you find the archive useful, [support BIRD.BG](https://bird.bg).

## License

MIT
