# Animal Detector — Activity Tracking and Dashboard

**What this is:** An optional upgrade to the Animal Detector add-on.
With activity tracking turned on, the add-on does more than report
whether your animal is present: it records *where* in the camera frame
the animal spends its time (basking zone, hide zone, or elsewhere),
how long it stays there, how much it moves, and how each day compares
to its usual routine. Everything is published into Home Assistant as
extra sensors next to the presence and last-seen sensors you already
have, so you can build a simple daily dashboard from them.

Activity tracking is **off by default**. Nothing in this document
applies until you set `activity_enabled: true` in the add-on options.
The detector itself, the presence sensor, and the detection-only rule
do not change: the add-on still never controls heaters, lights,
plugs, switches, or thermostats, and it still makes no inbound
connections. Activity tracking reads detections the add-on already
makes and writes them down — that is all.

This guide assumes the add-on is already installed and detecting (see
`docs/INSTALL_AND_LIVE_TEST.md`). The examples use profile #1:
`camera.terrarium` and the `bearded_dragon` class. Replace both with
your own camera entity and class names.

---

## 1. What it can and cannot tell you

Read this first. The numbers this feature produces are useful, but
only for what they actually are.

**What it can tell you:**

- How much time the detected animal spent with the centre of its
  detection box inside the area of the frame *you* defined as the
  basking zone, the hide zone, or elsewhere.
- When those visits started and ended, and how many there were in a
  day.
- Whether the detected centre moved much between scans (active) or
  barely moved (resting), by a simple distance measure.
- How today's totals compare to the animal's recent daily totals,
  once enough days have been recorded.

**What it cannot tell you:**

- **It is not behaviour recognition.** The add-on does not know what
  the animal is *doing*. It cannot tell climbing from exploring, or
  basking posture from simply sitting in the basking area. "Basking
  minutes" means "minutes detected inside the zone you drew around
  the basking spot" — nothing more.
- **It does not measure body temperature**, and time in the basking
  zone is not proof the animal is warm enough. It is a position
  estimate from one camera, not a thermometer.
- **It does not diagnose health.** The optional unusual-pattern
  notification (Section 5) flags a day that looks different from the
  recorded routine so you can go and look. A quiet day can have
  ordinary causes, and a real problem can look like a normal day.
  Only actually looking at the animal settles anything.
- **A hidden animal and a broken setup can look the same.** If the
  animal is somewhere the camera cannot see, or the camera or model
  is failing, the result is the same gap in the record. This is why
  gaps are recorded as **unknown** time, never as "absent" and never
  as time in any zone (Section 2).
- **Accuracy depends entirely on your zones.** The zones are
  rectangles you set for *your* camera view. If they do not line up
  with your basking spot and hide, every total derived from them is
  wrong in a consistent, believable-looking way. Setting them
  carefully (Section 2) matters more than any other setting here.

---

## 2. Setup

All settings are on the add-on's **Configuration** tab, alongside the
options from the install guide.

### Step 2.1 — Turn activity tracking on

| Option | Set it to | What it is |
|---|---|---|
| `activity_enabled` | `true` | Master switch for everything in this guide. Default is `false` — presence detection only |

### Step 2.2 — Work out your zone coordinates

Zones are rectangles written as `[x1, y1, x2, y2]`, as **fractions of
the frame** from 0 to 1:

- `x` is measured from the **left** edge of the picture.
- `y` is measured from the **top** edge of the picture.
- `[x1, y1]` is the rectangle's top-left corner, `[x2, y2]` its
  bottom-right corner. `x2` must be greater than `x1`, and `y2`
  greater than `y1`.

**How to find your numbers:**

1. In Home Assistant, open your camera and save a snapshot of the
   normal enclosure view.
2. Look at where the basking spot actually is in that picture and
   estimate its corners as fractions. A quick way: divide the picture
   into tenths in your head. If the basking area starts a bit past
   halfway across and a little below the top, its `x1` is about
   `0.55` and its `y1` about `0.05`.
3. Do the same for the hide.
4. Enter the two rectangles as `basking_zone` and `hide_zone`.

**Example only — replace with your own:** if the lamp and basking
area are in the top-right of the frame and the hide is at the
bottom-left, the settings might look like:

```yaml
basking_zone: [0.55, 0.05, 0.95, 0.45]   # EXAMPLE - measure your own frame
hide_zone: [0.02, 0.55, 0.30, 0.95]      # EXAMPLE - measure your own frame
feed_zone: [0.40, 0.60, 0.60, 0.95]      # EXAMPLE - measure your own frame
```

Those numbers describe one particular camera view. Copied into a
different setup they will be wrong. A detection only counts as being
in a zone when the **centre of its bounding box** falls inside the
rectangle, so make the rectangle cover where the animal's body centre
sits when it is using that spot, not just the spot itself.

There are three zones: `basking_zone`, `hide_zone`, and `feed_zone`
(time near the feeding area — the add-on cannot tell whether the
animal actually ate). If rectangles overlap, the priority is
basking, then feed, then hide.

**Easier: the zone calibration tool.** Estimating fractions by eye
works, but the project also ships a small single-page tool that
does it visually: `tools/zone_calibrator/index.html` in the project
repository. Download that one file and open it in any browser (it
works straight from disk, nothing is uploaded — the image never
leaves your computer). Load a snapshot from your camera, pick a
zone (Basking / Hide / Feeding), drag the rectangle over the image,
and repeat for the other zones. The tool shows the exact
`basking_zone:` / `hide_zone:` / `feed_zone:` lines to paste into
the add-on configuration.

### Step 2.3 — The timing settings

These have sensible defaults. Change them only if the defaults do not
fit how your animal uses the enclosure.

| Option | Default | What it does |
|---|---|---|
| `basking_settle_seconds` | `120` | The animal must be detected in the basking zone continuously for this long before a basking visit counts. Walking through the zone does not start a visit. If detections drop out for less than `activity_gap_seconds` (below) during that time, the clock keeps running |
| `activity_gap_seconds` | `300` | Short gaps in detection — a scan or two missed, a brief camera hiccup — are recorded as **unknown** time, up to this many seconds. Unknown time is never counted as basking, hiding, active, resting, or absent. A longer gap ends the current session at the last actual detection |
| `hide_timeout_minutes` | `30` | How long the animal can stay in the hide zone, or go completely unseen, before the `hiding_long` notification fires (Step 2.4). It fires **once per bout** — it does not repeat while the same bout continues |
| `moving_motion_threshold` | `0.02` | Movement between one scan and the next, as a fraction of frame size, that separates **resting** from **active**. Centre moved less than this = resting; more = active. Smaller values make "active" easier to trigger |

Time when the camera itself fails is also unknown time, for as long
as the failure lasts — the same rule as presence, where a camera
failure never publishes a fake "absent".

### Step 2.4 — Optional notifications

These events work through the same `notify_service` /
`notify_events` settings as the crash notification (see the install
guide). The first three are about the camera itself; the last two
belong to activity tracking:

| Event name | Fires when |
|---|---|
| `camera_offline` | The camera could not be fetched **3 times in a row**. Once per outage — it does not repeat while the camera stays down. `camera_offline` and `camera_recovered` are in the default `notify_events`, so they work as soon as `notify_service` is set |
| `camera_recovered` | The first successful frame fetch after a `camera_offline` bout. Once per outage |
| `camera_stale` | The camera keeps returning the **identical frame** for over 10 minutes — a frozen image. While the image is stale, activity time counts as unknown (the tracker treats it like a camera failure), but presence keeps publishing from the frozen frame as before. Once per stale bout. **Not** in the default `notify_events` — add it if you want it |
| `hiding_long` | The animal has been in the hide zone, or completely unseen, for longer than `hide_timeout_minutes`. Once per bout |
| `activity_unusual` | A day's basking is far below the animal's usual pattern by late afternoon. Only available after a routine baseline exists (Section 5) |

Add the ones you want to `notify_events`, and set `notify_service`
(e.g. `notify.mobile_app_your_phone`) if you have not already.
One or two failed fetches never send anything — short hiccups are
ignored by design.

### Step 2.5 — Restart and check

Restart the add-on and check the **Log** tab. Then go to
**Settings → Devices & services → Devices**, open the
`Animal Detector camera.terrarium` device — the new sensors from
Section 3 should be listed on the same device as your presence and
last-seen sensors.

---

## 3. The sensors

Activity sensors are created per detected class, through the same
MQTT discovery as the presence sensor, and live on the same Home
Assistant device. Following the existing naming pattern
(`binary_sensor.<camera>_<class>_present`,
`sensor.<camera>_<class>_last_seen`), the activity sensors are
`sensor.<camera>_<class>_<name>` — for `camera.terrarium` and
`bearded_dragon`:

| Entity | What it shows | Unit / values |
|---|---|---|
| `sensor.camera_terrarium_bearded_dragon_current_zone` | Where the animal was on the latest scan | `basking`, `feed`, `hide`, `elsewhere`, or `unknown` (no usable detection — gap, hidden, or camera problem) |
| `sensor.camera_terrarium_bearded_dragon_basking_minutes_today` | Minutes counted as basking so far today (after the settle time in Step 2.3). Carries the daily summary and routine baseline as attributes (Section 5) | minutes |
| `sensor.camera_terrarium_bearded_dragon_basking_visits_today` | Number of basking visits counted so far today | count |
| `sensor.camera_terrarium_bearded_dragon_hide_minutes_today` | Minutes detected in the hide zone so far today | minutes |
| `sensor.camera_terrarium_bearded_dragon_feed_minutes_today` | Minutes detected in the feed zone so far today — time near the feeding area, **not** proof the animal ate | minutes |
| `sensor.camera_terrarium_bearded_dragon_active_minutes_today` | Minutes where the detected centre moved more than `moving_motion_threshold` between scans | minutes |
| `sensor.camera_terrarium_bearded_dragon_rest_minutes_today` | Minutes detected but effectively still (centre movement below the threshold) | minutes |

**Camera diagnostics** (one set per camera, not per class — same
device, also only when activity tracking is on):

| Entity | What it shows | Unit / values |
|---|---|---|
| `sensor.camera_terrarium_camera_status` | Camera health from the add-on's point of view | `ok`, `offline` (the latest fetch failed), or `stale` (identical frame for over 10 minutes) |
| `sensor.camera_terrarium_last_frame_at` | When the last frame was successfully fetched | timestamp |
| `sensor.camera_terrarium_camera_failures_today` | Failed frame fetches since local midnight. This is an in-memory counter: it resets when the add-on restarts | count |

Notes:

- "Today" means the local calendar day. The daily totals reset at
  midnight; the finished day is kept as a daily summary (Sections 4
  and 5).
- Time recorded as **unknown** appears in none of the minute totals.
  On a good day basking + hide + elsewhere + unknown roughly adds up
  to the time the add-on was running; a large unknown share means the
  animal was out of view, or detection was failing — the totals
  cannot tell you which.
- The `heating_lamp` class (profile #1's second class) also gets
  activity sensors, since sensors are per class. They are harmless;
  ignore them and use the `bearded_dragon` ones.
- As with presence, availability comes from the MQTT Last Will: if
  the add-on stops, these sensors go **unavailable** rather than
  freezing at their last values.

---

## 4. Example dashboard — "Pet Life"

This is a starting-point Lovelace dashboard built from the sensors in
Section 3, laid out as a **"Pet Life" dashboard for Spike**: live
picture and status at the top, today's numbers as metric tiles in
the middle, camera health underneath, and history graphs at the
bottom. It is **metric-heavy on purpose** — every number the
add-on publishes for the animal is on the page, grouped by what it
means (presence, zones, movement, camera health) instead of one
long list. It is **your** dashboard, in Home Assistant — the add-on
has no web page of its own and none is added by this feature.

It uses **built-in Home Assistant cards only** (picture, entity,
grid, stack, entities, history-graph, markdown) — no HACS, no
custom cards, nothing extra to install. The section headers are
plain markdown cards, so the page reads as labelled groups rather
than a wall of tiles.

Replace the entity ids with the ones your Home Assistant actually
created (find them on the device page, as in the install guide).
The examples use profile #1: `camera.terrarium` and the
`bearded_dragon` class. This dashboard only displays sensors — it
contains nothing that controls anything.

To use it: **Settings → Dashboards → ⋮ → New dashboard**, create an
empty dashboard, then **Edit → ⋮ → Raw configuration editor** and
paste:

```yaml
title: Pet Life — Spike
views:
  - title: Today
    path: today
    cards:
      # --- Header -------------------------------------------------
      - type: markdown
        content: |
          ## 🦎 Spike — Pet Life
          Live picture, today's numbers, and the week's pattern.
          Everything here is a reading, not a control.

      # --- Live view + status ------------------------------------
      # Left: the enclosure camera. Right: is Spike there, where,
      # and when he was last seen.
      - type: horizontal-stack
        cards:
          - type: picture-entity
            entity: camera.terrarium
            camera_view: live
            show_state: true
            show_name: false
          - type: vertical-stack
            cards:
              - type: entity
                name: Spike right now
                icon: mdi:eye
                entity: binary_sensor.camera_terrarium_bearded_dragon_present
              - type: entity
                name: Current zone
                icon: mdi:map-marker
                entity: sensor.camera_terrarium_bearded_dragon_current_zone

      # --- Today at a glance --------------------------------------
      # The four minute totals, side by side. These are the numbers
      # to compare day to day.
      - type: markdown
        content: |
          ### ☀️ Today at a glance
      - type: grid
        columns: 4
        square: false
        cards:
          - type: entity
            name: Basking
            icon: mdi:weather-sunny
            entity: sensor.camera_terrarium_bearded_dragon_basking_minutes_today
          - type: entity
            name: Hide
            icon: mdi:home
            entity: sensor.camera_terrarium_bearded_dragon_hide_minutes_today
          - type: entity
            name: Active
            icon: mdi:run
            entity: sensor.camera_terrarium_bearded_dragon_active_minutes_today
          - type: entity
            name: Resting
            icon: mdi:sleep
            entity: sensor.camera_terrarium_bearded_dragon_rest_minutes_today

      # --- Visits, feeding, last seen ------------------------------
      - type: markdown
        content: |
          ### 🍽️ Visits & feeding
      - type: grid
        columns: 3
        square: false
        cards:
          - type: entity
            name: Basking visits
            icon: mdi:counter
            entity: sensor.camera_terrarium_bearded_dragon_basking_visits_today
          - type: entity
            name: Feed zone
            icon: mdi:food
            entity: sensor.camera_terrarium_bearded_dragon_feed_minutes_today
          - type: entity
            name: Last seen
            icon: mdi:clock
            entity: sensor.camera_terrarium_bearded_dragon_last_seen

      # --- Camera health -------------------------------------------
      # If these look wrong, the numbers above can't be trusted —
      # check the camera first (Section 7).
      - type: markdown
        content: |
          ### 📷 Camera health
      - type: entities
        show_header_toggle: false
        entities:
          - name: Camera status
            icon: mdi:camera
            entity: sensor.camera_terrarium_camera_status
          - name: Last frame
            icon: mdi:clock-outline
            entity: sensor.camera_terrarium_last_frame_at
          - name: Failed fetches today
            icon: mdi:alert-circle-outline
            entity: sensor.camera_terrarium_camera_failures_today

      # --- History --------------------------------------------------
      - type: markdown
        content: |
          ### 📈 The week so far
      - type: history-graph
        title: Basking minutes — past 7 days
        hours_to_show: 168
        entities:
          - entity: sensor.camera_terrarium_bearded_dragon_basking_minutes_today
            name: Basking minutes (daily total, resets at midnight)
      - type: history-graph
        title: Active vs resting — past 7 days
        hours_to_show: 168
        entities:
          - entity: sensor.camera_terrarium_bearded_dragon_active_minutes_today
            name: Active
          - entity: sensor.camera_terrarium_bearded_dragon_rest_minutes_today
            name: Resting
      - type: history-graph
        title: Where Spike has been — past 24 hours
        hours_to_show: 24
        entities:
          - entity: sensor.camera_terrarium_bearded_dragon_current_zone
            name: Zone
```

Reading the graphs: the minute sensors climb during the day and
reset to zero at midnight, so the week shows as a row of daily
ramps. The height each ramp reaches before it resets is that day's
total — that is the number to compare day to day. The zone graph
shows the same idea for place instead of time: each step is a move
between basking, feed, hide, elsewhere, or unknown. A long flat
stretch of `unknown` means the animal was out of view or detection
was failing — the totals cannot tell you which (Section 1).

**Making it yours:** keep the layout and swap the pieces — drop
the feed-zone tile if you don't use a feed zone, add the
`heating_lamp` sensors from the same device if you want them, or
move the camera-health group to the top on days you are
troubleshooting the camera. The grouping is the point: status
first, today's numbers second, health third, history last.

## 5. Daily summaries, the routine baseline, and the unusual-pattern flag

**Daily summaries.** At the end of each day, the day's totals —
basking minutes, basking visits, hide minutes, active minutes, rest
minutes, and unknown minutes — are stored as a daily summary in the
local history database (Section 6) and published as attributes on the
`basking_minutes_today` sensor, so you can read recent days without
digging through Home Assistant's recorder history.

**Routine baseline.** A single day means little on its own, so once
at least **7 days** of summaries exist, the add-on also publishes a
routine baseline: the **median basking minutes over the most recent
14 days** (or over however many days exist, until 14 have been
recorded), as an attribute on the same sensor. A median is used
because one odd day — a cleaning day, a day out of the enclosure —
should not drag the "usual" figure around. Until 7 days exist there
is no baseline, and that is the correct state, not an error.

**The unusual-pattern flag.** If you enabled the `activity_unusual`
notification event (Step 2.4), then once a full **14 days** of
baseline exist, the add-on checks late each afternoon: if today's
basking time so far is far below the baseline — the kind of
difference that is not explained by normal day-to-day variation —
it sends one notification through your `notify_service`.

Read that notification for exactly what it is: **"today looks
different from this animal's recorded routine — worth going to
look."** It is not a health diagnosis, and it is not evidence that
anything is wrong. Known innocent causes include:

- the animal being out of the enclosure for handling or cleaning,
- the animal spending the day somewhere the camera cannot see,
- the camera being moved, blocked, or failing,
- the zones no longer matching the enclosure after furniture or the
  lamp was moved,
- the model simply missing more detections than usual.

Equally, the *absence* of a flag is not a clean bill of health — the
flag only compares one number (basking time) against its own recent
history. If you are worried about the animal, look at the animal.

---

## 6. Privacy, storage, and turning it off

**Where the history lives.** Session records and daily summaries are
stored locally in a small SQLite database on the Home Assistant box:

```
/share/animal_detector/activity.db
```

Being under `/share`, it survives add-on restarts and updates, like
the model and snapshots. **Nothing leaves the machine** — activity
data is not uploaded, synced, or sent anywhere. The sensors and
summaries appear in Home Assistant because the add-on publishes them
over your own MQTT broker, the same as presence.

**How long it is kept:**

| Data | Kept for | Setting |
|---|---|---|
| Session records (individual zone visits and activity periods) | 14 days by default | `retention_days_observations` |
| Daily summaries (one row of totals per day) | 365 days by default | `retention_days_summaries` |

Older records are deleted automatically. The daily summaries are
small — a year of them is a negligible file; the 14-day session
records are the bulk of the database.

**CSV export.** So the history is useful outside Home Assistant
too, the add-on writes two plain CSV files — once when it starts
with activity tracking on, and again each time a day is finalized
(at midnight rollover):

```
/share/animal_detector/exports/daily_summaries.csv   (one row per day per animal, all summary columns)
/share/animal_detector/exports/sessions.csv          (zone sessions still within the retention window)
```

They are overwritten with the current data each time, and open in
any spreadsheet.

**Database backup.** At the same moments, the add-on copies the
database itself to `/share/animal_detector/backups/`, named
`activity-YYYYMMDD-HHMMSS.db`. Only the **newest 7** copies are
kept; older ones are deleted automatically. To restore, stop the
add-on, copy the backup over `/share/animal_detector/activity.db`,
and start it again.

**Turning it off.** Set `activity_enabled: false` and restart the
add-on. Tracking stops, the daily totals stop updating, and presence
detection carries on exactly as before. The activity sensors remain
visible in Home Assistant showing their last state (or unavailable)
— delete them from the device page if you want them gone.

**Deleting the history.** With the add-on stopped, delete
`/share/animal_detector/activity.db` using the File editor, Samba, or
SSH. Restarting the add-on with activity tracking enabled starts a
fresh, empty database — which also means the 7-day baseline clock
starts again.

---

## 7. Troubleshooting

Start with the add-on **Log** tab, the same as for any other problem
with this add-on.

| Problem — what you see | Likely cause | What to check / do |
|---|---|---|
| **Totals look wrong** — basking minutes far too high or too low, visits counted when the animal only walked past, current zone rarely matches where the animal visibly is | The zones do not match your camera view. This is the cause in the large majority of cases: every total is derived from the two rectangles, and wrong rectangles give consistently wrong-looking numbers | Re-do Step 2.2 from a fresh snapshot of your actual camera. Check the centre-of-box rule: the rectangle must cover where the animal's *body centre* is when it uses the spot. Check you did not swap the coordinate order — zones are `[x1, y1, x2, y2]`, x from the left, y from the **top**. If visits are counted for walk-throughs, raise `basking_settle_seconds`. If one visit is being counted as several, raise `activity_gap_seconds` |
| **Everything is unknown** — current zone stuck on `unknown`, minute totals stay at zero, but presence seems to work | Detections are not reaching the tracker: camera fetches are failing, or the model is not detecting on this camera, so every gap runs past `activity_gap_seconds` and time is honestly recorded as unknown rather than guessed | 1. Check the log for repeated `camera fetch failed: …` lines and fix the camera in Home Assistant first (see the install guide's Troubleshooting). 2. Watch the presence sensor: if it is also mostly `off` with the animal in view, this is a detection problem, not an activity problem — save snapshots of the misses for labeling and a retrain. 3. Confirm `activity_enabled` is actually `true` and the add-on was restarted after changing it |
| **No baseline yet** — daily summaries appear, but no routine baseline attribute, and `activity_unusual` never fires | Not enough history. The baseline is published only after at least 7 days of daily summaries, and the unusual-pattern flag needs a full 14 days of baseline | Wait. Check the summaries are actually accumulating (Section 5) — if the device was off or the database was deleted, the clock restarted. There is no way to shortcut this honestly: a "usual routine" built from two days would flag normal days as unusual |
| `hiding_long` fires when the animal is visibly out of its hide | The animal has gone *unseen* for `hide_timeout_minutes` — unseen counts toward this event as well as time in the hide, by design, because the add-on cannot tell "hidden" from "not detected" | Check whether the presence sensor was detecting during that period. If detections were dropping out, fix detection (or raise `hide_timeout_minutes`). If the animal was sitting somewhere outside both zones and out of the model's confidence, that is a zones/model limit — see Section 1 |
| Camera status shows `stale`, or a `camera_stale` notification arrived | The camera (or its Home Assistant integration) is returning the same image again and again — a frozen stream. Activity totals for the stale period are recorded as unknown, not guessed | Open the camera in Home Assistant and check whether the picture actually changes. Restart the camera or its integration. A single still-looking scene is not enough to trigger this: the frame must be *byte-identical* for over 10 minutes |
| Camera status shows `offline` and failures today keeps climbing | Frame fetches are failing — the same failure the log reports as `camera fetch failed` | Fix the camera in Home Assistant first (install guide Troubleshooting). Presence is *not* being marked absent meanwhile; the add-on simply publishes nothing new |
| Activity sensors missing entirely, presence sensors fine | Activity tracking is off, or the add-on version predates the feature | Confirm `activity_enabled: true`, restart the add-on, and check the device page (Step 2.5). If the option does not exist on the Configuration tab, update the add-on first |

**If you get stuck, report these things** (in addition to the three
items in the install guide): the values of `basking_zone`,
`hide_zone`, and `feed_zone` from the Configuration tab, a snapshot
from your camera showing where the animal's basking spot and hide
actually are, and one day's totals next to what you observed that
day.
