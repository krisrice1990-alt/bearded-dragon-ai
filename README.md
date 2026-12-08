# Bearded Dragon Detector — Train-Your-Own Detector for Home Assistant

A Home Assistant add-on (plus a standalone camera recognizer) that you
train on photos from **your own camera** to detect **your own animal**.
You label the photos, train a small YOLOv8n model on Kaggle's free GPU,
and this software watches the camera and publishes a clean presence
entity into Home Assistant.

**Detection only.** This software never controls anything — no heaters,
lights, switches, or thermostats. Home Assistant automations do any
switching, using the presence sensor this add-on publishes.

Profile #1 is a bearded dragon, because that's the animal it was built
for — but nothing in the code is dragon-specific. The animal is just
the model file: train a model for a cat, a dog, or birds at a feeder
and the same software recognizes that instead.

## Local training direction

The deployed development setup runs a separate ONNX detector for each camera.
Detection runs in Home Assistant. New users train their own models from their
own labeled camera footage on a separate PC. Once their models are installed,
the PC is only needed for further training. The Windows runner and dual-camera
Learn workflow are still being prepared for a clean public install. See the
[public packaging plan](docs/LOCAL_TRAINING.md) for the current boundaries.

## How it works

1. **Label** photos from your camera with the bundled browser label
   tool (`dataset/label_tool/index.html` — no server, no account,
   photos never leave your machine) and export YOLO `.txt` labels.
2. **Train** YOLOv8n on Kaggle's free GPU with the notebook in
   `training/kaggle/` (100 epochs, ONNX export, SHA-256 recorded).
3. **Detect**: every scan interval (default 10 seconds) the add-on reads the camera's
   RTSP stream directly by default (`source_mode: direct_rtsp`, `live_stream_url` —
   the RTSP URL you paste in Settings; it is the detection source, not a live-view-only
   override). The alternative is Home Assistant camera mode (`source_mode:
   home_assistant_camera`, type one exact camera entity id). It runs the **full
   frame** through your ONNX model on CPU (no motion gate — a
   motionless basking animal is still seen), and publishes presence
   via MQTT discovery:
   - `binary_sensor.<camera>_<class>_present` (ON/OFF, retained)
   - `sensor.<camera>_<class>_last_seen` (timestamp)
   - availability via MQTT Last-Will, so a dead detector reads
     *unavailable* in Home Assistant — never a fake "animal absent".
     A camera failure likewise publishes nothing at all.

   With activity tracking enabled (off by default), it also estimates
   how long the animal spends in basking and hide zones you draw on
   the frame, and publishes activity sensors (current zone, basking
   minutes/visits today, hide, active and rest minutes) alongside
   presence. Activity tracking is off by default.

## Sidebar panel

Once the add-on is running, it appears in Home Assistant's sidebar
as **Bearded Dragon Detector**. The page is served through Home Assistant
Ingress — you must already be logged in to Home Assistant to see
it, and no port is published on the host or the network for it.
It displays what the detector sees, and — since 1.5.2 — its one
control edits this add-on's own settings (below). It shows:

- The latest frame the detector fetched from the camera, with
  the detection drawn on it: when the AI spots your animal,
  the picture shows the box around it — solid with a label
  and confidence chip when it's sure, a dashed amber "maybe"
  box when it nearly saw him but isn't sure enough to count
  it, and no box when it sees nothing. A box is only ever
  drawn on the picture it was worked out from.
- Live video: the live view uses the same stream detection reads
  (direct RTSP by default, Home Assistant camera in camera mode).
  If the camera's stream doesn't answer, the page falls back to the newest
  check pictures and labels them "Snapshots" instead of faking
  a feed.
- Presence for each class, with confidence and last-seen time.
- An Events list: each appearance and disappearance, with the
  snapshot saved at the moment of the change.
- The saved snapshots gallery.
- A System section: detector mode, scan interval, confidence
  threshold, camera failures today, snapshot count, and how many
  uncertain frames are waiting to be labelled — the frames the
  model was unsure about, saved for the next round of training
  data — plus the host computer's CPU, temperature (when the host
  exposes a readable sensor), memory and load, and GPU use where
  a counter exists. Those computer stats are **display only**:
  the app takes no action on the computer — no throttling, no
  pausing, nothing.
- A Settings section: every add-on option as a form, so settings
  can be changed from the page instead of the Configuration tab.
  Saving writes this add-on's own options through the Supervisor
  API and restarts the add-on so they apply; the values are
  validated first, and password-type settings are never shown —
  leave one blank to keep the saved value. When a newer version
  of the add-on is waiting, a banner at the top of the page says
  so and links to the add-on's page in Home Assistant to install
  it — an add-on cannot update itself, so the update itself is
  still done by Home Assistant.
- A Teach the AI section (its own section, not part of
  Settings). It opens with the live view — the live feed with
  the same detection box drawn on it (solid when the AI is
  sure, dashed amber "maybe" when it isn't, with a note
  saying which scan check the box came from, since the
  moving video is newer than the last still the AI
  checked) — and a "What to look
  for" chooser for the model, including a one-tap download of
  profile #1's model. Under the live picture, when the AI is
  unsure about what it sees right now, it asks "Is this
  the pet?": answer Yes, No, or "He's there — draw the box",
  which freezes the frame and lets you drag a rectangle
  around the animal. Pictures the AI was unsure about earlier
  wait in a teach list under the live card — every waiting
  picture in one list, newest first, with its time and what
  the app thought (its AI score, or "from motion" when the
  AI is off); tap a row to answer about that picture, and
  the answered row leaves the list. Any snapshot in the
  gallery can be taught from too, with its own "Teach"
  button (the lesson is a copy — the snapshot stays). Under
  the list, a read-only "Lessons you've given" list shows
  the lessons already filed, newest first. Every answer is filed with its picture under
  `/share/animal_detector/feedback/` as a lesson for the next
  training — boxed answers with a YOLO label file holding
  the box, "No" answers with an empty label file, so both
  are training-ready. Answers never change the running
  detector.
- A "Copy full report" button under the System tiles: one tap
  copies a plain-text report of the whole app — detector and
  model fingerprint (SHA-256 of the model file on disk, checked
  against the pinned download), camera, presence and today's
  activity, zones, counts, all non-secret settings, PC health,
  MQTT configuration, and the problems the app knows about
  (including crash report names, never their contents) — so you
  can paste it to your AI for a check, since the AI cannot see
  this panel. Password-type settings print "set" / "not set"
  only, never their values.
- A Zones section (also its own section, not part of
  Settings): the basking, hide and feed zones drawn as
  filled, labelled outlines on a frozen live frame — or the
  newest snapshot when no live frame is available; the
  section says which. Tap a zone's name and draw it instead
  of typing coordinates — drag a rectangle, or pick
  Outline and tap points around the thing itself — then
  "Save zones" (which sends only the zone list, a new
  `zones_json` setting, through the same settings save as
  everything else; the tracked Basking/Hide/Feed values are
  kept in step with what you draw). Any zone can be removed
  ("Remove this zone") and drawn again later, and you can
  add your own named marks — a rock, a log, a supply tub —
  each in its own colour. The three classic zones are the
  ones the app tracks time in; custom marks are labels on
  the picture only, and the section says so. The numeric
  zone fields are gone from the Settings menus entirely —
  zones are only ever drawn. An existing calibration loads
  into the drawer exactly as it was.

The page never calls a Home Assistant service and never controls
anything in the home; its settings form changes only this add-on's
own options. The `panel_enabled` option (default on) in the
add-on's configuration turns the page off entirely.

## Optional activity tracking

Presence is the core job. If you turn on `activity_enabled`, the
add-on also keeps a local history of where in the enclosure the
animal spends its time — basking-zone and hide-zone time, visits,
active vs resting time — in a small on-device database, with daily
summaries and, after a week or two, a "usual routine" baseline and
an optional unusual-pattern notification. These are zone-time
estimates from one camera, not behaviour recognition or health
monitoring. It is off by default and changes nothing about presence
detection. Setup is in the panel's Settings and Zones sections; activity
  tracking is off by default.

## What it runs on

**PCs (amd64):** any 64-bit x86 PC whose CPU has SSE3 — in practice every 64-bit PC CPU from about 2005 onward (Intel Core / Core 2 and later, AMD Athlon 64 revision E and later). The add-on picks its dependency set at install time: modern CPUs get the current stack; CPUs without AVX2 automatically get a conservative legacy stack that is tested (under CPU-restricted emulation, with the restriction proven by instruction traps) to run the detector down to that SSE3 floor. Below SSE3 the legacy stack's numpy refuses to start — that is the tested minimum, and nothing is claimed below it. A 32-bit-only x86 PC cannot run this add-on, because current Home Assistant itself requires a 64-bit system; that limit is Home Assistant's, not the add-on's.

**ARM:** 64-bit ARM (aarch64 — e.g. a Pi 4 or Pi 5 running a 64-bit OS) uses the same ONNX engine as PCs. The add-on also ships an armv7 build for Home Assistant installs running on 32-bit ARM hardware: that build runs the same trained model converted to NCNN format, because onnxruntime publishes no 32-bit ARM build and NCNN does. The two engines' outputs were measured on the project's 70-image test set: every image agreed on presence, and confidence differed by at most 0.0012. You never choose an engine or an image — Home Assistant and the add-on select both from your machine's architecture.

**Size:** one detection scan peaked at about 110 MB of memory, and the scan itself took about 0.05 seconds of CPU, measured with the legacy stack on a modest 2-core test machine (your hardware will differ; the order of magnitude is the point). A 1–2 GB RAM machine is plenty. On a very old or busy machine, raise the scan interval in the add-on's configuration (up to 3600 seconds): each scan is short, and scanning less often does not change how accurate each scan is.

## Install in Home Assistant

1. In HA: Settings → Add-ons → Add-on Store → ⋮ → Repositories, add
   `https://github.com/krisrice1990-alt/bearded-dragon-ai`
2. Install the **Bearded Dragon Detector** add-on and the official
   **Mosquitto broker** add-on (with a username/password).
3. Start the add-on and set up your camera source. To train from your own
   labeled photos, follow the [Windows trainer setup](docs/LOCAL_TRAINING.md).
   No previously trained detector is needed to run the trainer.
4. Copy the exported ONNX and matching label map to `/share/animal_detector/`,
   select the model in the add-on, and look for the `<class>_present` sensor.

**Updates:** when a new version is published here, Home Assistant
shows an **Update** button on the add-on's page — one click installs
it, and your settings and the model in `/share` are kept. Or turn on
the add-on's **Auto-update** toggle and updates install themselves.
What changed in each version is in `bearded_dragon_ai/CHANGELOG.md`.

What changed in each version is in `bearded_dragon_ai/CHANGELOG.md`.
  The GPU build (separate add-on entry for hosts with a GPU) is
  documented in `docs/GPU_DECODE.md`.

## Standalone recognizer (no Home Assistant)

The same detector also runs on its own:

```
pip install onnxruntime==1.31.0 numpy==2.2.4 Pillow==11.1.0
python3 camera_recognizer.py --source photo.jpg
python3 camera_recognizer.py --source /path/to/snapshots/ --output-dir out/
python3 camera_recognizer.py --source video.mp4 --save-all
python3 camera_recognizer.py --source 0 --interval 5 --max-frames 60
```

It writes annotated frames plus a `detections.json` log (per frame:
present ON/OFF per class, every box with confidence). MQTT publishing
is optional and refuses anonymous brokers. Verify the whole run
without any camera or broker:

```
python3 simulated_live_test.py --photo <a photo of your animal>
```

## Security posture

- **One inbound surface**: the sidebar panel (above) is served
  through Home Assistant's authenticated Ingress — reachable only
  by a user already logged in to Home Assistant, with no port
  published on the host or network. Its writes are exactly three,
  all guarded by a per-boot form token: a settings form for this
  add-on's own options (the drawn Zones save rides that same
  form), verdicts on pictures in the Teach the AI section —
  filed only as training lessons in the feedback folder — and
  a one-tap download of the one pinned, fingerprint-verified
  profile-#1 model. It holds no other control and cannot touch
  anything else in the home. It can be turned off with the
  `panel_enabled` option.
  Everything else is outbound only: frames in via the camera's
  RTSP stream (direct_rtsp, default) or Home Assistant camera
  (home_assistant_camera mode); presence out via MQTT.
- **Authenticated everywhere**: Supervisor token for the HA API;
  MQTT with username/password (TLS supported) — anonymous is a
  configuration error, not a default.
- In Home Assistant camera mode the add-on holds no camera
  credentials (HA's camera integration does). In direct RTSP mode
  it holds only the RTSP URL you paste (a password-type setting,
  never logged or shown back), and no secret is ever logged.
- Model integrity: the ONNX file's SHA-256 is verified on every load.

## Profile #1 — bearded dragon (included model)

The v1 model (YOLOv8n, 100 epochs at 320px — precision 0.84,
recall 0.77, mAP50 0.81) is the `bearded_dragon.onnx` asset on the
[v1.0.0 release](https://github.com/krisrice1990-alt/bearded-dragon-ai/releases/tag/v1.0.0);
in a local checkout it belongs at
`examples/profile_01_bearded_dragon/model/bearded_dragon.onnx`.
SHA-256:
`147e7f864300d8eeced0cbfcb59450ff3d0eb35ccc2298433688e58700d71d6d`.

Verified results on the build machine: 0.698 confidence on the
owner's own enclosure photo; 0.900 present/absent accuracy across the
70-image held-out test set at threshold 0.45. Accuracy on *your*
camera improves the most from labeling a few dozen of your own
camera's photos — see `dataset/LABELING_GUIDE.md`.

## Repository layout

- `bearded_dragon_ai/` — the Home Assistant add-on (headless worker).
- `examples/profile_01_bearded_dragon/` — profile #1: labelmap,
  example options, and where the model goes (release asset, above).
- `camera_recognizer.py` — standalone front end (photos, folders,
  video, webcam, stream).
- `simulated_live_test.py` — end-to-end simulated live run.
- `dataset/` — label tool, labeling guide, dataset card.
- `training/` — Kaggle training notebook/packager and a local script.
- `docs/` — install + live-test guide.

Tests: `python3 -m unittest discover -s bearded_dragon_ai/tests`
(the suite is self-contained and needs no private photos; run it with the command above and count the result, do not trust a stale count here).

## Problems?

- **Crash?** The add-on saves a crash report to
  `/share/animal_detector/logs/`. It restarts itself only if
  Watchdog is switched on on the add-on's Info page in Home
  Assistant AND the panel is on (`panel_enabled`, default on,
  because the watchdog probes the panel's `/health` endpoint on
  port 8099). If either is off, a crash stays stopped until you
  start the add-on by hand. The newest report says exactly what
  failed.
- **Something not working?** Open a
  [GitHub issue](https://github.com/krisrice1990-alt/bearded-dragon-ai/issues)
  — the bug-report form asks for the few things that make a fix
  possible (versions, camera, the crash report, the add-on log).
- **Questions and setup help:** the
  [Home Assistant Community thread](https://community.home-assistant.io/t/animal-detector-train-your-own-animal-detection-add-on-for-home-assistant/1030168).
- Fixes ship as new versions, and Home Assistant delivers them to you
  as a one-click update on the add-on page.

## Credits

Bootstrap training data: the NTU bearded dragon dataset via Zenodo,
licensed CC BY 4.0 (attribution as required by that license). The
dataset itself is not redistributed in this repository.

## License

MIT — see [LICENSE](LICENSE).
