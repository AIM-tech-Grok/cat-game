# Collect cat photos

UNO Q App Lab app. A USB camera and the stock YOLOX-nano model watch the room. When the model reports a `cat`, the app saves the preview JPEG, a crop of that box, and a debug JPEG with the box drawn. Those files start in `uncertain/` and are not training data until you label them Grey, Black, or Not a cat.

This folder follows the App Lab layout used by `uno-q-blink/`: `app.yaml`, `python/main.py`, and a README. There is no sketch. The live page is adapted from the board's Detect Objects on Camera example (`inspirational/common/video-generic-object-detection`). Saving the preview frame follows `bricks/arduino/video_object_detection/03_get_image`.

`app.yaml` pins `yolox-object-detection` on `arduino:video_object_detection` and also uses `arduino:web_ui`. The brick opens the camera itself: `VideoObjectDetection(confidence=0.5, camera_preview=True)`, which uses the default `Camera()`. The app does not open `/dev/videoN` and does not call `Camera.capture()`. On app-cli 0.14.1 that method takes no arguments and holds the camera lock for the 10 FPS wait, so a second read would stall the detector.

No extra Python packages. Pillow and NumPy are already in the App Bricks runtime. Do not install system packages from the unprivileged dev account.

Starting this app replaces whatever app is running, including Blink. Do that only when you mean to stop the current app.

## Import and start

On a machine with this repo, zip the app so `app.yaml` sits one folder down (the folder name becomes the app id):

```bash
cd cat-game
zip -r /tmp/uno-q-cat-photos.zip uno-q-cat-photos \
  -x '*__pycache__*' '*.pyc' 'uno-q-cat-photos/tests/*' 'uno-q-cat-photos/photos/*'
```

Copy that zip to the board (for example `/tmp`, which the `arduino` user can read). The `bot` account cannot read `/home/arduino/ArduinoApps`, so import and start as `arduino`:

```bash
sudo -n -u arduino /usr/bin/arduino-app-cli app import /tmp/uno-q-cat-photos.zip
sudo -n -u arduino /usr/bin/arduino-app-cli app start user:uno-q-cat-photos --verbose
```

Logs:

```bash
sudo -n -u arduino /usr/bin/arduino-app-cli app logs user:uno-q-cat-photos --follow
```

The first start can spend a while preparing the model container. YOLOX-nano is the preloaded UNO Q model (`yolo-x-nano.eim`). If an app named `uno-q-cat-photos` is already installed, import adds a timestamp suffix and the id changes; `app list` shows it.

You can also copy the folder to `/home/arduino/ArduinoApps/uno-q-cat-photos` as a user who can write there, then `app start` that path. `bot` cannot do that copy.

## Web UI

`http://<board-host>:7000/`

The live picture is the model runner's embed on port 4912, same as Detect Objects on Camera. The page on port 7000 is the capture and label controls. Examples from this board: `http://mimaunoq.tailbee7a5.ts.net:7000/` and `http://MiMaUNOQ.local:7000/`.

Set lighting (day, lamp, low, other) before a capture. That value is stored with the photo, and a later Grey / Black / Not a cat click stores the selector's value again with the class. Skip leaves the files in `uncertain/` and does not set a class. Capture negative writes the brick's latest preview JPEG into `negative/` with class `negative` and the lighting sent with the click. The page is sent that same lighting value back.

`on_detect_all` runs only when at least one box is above the confidence threshold, so a dark empty scene produces no detection messages. The preview JPEG still updates on each camera-preview message, and the negative button reads that JPEG.

With auto-capture off, a cat at or above 0.5 is still saved about once a second so you can label it. That save is an automatic candidate (`source` `auto_candidate`), not a button press. With auto-capture on, the same kind of cat is saved about every 0.5 s with `source` `auto`. Other classes, including a steady `oven` false positive, are ignored. Only Capture negative is a user-triggered save.

Counts on the page are class by lighting. The `uncertain` row is the unlabelled queue. It is not training data.

`http://<board-host>:7000/summary` returns the counts, the auto-capture settings and last auto shot, and the camera watch.

## Auto-capture

Turn it on from the page when the camera can be left running in daylight. There is no infrared or night path. The switch is sent as `set_auto`. While it is on, the detection callback only queues a save: the queue holds two frames and drops the rest if disk work falls behind, so the callback does not wait on the filesystem.

Each saved shot is the brick's latest preview JPEG (the same frame the callback already received; `Camera.capture()` is not called), plus a crop of the highest-confidence cat box. It lands in `uncertain/` with `class` null and `label` `cat`. `source` is `auto` when the toggle is on and `auto_candidate` when the labelling flow saved it. Neither is training data until you label it.

The storage guard counts every unlabelled app-initiated shot, both `auto` and `auto_candidate`, toward `max_photos` and `max_disk_mb`. It does not rescan the directory or rewrite the manifest on each save. When a new one would pass the cap, the oldest of those shots are removed in one batch (files deleted, and a `deleted` line appended per id). Grey, Black, or Not a cat on a candidate or an auto shot takes it out of the count and it is never deleted. Capture negative stays out of the count as well. `/summary` reports the budget as `auto.photos`, how many of those are labelling candidates as `auto.candidates`, and every capture as `auto.total_photos`.

An older manifest line with `source` `manual` or no `source`, `class` null, `label` `cat`, and a file under `uncertain/` is treated as a labelling candidate. That is the shape this app used to write for detector hits. A user negative has `class` `negative`, so it is not rewritten into that shape. Anything else old is left as it is.

Settings live in `config.yaml` next to `app.yaml` (unknown keys in `app.yaml` are rejected by the CLI). Environment variables override the file:

| Setting | Default | Environment |
| --- | --- | --- |
| auto-capture | off | `CAT_AUTO` (`1` or `true`) |
| confidence | 0.5 | `CAT_CONFIDENCE` |
| cooldown | 0.5 s | `CAT_COOLDOWN_S` |
| max photos | 300 | `CAT_MAX_PHOTOS` |
| disk budget | 200 MB | `CAT_MAX_DISK_MB` |
| camera gap | 30 s | `CAT_CAMERA_GAP_S` |
| timezone | Europe/Berlin | `CAT_TIMEZONE` |

`0` for the photo cap or the disk budget means that limit is not applied.

If the preview JPEG or a detection result is missing for the camera gap, the app prints one line to the log, for example `2026-11-15T19:12:00+01:00 camera: no preview frame since 2026-11-15T19:11:30+01:00`, and again when it recovers. The same events are the last camera line on the page and in `/summary` under `camera.events`. A USB dropout shows up as both "no preview frame" and "no detection result". An empty but connected scene shows only the detection gap, because the preview keeps updating.

## Export

Labelled photos only (grey, black, negative), one manifest line per capture:

`http://<board-host>:7000/export.zip`

Same set plus the unlabelled `uncertain/` captures:

`http://<board-host>:7000/export.zip?include_uncertain=1`

The zip contains `manifest.jsonl` and the image files. Download it from a browser on port 7000. That is the copy path, because `bot` cannot read `/home/arduino/ArduinoApps/<app>/photos/`.

## File layout

On the board the app directory is bind-mounted at `/app`, so photos written to `/app/photos` stay in the app folder across a restart.

```
uno-q-cat-photos/
  app.yaml
  config.yaml             # auto-capture limits; env vars override
  README.md
  python/main.py          # bricks, callbacks, HTTP routes
  python/collector.py     # crop, files, manifest
  assets/                 # page on port 7000
  tests/test_store.py     # offline; not needed on the board
  photos/                 # created at runtime, not in git
    manifest.jsonl
    uncertain/            # auto-saved cats, class null
    grey/
    black/
    negative/
```

Each auto-saved cat writes three JPEGs next to each other: `*-full.jpg` (the preview frame), `*-crop.jpg` (the box, clamped to the frame), and `*-debug.jpg` (the preview with boxes drawn). A manual negative writes `*-full.jpg` only.

`manifest.jsonl` is an append-only log. One JSON line per capture, then another line when it is labelled. Fields: `timestamp` (ISO 8601 in Europe/Berlin with the numeric offset, for example `2026-12-01T19:30:00+01:00`; summer time is `+02:00`), `label` (`cat` or `negative`), `confidence`, `bbox` (`[x1, y1, x2, y2]` in preview pixels, or null), `lighting`, `class` (null until Grey / Black / Not a cat), and `files` (paths relative to `photos/`). Older lines stamped in UTC are still read. A label is refused unless `class` is `grey`, `black`, or `negative`. The latest line for an id is the one that counts. The same clock is used for `/summary`, the camera log, and the times shown on the page. If the container has no timezone data, the app tries the `tzdata` package and otherwise stamps an explicit `+00:00`.

## Boxes and the preview

`VideoObjectDetection` builds `bounding_box_xyxy` as `(x, y, x + width, y + height)` from the runner message and does not scale it. `draw_bounding_boxes` uses those numbers as pixels of the JPEG you pass in. This app crops that same preview JPEG. Step 1 saw the live boxes line up with the 640×480 preview, so no 416→640 scale is applied. The debug JPEG is the check.

The debug label is drawn with confidence × 100 because `draw_bounding_boxes` expects a percent. The manifest stores the brick's original 0–1 confidence.

## Board test for task 2.1

1. Import and start the app, after you are ready for Blink (or whichever app is running) to stop.
2. Open `http://<board-host>:7000/`. The live view should show the room.
3. Put a cat in frame. Within about a second the page should show a crop and a debug image, and the log should print `saved ... class=None uncertain/...-full.jpg`.
4. As the `arduino` user, the same files are under `/home/arduino/ArduinoApps/uno-q-cat-photos/photos/uncertain/`: `*-full.jpg`, `*-crop.jpg`, `*-debug.jpg`. `photos/manifest.jsonl` has a new line with `"class": null`.
5. Open the debug JPEG (on the page, or the file). The rectangle should sit on the cat, in the same place as the live view. If the box is shifted or clearly scaled wrong, stop. Do not collect a full set until that lines up. `http://<board-host>:7000/photo/<id>/debug` serves that JPEG.

`frame is None` is ignored. A missing preview does not write a file.

## Offline test

On a PC, no board:

```bash
pip install pillow
python -m py_compile uno-q-cat-photos/python/main.py uno-q-cat-photos/python/collector.py
python -m unittest discover -s uno-q-cat-photos/tests -v
```

The tests check clamp and crop in preview pixels, the one-per-second manual throttle, that a label without a class is refused, that the default zip leaves unlabelled crops out, cat-only filtering, the 0.5 s cooldown, a burst of a few hundred auto saves (oldest unlabelled auto shots are pruned, labelled and manual shots stay, manifest tombstones match the files), and the camera-gap log.
