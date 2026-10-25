# Animal Detector — Install Guide and Live Test

**What this is:** A Home Assistant add-on that watches one camera, runs a
trained model over the *full* picture every few seconds, and tells Home
Assistant whether your animal is there.

**Profile #1 in this guide:** a bearded dragon, on `camera.terrarium`.

**What this add-on does NOT do:** It never controls anything. It does not
turn heaters, lights, plugs, or switches on or off — in code it is only ever
allowed to call `notify` services (see `bearded_dragon_ai/app/ha_api.py`).
Home Assistant automations do any switching. An example automation *you*
control in Home Assistant is in Section 4 — it is not part of the add-on.

**How it works, in plain words:**

1. Every `scan_interval` seconds (default: 10) the add-on asks Home
   Assistant for one still photo from your camera, using Home Assistant's
   own `camera_proxy`. The add-on never holds your camera password — Home
   Assistant holds it.
2. It runs the whole photo through your ONNX model. There is no motion
   gate, so a dragon sitting perfectly still basking still counts.
3. It publishes the result to Home Assistant over MQTT (see Section 2).

The add-on has **no listening ports, no web page of its own, and no inbound
connections**. Every connection is one it makes outward: to Home Assistant
for photos, and to the MQTT broker for results. That is deliberate — there
is no door to knock on.

> **Ground truth for this guide:** Every option name, file path, entity
> name, and topic below comes from the actual code in
> `bearded_dragon_ai/app/` (`main.py`, `mqtt_pub.py`, `ha_api.py`,
> `config.py`, `detector.py`) and from
> `examples/profile_01_bearded_dragon/` (`options.json`, `labelmap.txt`).
> If the code changes, this guide needs updating to match.

---

## Before you start — checklist

You need all of these in place first:

- [ ] Home Assistant that can install add-ons (Home Assistant OS or
      Supervised), up to date.
- [ ] Your enclosure camera already added to Home Assistant, and you know
      its exact entity id — for example `camera.terrarium`.
      Check it in **Settings → Devices & services**, or in
      **Developer tools → States** (search for `camera.`).
      The add-on will refuse to start if `camera_entity` does not start
      with `camera.`
- [ ] The v1 model file, ready to copy (see Step 1.2): download
      `bearded_dragon.onnx` from the project release:
      https://github.com/krisrice1990-alt/bearded-dragon-ai/releases/download/v1.0.0/bearded_dragon.onnx
- [ ] A way to put files on your Home Assistant box — the **Samba share**,
      **File editor**, **Studio Code Server**, or **SSH** add-on, whichever
      you already use. The add-on itself accepts no uploads.
- [ ] About 20–30 minutes, plus time with the dragon in and out of the
      enclosure for the live test in Section 3.

**About the v1 model — known numbers (read this before the live test):**

| Item | Value |
|---|---|
| Model | YOLOv8n, 100 epochs at 320 px, trained 2026-10-20 |
| Precision | **0.84** — when it says "dragon", it is right most of the time |
| Recall | **0.77** — it misses roughly 1 in 4 dragon appearances in test photos |
| mAP50 (validation) | 0.81 |
| mAP50 (held-out test set, ONNX) | 0.76 |
| Presence threshold (`confidence_threshold`) | **0.45** |
| SHA-256 of the v1 model (`bearded_dragon.onnx`) | `147e7f864300d8eeced0cbfcb59450ff3d0eb35ccc2298433688e58700d71d6d` |
| Check on Kris's own enclosure photo | 1 detection: `bearded_dragon` at **0.698** confidence, box almost exactly on the hand-drawn label, no false alarms |

What that means in practice: expect the live test to be good, not perfect.
Only **one** of Kris's own camera photos was in the training set so far, so
accuracy on *his* camera is exactly what the live test is measuring. A
miss in the live test is useful information for the next retrain, not a
surprise failure.

---

## 1. Install the add-on and set the options

Do these steps in order. Set up MQTT (Step 1.1) *before* you start the
add-on for the first time, or the add-on will stop with an MQTT error —
that is by design, it refuses to run without authenticated MQTT.

### Step 1.1 — Install the Mosquitto broker and the MQTT integration

The add-on gets its MQTT broker and password **from the Supervisor** if
it can (code: `resolve_mqtt_settings()` in `app/mqtt_pub.py` first asks
the Supervisor's MQTT service via `GET /services/mqtt` in
`app/ha_api.py`). Set this up right and you never type an MQTT password
into this add-on.

1. Go to **Settings → Add-ons → Add-on store** (called **Apps** in newer Home Assistant versions).
2. Install **Mosquitto broker** (the official add-on) and start it.
   Leave its settings at the defaults unless you already run MQTT.
3. Go to **Settings → Devices & services**.
4. Home Assistant usually discovers the broker automatically and offers
   the **MQTT** integration — click **Configure** / **Add** and accept it.
   If it does not appear, click **+ Add integration → MQTT** and point it
   at the Mosquitto broker.
5. Confirm MQTT works before you continue: in **Settings → Devices &
   services → MQTT**, click **Configure → Listen to a topic**, enter `#`,
   and click **Start listening**. You may see other devices' traffic.
   Click **Stop listening** when done. No traffic is also OK at this
   stage — errors are not OK.

> **Users and passwords:** The Mosquitto add-on uses Home Assistant users
> (or users you define in the Mosquitto add-on's `logins:` option) to log
> in to the broker. The Supervisor hands the broker address and a working
> login to add-ons that ask for the MQTT service — that is the path this
> add-on prefers. You only need the manual `mqtt_*` options in Step 1.4
> if that lookup does not work on your system (see Troubleshooting).

> **TLS note — honest version:** The stock Mosquitto add-on normally
> serves port **1883 inside your home network: authenticated, but not
> encrypted**. The add-on supports TLS (`mqtt_use_tls: true`, normally
> with port 8883) for brokers that offer it. On a trusted home network
> 1883 is the normal Home Assistant setup. If your broker is outside
> your home network, use TLS — do not skip it.

### Step 1.2 — Put the model and labelmap in `/share/animal_detector/`

The example profile (`examples/profile_01_bearded_dragon/options.json`)
expects these exact paths. Keep the names exactly as shown:

```
/share/animal_detector/bearded_dragon.onnx
/share/animal_detector/bearded_dragon.txt
```

1. Using Samba / File editor / SSH on your Home Assistant box, open the
   **share** folder and create a folder inside it called
   `animal_detector`.
2. Download the model files **for your machine's architecture**
   from the project releases and copy them in. Everything else in
   setup is identical on every architecture — the add-on detects
   the machine and runs the right engine by itself — but the model
   download differs:
   - **amd64 or aarch64** (almost all PCs; Pi 4/Pi 5 with a 64-bit
     OS): download the v1 model and copy it in as
     `bearded_dragon.onnx` (the release file already has the right
     name — no rename needed):
     https://github.com/krisrice1990-alt/bearded-dragon-ai/releases/download/v1.0.0/bearded_dragon.onnx
     After copying, the file should be about 12 MB. If it is much
     smaller, the copy did not finish — copy it again.
   - **armv7** (32-bit ARM): download **both** files from the
     v1.4.0 release and copy both into `/share/animal_detector/`,
     keeping those exact names:
     https://github.com/krisrice1990-alt/bearded-dragon-ai/releases/download/v1.4.0/bearded_dragon.ncnn.param
     https://github.com/krisrice1990-alt/bearded-dragon-ai/releases/download/v1.4.0/bearded_dragon.ncnn.bin
     You do not need the `.onnx` file on armv7. Leave `model_path`
     in the settings pointing at
     `/share/animal_detector/bearded_dragon.onnx` — the add-on
     derives the NCNN file names from it.

   Not sure which architecture you have? 64-bit is by far the most
   common, so use the `.onnx` file. If your machine is actually
   armv7, the add-on log will say the NCNN param file was not
   found and the add-on runs in motion-only mode until the two
   NCNN files are copied in — nothing breaks, it just isn't
   detecting your animal yet.
3. Put the labelmap in the same folder as `bearded_dragon.txt`:
   copy `examples/profile_01_bearded_dragon/labelmap.txt` from this
   repository and save it under that name. Its content is exactly:

   ```
   0 bearded_dragon
   1 heating_lamp
   ```

   Line 1 is class 0, line 2 is class 1. Order matters — it must match
   the order the model was trained with. Do not swap them.
4. Double-check both files are really in `/share/animal_detector/` and
   not in a sub-folder inside it.

Why the second class exists: the model was also trained on the heating
lamp, so it learns "that bright thing is a lamp, not a dragon" instead of
guessing. You will get entities for both classes (Section 2) — the dragon
one is the one your automations use.

### Step 1.3 — Add this add-on repository to Home Assistant

1. Go to **Settings → Add-ons → Add-on store**.
2. Click the **⋮ (three dots, top right) → Repositories**.
3. Add this repository URL (from `repository.json` in this project):

   ```
   https://github.com/krisrice1990-alt/bearded-dragon-ai
   ```

4. Close the dialog and refresh the Add-on store. The store should now
   list the add-on. In `bearded_dragon_ai/config.yaml` the add-on is
   named **"Animal Detector"** (slug `bearded_dragon_ai`) —
   that is the name to look for.
5. Click the add-on, then **Install**. Wait for the install to finish.
   **Do not start it yet** — set the options first (Step 1.4).

> If the store does not show the add-on after adding the repository,
> refresh the page, then check **Settings → System → Logs** for a
> repository error. Nothing in this guide can continue until the add-on
> is installed.

### Step 1.4 — Set the add-on options

Open the installed add-on and go to its **Configuration** tab. Set these
options. These names are exact — they are the keys in
`app/config.py` and in the example profile's `options.json`.

| Option | Set it to | What it is |
|---|---|---|
| `camera_entity` | `camera.terrarium` — **replace with your real camera entity id** | The camera to watch. Must start with `camera.` |
| `model_path` | `/share/animal_detector/bearded_dragon.onnx` | The model file from Step 1.2 |
| `model_sha256` | `147e7f864300d8eeced0cbfcb59450ff3d0eb35ccc2298433688e58700d71d6d` | The v1 model's fingerprint. Recommended: the add-on checks the file against this before loading it (see Troubleshooting if it mismatches). Leave blank only if you are using a different model and do not have its hash |
| `labelmap_path` | `/share/animal_detector/bearded_dragon.txt` | The class-names file from Step 1.2 |
| `confidence_threshold` | `0.45` | How sure the model must be before the add-on says "present". This is the tested v1 value — do not tune it during the first live test |
| `scan_interval` | `10` | Seconds between photos — pick anything from 2 seconds (near-live) to 3600 (1 hour). Allowed range in the code: 2–3600 |
| `discovery_prefix` | `homeassistant` | Default MQTT discovery prefix. Leave it unless your MQTT integration uses a different one |
| `mqtt_host` | *(leave blank)* | Fallback only — see below |
| `mqtt_port` | `1883` | Fallback only. Use `8883` only with TLS below |
| `mqtt_use_tls` | `false` | `true` only if your broker offers TLS |
| `mqtt_username` | *(leave blank)* | Fallback only — see below |
| `mqtt_password` | *(leave blank)* | Fallback only. This is a password field in Home Assistant — it is masked in the UI |
| `log_level` | `info` | Set to `debug` only while troubleshooting |

**About the blank MQTT options:** Leave `mqtt_host`, `mqtt_username`,
and `mqtt_password` blank on the first try. On startup the add-on first
asks the Supervisor for the MQTT service; if Mosquitto and the MQTT
integration from Step 1.1 are set up, it gets the broker host, port,
username, and password from there and logs
`MQTT broker settings from Supervisor service`. Only fill the `mqtt_*`
options in by hand if that lookup fails on your system. Either way,
**all three of host, username, and password must end up known** — the
add-on refuses to connect to a broker anonymously and will stop with
`MQTT credentials missing: authenticated connections only`.

**Options you can leave at their defaults for the live test:** The
add-on has more options in `config.yaml` / `config.py` (for example
`analysis_width`, `motion_threshold`, `basking_zone`, `hide_zone`,
snapshot and retention settings, and `notify_service` / `notify_events`
— used for the crash notification, and for activity events when
activity tracking is on). None of them need changing
to run profile #1 with the model. The motion settings only matter
when the add-on runs in motion-only mode (no model file).

Click **Save** on the Configuration tab.

### Step 1.5 — Start the add-on and check the log

1. Go to the add-on's **Info** tab and click **Start**.
2. Turn on **Watchdog** if you like (optional — it restarts the add-on
   if it crashes), then open the **Log** tab.
3. A healthy start looks like this, in this order (wording from the code):

   ```
   detector mode: model
   MQTT broker settings from Supervisor service      <- if the lookup worked
   MQTT connected to <your broker>
   worker running: camera=camera.terrarium classes=['bearded_dragon', 'heating_lamp'] interval=10s
   ```

   - `detector mode: model` is the important line. If you instead see a
     warning that the model was unavailable and it is using motion, the
     model did not load — go to Troubleshooting *before* doing the live
     test, or you will be testing the wrong thing.
   - `classes=['bearded_dragon', 'heating_lamp']` proves the labelmap
     was read. If it says `class_0` instead, the labelmap was not found
     or the model has no class names — check `labelmap_path`.
4. Leave the add-on running and go to Section 2.

---

### Updating (one click, inside Home Assistant)

You never reinstall by hand. When a new version is published:

- Home Assistant shows an **Update** button on this add-on's page
  (and an update entity: *Animal Detector update*). One click installs
  it. The short list of what changed comes from the add-on's
  `CHANGELOG.md`, shown in the update dialog.
- Your settings, the model and labelmap in `/share/animal_detector/`,
  and all your entities are kept — an update only replaces the
  add-on's own code.
- Prefer zero clicks? On the add-on's page there is an **Auto-update**
  toggle. Turn it on and Home Assistant installs new versions by
  itself when they appear.
- Updates are checked against this repository, so keep it added under
  **Settings → Add-ons → Add-on Store → ⋮ → Repositories**.

## 2. MQTT — what should appear, and how to check it

### How the publishing works (so the checks make sense)

Code: `app/mqtt_pub.py`.

- On connect, the add-on publishes one **retained** discovery message per
  entity, under the `homeassistant/` discovery prefix. Retained matters:
  it is how the entities come back by themselves after a Home Assistant
  restart. Do not delete these topics.
- All entities are grouped under **one Home Assistant device**:
  `Animal Detector camera.terrarium`
  (device id in code: `animal_detector_camera_terrarium` — the camera
  entity id with non-alphanumeric characters turned into `_`).
- The camera is checked every scan (every 10 seconds by default).
  Presence is published when it changes, and the retained state is
  refreshed about once a minute as a heartbeat — near-live without
  flooding MQTT or Home Assistant's history. Published retained, as
  plain `ON` / `OFF`.
- On every presence change the add-on also saves that camera frame
  as a snapshot photo in `/share/animal_detector/snapshots/` (newest
  200 kept; turn it off with `snapshot_on_event: false`). Useful for
  checking what it saw — and good material for labeling later.
- Availability uses the MQTT **Last Will**: the add-on tells the broker
  "if I vanish, publish `offline` for me." Home Assistant then shows the
  entities as **unavailable** — never as a stale "dragon absent." See
  Test D in Section 3.
- The add-on also publishes a JSON attributes message per class with
  `confidence` and `last_seen`, which you can see on the entity in
  Developer tools → States.

### Entities that should appear

For `camera_entity: camera.terrarium`, two classes, you should get four
entities. The two that matter are the dragon ones:

| Entity | Type | What it means |
|---|---|---|
| `binary_sensor.camera_terrarium_bearded_dragon_present` | Binary sensor, device class `presence` | `on` = dragon detected at or above 0.45 confidence on the latest scan. `off` = not detected on the latest scan. `unavailable` = the detector itself is not running / not connected (see Test D) |
| `sensor.camera_terrarium_bearded_dragon_last_seen` | Sensor, device class `timestamp` | The time the dragon was last detected. Stops moving when detections stop — your best "is it still working?" check |
| `binary_sensor.camera_terrarium_heating_lamp_present` | Binary sensor, `presence` | Same, for the lamp class. Useful for confirming the model sees the enclosure; not used by the heat automation |
| `sensor.camera_terrarium_heating_lamp_last_seen` | Sensor, `timestamp` | Last time the lamp class was detected |

> **Naming note, so you are not confused on a newer Home Assistant:**
> The discovery topics in the code are
> `homeassistant/binary_sensor/camera_terrarium_bearded_dragon/config`
> and `homeassistant/sensor/camera_terrarium_bearded_dragon_last_seen/config`,
> with entity names "`bearded_dragon present`" and
> "`bearded_dragon last seen`". Depending on your Home Assistant version,
> the exact entity id slug can vary slightly (for example
> `binary_sensor.camera_terrarium_bearded_dragon` for the object in the
> discovery topic). **The reliable way to find them is the device page**
> (check 1 below) — all four entities are listed there under the one
> device, whatever the final slug is. Use the entity id *your* Home
> Assistant actually created in the automation in Section 4.

For reference, the MQTT topics behind the entities (camera slug
`camera_terrarium`, class slug `bearded_dragon`) are:

```
animal_detector/camera_terrarium/availability            -> online / offline (retained, Last Will)
animal_detector/camera_terrarium/bearded_dragon/state    -> ON / OFF (retained)
animal_detector/camera_terrarium/bearded_dragon/last_seen
animal_detector/camera_terrarium/bearded_dragon/attributes  -> {"confidence": ..., "last_seen": ...}
```

### How to check — 3 checks, in order

**Check 1 — the device page (do this first).**
**Settings → Devices & services → Devices**, search for
**Animal Detector**. Open `Animal Detector camera.terrarium`.
You should see the four entities above. If the device is not there at
all, MQTT discovery did not happen — see Troubleshooting.

**Check 2 — live state.**
**Developer tools → States**, search for `bearded_dragon`.
Watch `binary_sensor.…bearded_dragon_present` for a minute with the
dragon in view: it should settle to `on`, and its attributes should show
a `confidence` at or above 0.45. The `…_last_seen` sensor should show a
recent time and keep updating while the dragon is detected.

**Check 3 — raw MQTT (only if checks 1–2 fail).**
**Settings → Devices & services → MQTT → Configure → Listen to a topic**,
enter `animal_detector/#`, start listening. Within one scan interval
(10 seconds) you should see `state`, `last_seen`, and `attributes`
messages arriving. Also listen to `homeassistant/#` briefly after
restarting the add-on to confirm the discovery `…/config` messages are
published. If nothing arrives on either, the add-on is not connected to
the same broker as the MQTT integration — see Troubleshooting.

---

## 3. Live-test checklist

**Goal:** Prove three things with the real camera and the real dragon,
and write down what actually happened. A failed line is a result, not a
problem to hide — it tells us what the next retrain needs.

**Setup before you start:**

- [ ] Add-on log shows `detector mode: model` (Step 1.5). If it does
      not, stop and fix that first.
- [ ] `confidence_threshold` is `0.45` and `scan_interval` is `10`.
      Do not change either during the test.
- [ ] Open **Developer tools → States** filtered to `bearded_dragon`,
      and keep the add-on **Log** tab open in another tab/window.
- [ ] Know how you will safely take the dragon out and put her back
      (normal handling — do not stress the animal for a software test).
      The "empty enclosure" test can also be done when she is already
      out for normal handling/cleaning.
- [ ] Note the time you start. Checks run every ~10 seconds and a change
      is published as soon as it is seen, so allow **at least 30–60
      seconds** after each change before you judge a result.

### Test A — Dragon in the enclosure → sensor ON

- [ ] Dragon is in the enclosure, in the camera's view (basking spot is
      ideal — that is the hardest, stillest case, and the whole point
      of full-frame detection).
- [ ] Wait 60 seconds. Do not wave anything around to "help" it —
      motion is not what triggers this detector.

**Pass if, within about a minute:**

- [ ] `binary_sensor.…bearded_dragon_present` is **`on`**
- [ ] Its `confidence` attribute is **0.45 or higher**
      (on Kris's test photo the v1 model scored **0.698**)
- [ ] `sensor.…bearded_dragon_last_seen` shows a time within the last
      minute and keeps refreshing

Write down: time ______  confidence seen ______  pass / fail ______

*If it fails:* leave the dragon where she is, check the add-on log for
errors, and save a camera snapshot from Home Assistant of exactly what
the camera saw. That photo, labeled, is gold for the next retrain.
Given recall of 0.77, an occasional missed scan is expected — a sensor
that *never* turns on in 5 minutes of clear view is a real fail.

### Test B — Empty enclosure → sensor OFF

- [ ] Dragon is safely out of the enclosure (normal handling).
- [ ] Make sure no person, hand, or dragon-like object is in the
      camera's view. Leave the lamp and everything else as normal.
- [ ] Wait 60 seconds.

**Pass if, within about a minute:**

- [ ] `binary_sensor.…bearded_dragon_present` is **`off`**
- [ ] `sensor.…bearded_dragon_last_seen` **stops updating** — it still
      shows the last time from Test A, not a new time
- [ ] (Sanity check) the heating lamp entity may still be `on` — that
      is correct, the lamp is still there

Write down: time ______  turned off after ~______ seconds  pass / fail ______

*If it fails (stays `on` with an empty enclosure):* note the
`confidence` attribute. A stubborn false positive usually means
something in the empty enclosure looks dragon-like to a model trained
mostly on other people's enclosures — again, save that snapshot for
labeling. This is the profile #1 data gap (only 1 of Kris's own photos
in training) showing itself, and more of his labeled photos is the fix.

### Test C — Camera unplugged → NOT "off"

This is the safety test. A camera failure must **never** look like
"dragon gone" — an automation that turned the heat off because a camera
died would be dangerous. The code is built for this: when a photo fetch
fails, `run_once()` in `app/main.py` logs the failure and **publishes
nothing that cycle** (`Camera down ≠ animal absent`).

- [ ] Put the dragon back in the enclosure and confirm Test A passes
      again (sensor `on`, `last_seen` updating).
- [ ] Unplug the camera (or disable its Home Assistant integration /
      camera entity). Note the time: ______
- [ ] Watch the states page and the add-on log for 2 minutes.

**Pass if:**

- [ ] The add-on log shows a line like
      `camera fetch failed: Frigate latest.jpg for 'terrarium' returned HTTP …`
      (exact wording depends on how Frigate was disconnected), and
      the panel home says "Camera source: Frigate only — Frigate
      unavailable — retrying" — detection waits for Frigate and
      does not switch to another camera source.
- [ ] The presence sensor does **NOT flip to `off` because of the
      outage**. It holds its last published state (`on`), and
      `last_seen` stops advancing — the sensor has gone stale, not
      "absent". In Home Assistant terms the *camera* entity goes
      `unavailable`; the detector sensor must not turn that into a
      false `off`.
- [ ] No new `OFF` arrives on
      `animal_detector/camera_terrarium/bearded_dragon/state`
      (Check 3 in Section 2, if you want to prove it at the MQTT level)

**Fail if:** the presence sensor turns `off` at the moment the camera
dies. Stop and report that — do not connect any heat automation until
it is understood.

- [ ] Plug the camera back in. Within about a minute, photos should
      succeed again, `last_seen` should start updating again, and the
      sensor should reflect the dragon who is actually there.

Write down: held (did not turn off) yes / no ______  recovered yes / no ______

### Test D — Add-on stopped → sensor unavailable (bonus, 1 minute)

This tests the other half of the same promise — a dead *detector*:

- [ ] Stop the add-on (**Info** tab → **Stop**).
- [ ] Within about a minute, the four entities should show
      **unavailable** in Home Assistant. That is the MQTT Last Will
      working: the broker published `offline` on
      `animal_detector/camera_terrarium/availability` for the add-on
      that vanished.
- [ ] Start the add-on again and confirm the entities come back and
      resume updating.

**Fail if:** the entities sit at a stale `on`/`off` forever after the
add-on is stopped. That stale state is exactly what the Last Will
exists to prevent.

### Results summary (fill in and keep)

| Test | Expected | Result | Notes (times, confidence) |
|---|---|---|---|
| A — dragon in view | `on`, confidence ≥ 0.45, `last_seen` updating | | |
| B — empty enclosure | `off` within ~1 min, `last_seen` frozen | | |
| C — camera unplugged | Log shows fetch failure; sensor does **not** turn `off`; recovers on replug | | |
| D — add-on stopped | Entities go `unavailable`; recover on start | | |

Reality check to keep beside the results: v1 precision 0.84 / recall
0.77 on test photos. Flicker (an occasional single-scan miss dropping
the sensor to `off` for 10 seconds, then back to `on`) is possible with
any per-scan detector — it is also exactly why the automation in
Section 4 has a long absence grace period and never acts on a brief
`off`.

---

## 4. Example Home Assistant automation — heat switch with a grace period

> ### ⚠ This section is Home Assistant-side only — it is NOT part of the add-on
>
> The add-on only *detects and publishes*. The YAML below is an example
> **you** create, own, and can edit or delete in Home Assistant's
> automation editor. Putting it here does not add any control code to
> the add-on, and the add-on cannot call this switch itself — its code
> refuses every service domain except `notify`.

**What this example does — Kris's scope, in plain words:**

- Dragon detected (`on`) → heat switch **on**, straight away.
- Dragon not detected (`off`) → **wait**. Only if the sensor stays
  `off` continuously for the full grace period (**12 minutes** in this
  example — anywhere in the 10–15 minute range is the agreed design)
  is the heat turned off, and a notification is sent.
- Sensor `unavailable` or `unknown` (camera down, detector down,
  Home Assistant restart) → **do nothing**. Heat stays as it is.
- Net bias: **when in doubt, the heat stays ON.** A hiding dragon,
  a flickery detection, or a dead camera must never kill the heat.
  The grace period exists so a dragon hidden in her hide for a few
  minutes is never mistaken for a dragon who has been taken out.

**Before you paste it, replace these three placeholders:**

| Placeholder in the YAML | Replace with |
|---|---|
| `binary_sensor.camera_terrarium_bearded_dragon_present` | The exact entity id *your* Home Assistant created (see the naming note in Section 2) |
| `switch.enclosure_heat` | Your real heat switch / smart plug entity id |
| `notify.mobile_app_your_phone` | Your real notify service (find it in **Developer tools → Services**, search `notify.`) |

**To add it:** **Settings → Automations & scenes → Create automation →
Create new automation → ⋮ → Edit in YAML**, paste, then save. Or paste
into your `automations.yaml` if you manage automations by file.

```yaml
# EXAMPLE — HA-side automation only. NOT part of the Animal Detector add-on.
# Detector publishes presence; THIS automation (yours, in HA) does switching.
alias: "Bearded dragon — heat from detector presence (example)"
description: >
  Heat ON when the dragon is detected. Heat OFF only after the presence
  sensor has been continuously OFF for the full grace period.
  Unavailable/unknown never turns anything off.
mode: single

trigger:
  # Dragon seen -> heat on (immediate, no grace period in this direction)
  - platform: state
    entity_id: binary_sensor.camera_terrarium_bearded_dragon_present
    to: "on"
    id: "dragon_present"

  # Dragon not seen -> start the grace-period clock.
  # The `for:` below IS the grace period: this trigger only fires if the
  # sensor stays "off" for the whole 12 minutes without interruption.
  # Any flicker back to "on", or a change to unavailable/unknown,
  # resets the clock and this trigger does not fire.
  - platform: state
    entity_id: binary_sensor.camera_terrarium_bearded_dragon_present
    to: "off"
    for: "00:12:00"   # <-- grace period: 10–15 minutes. Change to taste, e.g. "00:15:00"
    id: "dragon_absent_long"

condition: []

action:
  - choose:
      # --- Present: make sure the heat is on ---
      - conditions:
          - condition: trigger
            id: "dragon_present"
        sequence:
          - service: switch.turn_on
            target:
              entity_id: switch.enclosure_heat   # <-- REPLACE with your switch

      # --- Absent for the full grace period: heat off + tell a human ---
      - conditions:
          - condition: trigger
            id: "dragon_absent_long"
          # Double-check at action time: still really "off" —
          # not unavailable, not unknown, not back to "on".
          - condition: state
            entity_id: binary_sensor.camera_terrarium_bearded_dragon_present
            state: "off"
        sequence:
          - service: switch.turn_off
            target:
              entity_id: switch.enclosure_heat   # <-- REPLACE with your switch
          - service: notify.mobile_app_your_phone   # <-- REPLACE with your notify service
            data:
              title: "Bearded dragon — heat turned off"
              message: >
                No dragon detected for 12 minutes, so the enclosure heat
                has been turned off. If she is just hiding, the heat will
                turn back on as soon as she is detected again.
```

**Why it is written this way:**

- The grace period is the trigger's `for: "00:12:00"`, not a `delay:` in
  the action. A `delay:` would still fire after an interruption; `for:`
  requires *continuous* `off` for the whole period, which is the safe
  behaviour.
- There is deliberately **no trigger on `unavailable`**. Test C and
  Test D states (camera down, detector down) therefore cannot turn the
  heat off through this automation.
- Turning heat back **on** has no grace period and no extra conditions:
  one good detection at ≥ 0.45 and the heat is on. Conservative means
  slow to turn off, fast to turn on.
- Test it before you trust it: with the automation enabled, run Test B
  (empty enclosure) and confirm the heat stays on for the first ~11
  minutes, turns off only after the full grace period, and that you get
  the notification. Then put the dragon back and confirm the heat comes
  straight back on.

> One honest limit: this example keys off a single binary sensor with
> no memory beyond the `for:` clock. A Home Assistant restart during
> the grace period restarts the clock (the sensor has to be `off` for
> a full, continuous period again) — which errs in the safe direction:
> heat stays on longer, never shorter.

---

## 5. Troubleshooting

Start every investigation the same way: open the add-on **Log** tab.
This add-on logs honestly — if the model did not load, if MQTT failed,
or if the camera failed, the log says so. Set `log_level: debug`
temporarily if `info` does not show enough.

| Problem — what you see | Likely cause (in the code) | What to check / do |
|---|---|---|
| **Model hash mismatch.** Log warns the model detector is unavailable with a SHA-256 mismatch, then `detector mode:` is motion, not model. Entities (if any) are for a `motion` class, not `bearded_dragon` | `detector.py` checks the file at `model_path` against `model_sha256` before loading (`_verify_model_sha256()`). The file on disk is not the file the hash belongs to — a partial copy, the wrong file (for example `best.pt` instead of `best.onnx`), or a hash pasted from a different run. `make_detector()` then honestly falls back to motion instead of pretending the model is running | 1. Re-download the model from the project release (https://github.com/krisrice1990-alt/bearded-dragon-ai/releases/download/v1.0.0/bearded_dragon.onnx), copy it to `/share/animal_detector/bearded_dragon.onnx`, and confirm the copied size (~12 MB). 2. Set `model_sha256` to exactly `147e7f864300d8eeced0cbfcb59450ff3d0eb35ccc2298433688e58700d71d6d` for the v1 file — no spaces, no line breaks. 3. If you are deliberately using a *different* model, either set its correct hash or clear `model_sha256` (blank = no check). 4. Restart the add-on and confirm `detector mode: model` |
| **MQTT auth failure / add-on stops at startup.** Log: `MQTT unavailable: …` and the add-on exits. Variants: `no MQTT broker configured (Supervisor service not found and mqtt_host is empty)`; `MQTT credentials missing: authenticated connections only — refusing to connect to the broker anonymously`; or `MQTT connect failed with code …` after connecting | `resolve_mqtt_settings()` in `mqtt_pub.py` requires host **and** username **and** password, Supervisor service first, `mqtt_*` options as fallback. Anonymous MQTT is a configuration error by design. A connect-failure code usually means the broker was reached but the login was rejected | 1. Confirm the **Mosquitto broker** add-on is installed *and started*, and the **MQTT integration** is set up (Step 1.1). 2. If you filled in `mqtt_*` options by hand, re-check them for typos; `mqtt_password` must be the broker user's password, and that user must exist (HA user or a Mosquitto `logins:` entry). 3. Confirm the add-on and the MQTT integration point at the *same* broker. 4. If you turned on `mqtt_use_tls`, confirm the broker actually offers TLS on the port you set (usually 8883) — TLS to a plain 1883 port will fail. 5. Restart Mosquitto, then restart this add-on |
| **Frigate failure (camera down).** Log shows one `camera fetch failed: Frigate …` warning per distinct error (repeats are debug, not warnings). Presence and `last_seen` stop updating; presence does **not** go to a fresh `off`. The panel home says "Camera source: Frigate only — Frigate unavailable — retrying" (or the specific status: Discovering Frigate / Camera not found / Invalid frame received / Authentication or permission error) | Detection takes frames from Frigate ONLY (`GET {base}/api/{camera}/latest.jpg`, `app/frigate.py`). There is no Home Assistant snapshot or stream fallback — when Frigate cannot serve a valid frame the cycle counts as a camera failure and `main.py` publishes nothing that cycle, by design, so a dead camera never reads as an absent animal. Recovery is automatic: the worker retries with bounded backoff and re-discovers Frigate if it appears later | 1. Check the panel home's Frigate status line first — it names the problem. 2. Check Frigate is installed *and started* (the old-CPU variant on this host: `http://ccab4aaf-frigate-oldcpu:5000`) and that its config lists the camera — a Frigate with no cameras reports "Camera not found". 3. If Frigate lists several cameras, set `frigate_camera` to the enclosure camera's name (or tap "Retry Frigate discovery" after fixing Frigate's config). 4. When Frigate recovers, this add-on recovers by itself on the next scan (≤ `scan_interval` seconds, plus backoff) — no restart needed |
| Log says `detector mode: motion` or `motion (model unavailable)`, but the hash is fine | The model file was not found, or ONNX Runtime could not load it. `make_detector()` falls back to motion and says so | Check `model_path` is exactly `/share/animal_detector/bearded_dragon.onnx`, the file is really at that path (not a sub-folder), and re-read the warning line above the mode line — it names the exact reason (for example `model file not found: …`) |
| Entities never appear in Home Assistant at all | Discovery never arrived: MQTT problem (above), wrong `discovery_prefix`, or the MQTT integration is not connected to this broker | Do Check 3 in Section 2. Confirm `discovery_prefix` is `homeassistant` (the MQTT integration's default). Restart the add-on while listening to `homeassistant/#` — you should see the `…/config` messages |
| Entities show the wrong classes (`class_0`, or only `motion`) | Labelmap not loaded: `Worker` in `main.py` warns `model has no class names … publishing as class_0 — set labelmap_path` | Check `labelmap_path` is exactly `/share/animal_detector/bearded_dragon.txt`, the file exists there, and its content is the two lines from Step 1.2. Restart the add-on |
| Sensor flickers `on`/`off` every few scans with the dragon in plain view | Per-scan detections near the 0.45 line, on a camera the model barely trained on (recall 0.77; only 1 of Kris's photos in v1 training) | Do not "fix" it by lowering `confidence_threshold` mid-test — record it. Save snapshots of the misses for labeling (the add-on also saves near-miss frames, confidence 0.20–0.45, to `/data/uncertain` for the relabel loop — see `app/uncertain.py`). More labeled photos from this camera + a retrain is the real fix. The Section 4 grace period makes this flicker harmless for heat |
| `last_seen` never updates, but presence sometimes turns `on` | `last_seen` is only published on scans where the class is present — but if it *never* moves, MQTT state after the first publish is not reaching HA | Re-run Checks 2–3 in Section 2. Check for a second MQTT broker / a second MQTT integration entry confusing which broker HA listens to |

**If you get stuck, report these three things** (they pin down almost
every failure): (1) the add-on log from startup to the failure,
especially the `detector mode:` line and any `MQTT unavailable` /
`camera fetch failed` lines; (2) the exact `camera_entity`,
`model_path`, and `labelmap_path` values from the Configuration tab;
(3) what **Developer tools → States** shows for the `bearded_dragon`
entities at that moment.

---

### Crash logs — if the add-on ever dies

- The add-on has the Supervisor **watchdog** on: if it crashes, Home
  Assistant restarts it automatically.
- Before exiting, a crash writes a timestamped report to
  `/share/animal_detector/logs/` (for example
  `crash_20261024_120501.log`, newest 20 kept). The folder is in
  `/share`, so it survives restarts and updates, and you can open it
  with the File editor or Samba.
- On the next start, the crash shows in the add-on **Log** tab as
  `previous crash log found: …`. If you set `notify_service` (Step
  1.4) and left `crash` in `notify_events`, you also get a Home
  Assistant notification with the newest report attached in the
  message — point `notify_service` at an email notify service if you
  want crash reports by email.
- Asking for help? Send the newest `crash_*.log` file — it says
  exactly what failed, in order.

## Appendix — exact reference values

Copied from the code and the example profile. Do not retype from memory
— copy from here.

**Example profile** (`examples/profile_01_bearded_dragon/options.json`):

```json
{
  "camera_entity": "camera.terrarium",
  "confidence_threshold": 0.45,
  "labelmap_path": "/share/animal_detector/bearded_dragon.txt",
  "log_level": "info",
  "model_path": "/share/animal_detector/bearded_dragon.onnx",
  "model_sha256": "",
  "mqtt_host": "",
  "mqtt_port": 1883,
  "mqtt_use_tls": false,
  "scan_interval": 10
}
```

Note: the example file leaves `model_sha256` blank. For the live test
with the known v1 file, fill in the v1 hash from Step 1.4 so the
integrity check is actually protecting you.

**Labelmap** (`examples/profile_01_bearded_dragon/labelmap.txt`):

```
0 bearded_dragon
1 heating_lamp
```

**V1 model:**

- File: release asset `bearded_dragon.onnx` — https://github.com/krisrice1990-alt/bearded-dragon-ai/releases/download/v1.0.0/bearded_dragon.onnx
- Install as: `/share/animal_detector/bearded_dragon.onnx`
- SHA-256: `147e7f864300d8eeced0cbfcb59450ff3d0eb35ccc2298433688e58700d71d6d`
- Metrics: precision 0.84, recall 0.77, mAP50 0.81 (validation),
  mAP50 0.76 (held-out test set, ONNX)
- Threshold used for presence: 0.45 (`confidence_threshold`)
- Uncertainty band saved for relabeling: 0.20 to 0.45
  (`uncertainty_low` default in `app/config.py`)

**Security properties to expect (and to not "fix" away):**

- No `ports:` and no Ingress in `bearded_dragon_ai/config.yaml` — there
  is nothing to browse to, and that is correct.
- The add-on never holds camera credentials; detection frames
  come from Frigate's `latest.jpg` over the local network
  (code: `app/frigate.py`), with no login — Frigate serves it
  without one by design. The panel's live view may still show
  a Home Assistant stream picture when Frigate is not adopted
  yet, but that picture is labelled as such and never feeds
  detection.
- Service calls are notify-only in code, enforced by a test
  (`tests/test_security_surface.py`). If you ever see this add-on try
  to call a `switch`, `light`, or `climate` service, that is a bug to
  report, not a feature.
- MQTT without credentials is refused, always.
