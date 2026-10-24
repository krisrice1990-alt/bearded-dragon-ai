# Dragon Learning (Android companion app) — v0.1.3

A learning / data-collection companion for the **Animal Detector** Home
Assistant add-on. It lets Kris view the terrarium camera, capture frames,
label them (dragon present + box, or no dragon), tag behaviour, correct the
add-on's AI predictions, keep a local training-example database, and sync
confirmed examples to the add-on over MQTT.

It is **not** a terrarium control app: it never touches heating, lighting,
switches or thermostats, has no camera pan/tilt controls, and saving an
image is data collection — not "the AI learned". Model changes still go
through the existing Kaggle training + comparison flow and Kris's approval.

- Package: `com.animaldetector.learning` · min Android 8.0 (API 26) ·
  built for the Pixel 7 on Android 17.
- Framework-only Kotlin: no AndroidX, no Compose, no third-party runtime
  libraries. The MQTT client is a small hand-written MQTT 3.1.1
  publish-only client in this repo.
- The wire format with the add-on is fixed by
  `../docs/LEARNING_CONTRACT.md` (topics, JSON, dedupe by event_id).

## Install (sideload the APK)

1. Copy `DragonLearning-v0.1.3.apk` to the phone (or open the download on it).
2. Open it and allow "install unknown apps" for the app you opened it from
   (Files / browser), when Android asks.
3. Install, then open **Dragon Learning**.
4. Updates install over the top as long as the APK is signed with the same
   keystore (`learningapp.keystore`, kept locally, never committed).

Build it yourself either with Gradle (`gradle assembleDebug` — the project
is this directory; CI does this) or with `./build.sh` (manual
aapt2 → kotlinc → D8 → apksigner pipeline used in the dev sandbox, where
the Gradle daemon can't run; it signs with the same persistent keystore).

## Connect to Home Assistant

1. In Home Assistant: click your **profile** (bottom-left avatar) →
   **Long-lived access tokens** → *Create token* → copy it.
2. In the app: **Settings** → HA base URL (e.g. `http://192.168.1.10:8123`
   or your `https://…` address), paste the token, camera entity
   `camera.terrarium`, **Save settings**.
3. Back on the home screen, the status dot should go green ("connected,
   camera answering"). The live view uses HA's `camera_proxy` snapshots,
   refreshed about every 2 seconds.

The token lives only in the app's private storage on the phone. It is
never logged, never exported, and only ever sent to your own HA address.

## Connect to the camera directly (optional, Tapo C200 RTSP)

The HA view above is enough. For a lower-delay view on your home Wi-Fi:

1. Tapo app → your camera → **Device Settings → Advanced Settings →
   Camera Account** → create a username + password. This *Camera Account*
   is separate from your Tapo login — use a different, strong password.
2. Find the camera's IP (Tapo app → Device Settings → Device Info, or your
   router's client list).
3. App **Settings** → Tapo IP + Camera Account user/password → Save.
4. **Live** screen → *Switch to Tapo RTSP / HA view*. The stream is
   `rtsp://user:pass@<camera-IP>:554/stream1` (TP-Link's documented URL).
   LAN only — never port-forward ports 554/2020 to the internet.

## MQTT settings (sync)

Use the **same broker the add-on uses** (e.g. the Mosquitto add-on):
Settings → MQTT host, port (1883, or your TLS port + *Use TLS*),
username, password → Save. Then **Sync → Sync now**:

- Every confirmed/corrected, not-yet-acked example is published at QoS 1
  to `animal_detector/camera_terrarium/learning/inbox`.
- A record is marked **acked only after the broker's PUBACK** — failures
  stay retryable with the error shown, and are never reported as delivered.
- A retained status message (totals, pending count, last sync) goes to
  `.../learning/status` on every sync and on app start.
- Unconfirmed records are never sent.

## Where your data lives (on the phone)

App-private storage (not visible to other apps, removed on uninstall):
- Images: `files/images/<uuid>.jpg`
- Database: `learning.db` (SQLite, table `examples`)
- Settings (incl. secrets): app-private SharedPreferences

## Label, export, backup

- **Capture** from Live → opens the Label screen: draw/adjust the box
  around the dragon, choose `bearded_dragon` or `no_dragon`, an optional
  behaviour tag (metadata only — basking/eating/etc. are *not* model
  classes), verification (confirm or correct the AI prediction shown), notes.
- **Library**: search + filter by label / behaviour / verification /
  sync state; tap to re-edit; Delete asks first.
- **Settings → Export dataset**: zip with `images/`, YOLO `labels/`
  (class 0 = bearded_dragon; no_dragon = empty label file), `data.yaml`,
  `classes.txt`, `metadata.csv` — ready for the project's Kaggle packaging.
  Unconfirmed/uncertain records are excluded unless you tick the toggle.
  Editing an already-synced record marks it not-exported again.
- **Export full backup**: the dataset zip **plus `learning.db`** and a
  readme. **Restore**: Settings → *Restore from backup*, pick the zip —
  database and images are replaced; restart the app afterwards.
  Passwords/tokens are in **no** export or backup.

## Tests

JUnit 4 tests in `src/test/java` cover: YOLO box validation/conversion,
the contract JSON (shape, no-dragon null box, escaping, rejections),
MQTT packet encoding (remaining-length, CONNECT flags, PUBLISH QoS 1,
PUBACK/CONNACK parsing), the node slug, label/behaviour mapping, and the
export filter. Run with `gradle testDebugUnitTest`, or manually with
kotlinc + the JUnit jars (see the project history — 25 tests, all passing
at v0.1.0 in the dev sandbox; 30 tests at v0.1.3).

## Screen capture (new in v0.1.3)

Kris watches the terrarium camera in the **Tapo app**, so the app can
capture frames from the phone screen itself:

1. Open **Screen capture** in the app and tap **Start screen capture**.
   Android shows its own permission prompt — it must be granted every
   session (Android's rule for MediaProjection).
2. Switch to the Tapo app and watch (fullscreen is cleanest — the
   capture includes whatever is on screen, buttons and all).
3. Capture a frame from the **Dragon Learning notification**
   ("Capture frame") or by returning to the Screen capture screen.
   The frame lands in the Library as an unconfirmed example, labelled
   like any other capture. Nothing is recorded continuously; only
   frames you explicitly capture are kept.
4. **Black-frame honesty:** if an app protects its picture
   (FLAG_SECURE), captures come out completely black. The app samples
   every frame and *refuses* all-black ones with an explanation
   instead of saving garbage.

Also in v0.1.1/v0.1.3: the HA live view never fails silently any more —
Settings has a **Test connection** button (checks HA + token + one real
camera frame and says in plain words what failed), error messages are
plain-language, and pasted HA addresses are forgiving (a missing
`http://` is added automatically).

## Known limitations (v0.1.3)

- **Images do not travel over MQTT** (contract v1: metadata only). Move
  images with the dataset export.
- **RTSP view is best-effort** via Android's `VideoView` — if the Tapo
  stream won't play there, the HA snapshot view still works; capture
  works from the HA view only.
- **No on-device AI inference.** "Correct the AI" means correcting the
  add-on's last presence result, fetched from HA when reachable.
- **Restore is basic**: whole-database replace, no merge, no integrity
  check beyond "zip contains learning.db".
- Live view is snapshots every ~2 s, not a continuous video stream
  (enough to pick good frames; easier on the camera's stream limits).
- The manual `build.sh` APK targets SDK 34 (the platform installed in the
  dev sandbox); the Gradle/CI build targets SDK 36. Same sources.
- Not yet tested on a real phone, real camera, or real HA — first
  on-device run is Kris's install.
