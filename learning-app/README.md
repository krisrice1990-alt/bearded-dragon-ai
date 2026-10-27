# Dragon Learner (Android companion app) — v0.2.0

The phone companion for the **Animal Detector** Home Assistant add-on.
v0.2.0 does ONE job:

1. **Take a photo** of your pet (system camera — in or out of the cage),
2. **Outline him** (draw the box), then
3. **Send** — the photo + outline travel over MQTT (contract v2) to the
   add-on, which files them into the same `feedback/boxed/` lessons its
   own Teach spot uses, so they count toward the same Learn training.

A photo counts as sent only when the add-on confirms it filed the
lesson (a real filing ack — never just a broker PUBACK). Photos taken
offline wait in the app's queue and send themselves when the
connection works again; unconfirmed photos retry with the same
event_id, and the add-on dedupes them.

It is **not** a terrarium control app: it never touches heating,
lighting, switches or thermostats. Gone in v0.2.0: live view, screen
capture, the library, dataset export/backup, Tapo fields, and every
typed connection setting.

- Package: `com.animaldetector.learning` · min Android 8.0 (API 26) ·
  version 0.2.0 (code 12).
- Framework-only Kotlin: no AndroidX, no Compose, no third-party
  runtime libraries. MQTT is a small hand-written MQTT 3.1.1 client in
  this repo (QoS 1 publish + subscribe for the ack wait).
- Design: `../DESIGN.md` in the dragon-learning-redesign folder
  (transport, pairing payload, contract v2, queue/ack rules).

## Connect (one time, no typing)

1. In Home Assistant, open **Bearded Dragon Detector** and tap
   **“Connect the Dragon Learner app”**. On the same phone, this app
   opens with the connection inside it. (If Home Assistant is open on
   a computer instead, the same section shows a QR code carrying the
   same payload.)
2. The app runs a test and only says **Connected ✓** when the detector
   answers it.
3. If the tap didn't open the app, use **Copy pairing link** there and
   paste it on this app's Connect screen.

The pairing payload carries the broker settings the add-on already
uses, a dedicated pairing token, and your pet's name. There is no Home
Assistant login/token in the app at all. Needs the add-on at 1.12.59
or newer; if the pairing is reset in Home Assistant, just connect
again the same way.

## Updates

Updates install over the top as long as the APK is signed with the
same keystore (`learningapp.keystore`, kept locally, never
committed). The app checks its update feed
(`learning-app/update.json` on `feature/learning-app`) on launch and
from the Connection & updates screen — never silently.

Examples labelled with the old app and never confirmed sent are kept:
they join the v2 send queue automatically (marked as legacy lessons).

## Build

Either Gradle (`gradle assembleDebug` — the project is this directory)
or `./build.sh` (manual aapt2 → kotlinc → D8 → apksigner pipeline used
in the dev sandbox, where the Gradle daemon can't run; it signs with
the same persistent keystore).
