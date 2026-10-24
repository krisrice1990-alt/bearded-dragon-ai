# Bearded Dragon AI Learning App — Audit + Proposed Architecture
**Status: FOR REVIEW — nothing built, nothing pushed to GitHub.**
Written 2026-10-24 from Kris's build request in this chat. Per his rules:
separate branch when built, no merge to main / no release / no production
change without his approval, and GitHub build happens **after** this review.

---

## 1. Audit of the existing project (verified from disk + sync record)

**Repo:** https://github.com/krisrice1990-alt/bearded-dragon-ai (public).
Local working tree `~/workspace/bearded-dragon-ai/`; public staging
`~/workspace/animal-detector-public/` is what is synced to GitHub `main`
(snapshot sync record: 14 entries, latest commit `756ad84`, v1.3.0).

**Add-on (`bearded_dragon_ai/`, v1.3.0, arch aarch64/amd64/armv7):**
- `app/main.py` (660 lines) — headless, **outbound-only** worker. Loop:
  pull one JPEG via HA's authenticated `camera_proxy` → run full frame
  through the detector → publish presence via MQTT discovery → save
  near-miss frames for relabeling → feed activity tracker. Camera
  failure publishes *nothing* (never a fake absence).
- `app/ha_api.py` — Supervisor-token HA API client. **Safety guard:
  service calls are refused for every domain except `notify`** (unit-test
  enforced). This is the control-safety wall; the new work must not weaken it.
- `app/mqtt_pub.py` — MQTT discovery publisher (authenticated only, TLS
  supported, LWT availability). Entities per class: presence
  binary_sensor + last_seen timestamp sensor. Plus, when activity is
  enabled: `current_zone`, `basking/hide/feed/active/rest
  minutes_today`, `basking_visits_today`; plus camera diagnostics
  (`camera_status`, `last_frame_at`, `camera_failures_today`).
  **It only publishes — it does not subscribe to anything today.**
- `app/activity.py` (833 lines) — zone/session tracker with its own
  SQLite DB (daily summaries + sessions, persistent in /share).
  Camera-offline / unknown time is credited as `unknown` — never as
  basking, hiding, or absence. Basking needs a 120s settle; hide timeout
  30 min. This already implements the "don't count outages as hiding"
  rule on the HA side.
- `app/detector.py` + `app/ncnn_detector.py` — ONNX (onnxruntime) on
  64-bit, NCNN on armv7; model SHA-256 verified before load; class names
  from labelmap → ONNX metadata.
- `app/uncertain.py` — near-miss frame collector: the existing
  relabel/retrain loop hook the Learning App extends.
- `config.yaml` — **no `ports:`, no `ingress:`** (verified). This is
  Kris's "no door to knock on" rule, reconfirmed 2026-10-24.
- Tests: 13 test files in `bearded_dragon_ai/tests/` (activity, camera
  health, crash log, export, feed zone, MQTT-unavailable, NCNN,
  packaging, pipeline smoke, security surface, worker publish, config).

**Model / profile #1:** `bearded_dragon.onnx`, SHA-256 `147e7f86…d6d`,
classes = `bearded_dragon`, `heating_lamp` only. v3 (640px, test
mAP50 0.7578) exists in `training/kaggle/output_v3/` but is **not**
packaged — Kris's 2026-10-24 decision: keep v1 as profile #1.

**Training pipeline:** Kaggle (Kris's venue) — `training/kaggle/`
notebook + `package_dataset.py` + checklist; dataset in `dataset/`
(YOLO layout: images/labels, `data.yaml`), browser label tool in
`dataset/label_tool/index.html`. Splits already exist (train/val/test).

**Shelved label-app:** `label-app/` — framework-only Kotlin foundation
built 2026-10-20 on a misread instruction, marked **SHELVED, NOT
APPROVED** at the time. This new request is the first explicit approval
of a phone learning/labeling app. Proposal: reuse its proven patterns
(files dataset layout matching the desktop tool, touch box editor,
persistent keystore rule) but **not** its code as-is — it has no
database, no HA connection, targetSdk 34.

## 2. Camera — TP-Link Tapo C200 (named by Kris 2026-10-24 14:07 NDT)

Kris identified the camera in this chat: **Tapo C200** (TP-Link Tapo
pan/tilt Wi-Fi camera, 1080p, IR night vision — matches the IR frame
tested 2026-10-24). It exists in HA as **`camera.terrarium`**; the
add-on never holds camera credentials and reads frames through HA.

**Verified from TP-Link's official Tapo FAQ (checked 2026-10-24):**
Tapo wired cameras support **RTSP and ONVIF Profile S** for
third-party streaming. Before any third-party connection you must
create a dedicated **Camera Account** in the Tapo app (camera →
Device Settings → Advanced Settings → Camera Account) — a *separate*
username/password from the Tapo/TP-Link account (6–32 characters).
RTSP: port **554**, `stream1` = high quality, `stream2` = standard,
URL form `rtsp://username:password@<camera-IP>:554/stream1`.
ONVIF: service port **2020**. TP-Link's cautions: use RTSP/ONVIF only
on a trusted local network; Tapo Care + local microSD storage +
NAS/NVR/ONVIF recording can't all run at once (stream resources —
any two of the three; the third gets disabled), and TP-Link's
troubleshooting notes the camera allows only a limited number of
simultaneous streams (the Tapo app's own live view occupies one).
Which HA integration provides `camera.terrarium` is still not on
record (Tapo: Cameras Control via HACS supports the C200 locally;
ONVIF and Generic Camera are the other plausible routes) — not
blocking, because both app routes below work either way.

Consequence for the phone app — two supported routes, both in the app:
1. **Via Home Assistant (primary):** the app authenticates to HA and
   uses the same HA camera endpoints the add-on uses — `camera_proxy`
   snapshots and HA's camera stream for the live view. No extra
   credentials, works at home or through HA's own remote access,
   Tapo app untouched.
2. **Direct RTSP (local-network option):** on the home LAN the app
   can play `stream1`/`stream2` directly with AndroidX Media3's RTSP
   support (free, open-source), using the Camera Account credentials
   *Kris creates and enters in Settings* — stored in encrypted
   storage, never hardcoded, never logged, never exported. Lower
   latency at home; view-only.
- **No PTZ controls in the app.** The C200 can pan/tilt and ONVIF
  Profile S exposes it, but Kris already decided (2026-10-24) the
  camera stays fixed in its good position and the system is
  watch-only. That decision stands here.
- No hidden APIs, no reading the Tapo app's private feed, no
  bypassing camera security, no port-forwarding of 554/2020 to the
  internet (TP-Link explicitly warns against public exposure) —
  per the request.

## 3. Two collisions with standing rules — and how the design resolves them

**Collision A — "send data to the add-on" vs the no-door rule.**
The add-on has no inbound surface and Kris reconfirmed that rule today.
Resolution: **the app never talks to the add-on directly.** It talks to
HA / the MQTT broker, and the add-on receives over connections *it*
initiates:
- App → MQTT broker (authenticated, TLS) publishes learning events to
  `animal_detector/<camera>/learning/inbox`.
- Add-on change (minimal): `mqtt_pub.py`'s existing authenticated
  connection gains a **subscription** to that one topic. Subscribing
  over its own outbound broker connection opens **no listening port** —
  the no-door rule and `test_security_surface.py` stay intact.
- Alternative (not recommended): app fires HA events via the HA REST
  API and the add-on polls HA — more moving parts, no retained/dedupe
  story. MQTT is the fit because the broker, auth, and discovery
  plumbing already exist.
Images: transferred as **separate, optional** MQTT messages are a bad
idea above small sizes; proposal is images move by **export file**
(existing Kaggle zip flow) in phase 1, and in-app image transfer to HA
is phase 2, designed only after event sync is proven — and then as
phone-initiated upload to HA (HA is the hub), never to an add-on port.

**Collision B — behaviour labels vs model classes.**
The request's label list (basking, eating, digging…) mixes two kinds:
- **Object labels** (trainable): `bearded_dragon present` (+ box),
  `no dragon visible`. These are the only labels that become YOLO
  training data, matching the existing labelmap.
- **Behaviour tags** (metadata, not YOLO classes): basking, in hide,
  moving, eating, drinking, digging, other, uncertain. In the existing
  system basking/hide are *derived* from the dragon's box centre +
  zones by `activity.py` — training a detector to output "basking" as
  a class would corrupt that. So in the app these are stored as a
  separate `behaviour_tag` field, sent to HA as user-confirmed activity
  observations, and exported as metadata alongside (never inside) the
  YOLO label files. "Uncertain / needs review" is a review state, not
  a label, and uncertain records are excluded from exports by default.

## 4. Proposed Android app (`learning-app/`, new, separate)

- **Stack (all free/open-source, local processing):** Kotlin, Jetpack
  Compose UI, Room database, WorkManager for retryable sync, OkHttp
  for HA API, Eclipse Paho MQTT (or hivemq-mqtt-client) for MQTT,
  CameraX not needed (we display HA's stream, not the phone camera —
  though "use phone photo" import is a cheap extra). Gradle project,
  `minSdk 26`, `targetSdk` for Android 17 / API 37 per Kris's Pixel 7
  (exact API level confirmed against the SDK at build time).
  Package: `com.animaldetector.learning` (new — does not clash with
  the shelved labeler's package or its keystore).
- **Screens:** Live view (HA stream/snapshot + connection status) ·
  Capture & label (save frame, draw/adjust box, confirm-or-correct the
  AI prediction shown from the last add-on detection if available) ·
  Library (list, search, filter by label/behaviour/review-state/sync
  state, edit, delete) · Review queue (uncertain first) · Settings
  (HA URL + auth, camera entity, MQTT, export) · Sync status.
- **Database (Room), one record per example:** id (UUID = the sync
  event id), image file ref (app-private storage, path documented in
  the UI + README), captured_at, confirmed_label, behaviour_tag,
  box (normalised YOLO coords, validated 0–1), camera/source id,
  model_name + model_version, ai_prediction + ai_confidence,
  verification = `confirmed | corrected | unconfirmed`,
  notes, exported flag, sync state (`pending | sent | acked | failed`
  + attempts + last error). **Unconfirmed predictions are never
  stored as verified labels** — separate fields, enforced in code and
  tests.
- **On-device AI correction support:** the app does not run the model
  in phase 1; "correct the AI prediction" means correcting predictions
  received from HA (last detection state/attributes) or attached at
  capture time. Optional phase 3: bundle the ONNX via onnxruntime-
  android for on-phone predictions — flagged, not assumed.
- **HA connection:** HA's own auth (OAuth2 via the HA companion-app
  flow, token stored in Android Keystore-backed encrypted storage —
  never in code, logs, or exports). Status indicator = authenticated
  `GET /api/` + camera entity state check. Errors shown plainly,
  failed sends stay `pending` and retry with backoff (WorkManager);
  an event is marked delivered **only after** the broker PUBACK /
  HA response — never optimistically.
- **Duplicate protection:** event id = record UUID; add-on keeps a
  `learning_events` dedupe table (event_id primary key) — re-delivery
  is a no-op, proven by a test.
- **Export/backup:** one-tap export produces the existing project's
  dataset format (images/ + labels/ YOLO + data.yaml + a
  `metadata.csv` with behaviour tags, model version, verification) —
  directly consumable by `training/kaggle/package_dataset.py`.
  Full DB backup/restore = export/import of the Room DB + image
  folder as a single zip, with an integrity check on import.

## 5. Proposed add-on changes (separate, for review — NOT built yet)

All on the same feature branch, none on main:
1. `app/learning_inbox.py` (new) — parses/validates inbox messages,
   dedupes by event_id, writes to a `learning_examples` table in the
   existing activity SQLite DB (persistent across restarts).
2. `app/mqtt_pub.py` — subscribe to the inbox topic on the existing
   connection; publish new **diagnostic/learning discovery sensors**:
   `learning_examples_total`, `learning_pending_uploads`,
   `learning_last_sync` (timestamp), `learning_last_confirmed_activity`.
   Presence, last-seen, activity, and camera-health entities are
   **reused unchanged**.
3. `app/main.py` — wire the inbox handler in; nothing else in the loop
   changes. **No new ports, no ingress, ha_api notify-only guard
   untouched, no control of anything.**
4. `app/ha_api.py` — **no changes.**
5. New tests: inbox dedupe, malformed message rejection, sensor
   discovery payloads, security-surface test extended (still no
   listening sockets), persistence across restart.
Explicitly NOT in scope: counting camera-offline time as hide time
(existing tracker already never does this), basking-session *history*
views beyond the existing sessions table until separately tested —
per the request's own caution.

## 6. Training loop (unchanged venue, tightened claims)

App exports → `package_dataset.py` validation → Kaggle train (existing
notebook) → candidate model versioned alongside v1/v3 → compared on
the held-out test split against the packaged v1 (mAP50 + per-class,
plus Kris's-photo check) → **Kris approves before any model swap.**
Saving an image is data collection, not learning; nothing in the app
or docs will claim otherwise.

## 7. Testing plan (from the request §8, mapped)

Automated (CI on the branch + local): Room create/edit/delete/backup-
restore, label/box validation, dedupe, retry/backoff queue, export
integrity, HA auth-failure handling, MQTT disconnect/recovery,
API 37 build/lint. Add-on: the §5 tests + full existing suite green.
Path test with fakes: frame → labelled record → MQTT → inbox → sensor.
**Real-world tests (camera + Kris's HA + his Pixel 7) are a separate,
later step and will be reported as not-yet-done until they happen.**

## 8. Build & GitHub plan (only after Kris approves this proposal)

1. Branch `feature/learning-app` off main in
   `krisrice1990-alt/bearded-dragon-ai`; `learning-app/` (Android) +
   §5 add-on changes + this doc.
2. GitHub Actions workflow on that branch: add-on unit tests +
   Android Gradle build (unit tests, lint, **debug APK artifact**).
   — This is the "put on GitHub to build" step Kris named.
3. Report results here/in main chat; **no merge, no release** without
   Kris's separate approval. APK also delivered in chat (his network
   truncates ~13–16 MB downloads — Gradle/Compose APK size must be
   watched; if the debug APK exceeds that, deliver a slimmed build or
   split, and say so plainly).

## 9. Decisions needed from Kris before building

1. ~~Camera make + model~~ **ANSWERED 2026-10-24: Tapo C200** —
   RTSP/ONVIF verified, §2 updated. Remaining camera unknown (not
   blocking): which HA integration provides `camera.terrarium`, and
   whether Kris has Tapo Care / a microSD card in it (stream limits).
2. **Transport sign-off:** MQTT inbox (recommended) for learning data
   + HA API for camera/status — or HA-API-only.
3. **Repo shape sign-off:** `learning-app/` on a branch of the
   existing repo (recommended, per §10 of the request) vs a brand-new
   separate repo.
4. Behaviour tags as metadata (not model classes) — §3B above.

## 10. What has NOT been done

No code written, no branch created, nothing pushed, add-on untouched,
model untouched, no real-camera or real-HA test performed or claimed.
