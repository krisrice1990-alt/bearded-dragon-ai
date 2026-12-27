# Changelog

## 1.13.2 — Trainer dependency refresh and CI recovery

- Rebuild the Windows trainer with Ultralytics 8.4.250 and ONNX 1.24.0.
  ONNX Runtime remains pinned at 1.32.0.
- Update the ARMv7 PyYAML pin to 6.0.5 in both app variants and verify
  the new pin in the packaging tests.
- Add manual CI and CodeQL run controls alongside the automatic triggers.
- Refresh the README installation and Windows trainer download links.

## 1.13.1 — Security dependency updates

- Pillow 13.0.0 (fixes critical image-decoding flaws in 11.1.0),
  paho-mqtt 2.2.0, PyYAML 6.0.4 on armv7.
- Main build: numpy 2.5.5 and onnxruntime 1.32.0. The legacy-CPU
  build keeps numpy 1.26.4 and onnxruntime 1.17.3 on purpose, so
  x86_64 machines without AVX2 keep working.
- GitHub Actions workflows moved off the removed Node 20 runtime.

## 1.13.0 — Standalone Windows Learn for two cameras

- Pair a standalone Windows trainer from Settings. Choose the training device,
  model input sizes, and output folder on the PC.
- Capture and review secondary camera snapshots in Teach. Learn sends original
  images and labels separately for each camera.
- Install each completed model separately. The add-on verifies the checksum
  and tests inference before updating the selected model slot.

## 1.12.79 — The phone's Teach picture shows the AI's box

When the detector saves a frame it was unsure about, it now also saves the
box it was unsure about, in a small sidecar file beside the frame — the
frame itself is never drawn on, because it is training data. The copy of
the picture sent to the Dragon Learner phone app has that box drawn on it
in dashed amber, the same "maybe" box the panel's live view shows, so
"Is this Spike?" shows what the AI was looking at. Older frames without a
saved box are sent unchanged. No phone app update is needed for this.

## 1.12.78 — Safer custom models and a clearer phone teaching flow

Choosing a custom model now keeps that exact model and its matching label map
instead of being overwritten by the built-in model-version choice. A proposed
model is loaded and checked before its setting is saved, so an invalid model
cannot replace the running configuration. Kaggle remains the default training
route; an optional Local learning backend is available for a separately run
local trainer.

Teaching a detected dragon no longer files an unboxed positive answer. The
panel offers “box is good” or “adjust box”, freezes the current frame, and
saves a boxed lesson only after confirmation. Live settings also add a switch
to hide cage-object outlines while keeping the dragon detection box visible.
The phone Live view compresses the camera readout and detection pills so they
do not cover as much of the picture. The GPU add-on is unchanged.

## 1.12.77 — Progress section in the panel

The Teach tab gains a Progress section, mirroring the
phone app's Progress block — but every figure is this
app's own record, never the phone's: lessons filed (with
the split by answer and how many arrived from the phone
app), questions still waiting for answers, snapshots
waiting to teach, the current model, and the learning
state. Figures that only the phone can know (its own
sending queue) are not shown here, and the section says
so. It replaces the old Learning progress readout —
there is now exactly one progress section in the panel.
Display only — nothing about detection changes.

## 1.12.76 — Cage objects on Live, a Live-outlines switch, and dual-model checks

Two models can now watch the same picture. Alongside the home
model (your own photos and lessons, unchanged — Learn still
updates it alone), an optional second model slot takes an
internet-trained, dragon-only model file with its own path,
labelmap and SHA fingerprint, verified exactly like the home
model. Settings gains two switches — "Use my photos model"
(on by default) and "Use internet photos model" (off by
default; it cannot be turned on until an internet model file
is installed). With both on, every scan still is checked by
the home model first, then the internet model, on the same
frame; a solid find from either counts as detected, zone and
activity credit prefer the home model's box, and the Live
picture draws each model's own box labelled with its source
("· my photos" / "· internet"). With neither model
running, the Live tab says "No AI model is watching" and the
detector behaves exactly as it does with no model installed.
The switches gate inference only — they never delete a
model, a lesson, or any data.
Also in this version: the cage objects the detector watches
(the ones with baselines in Zones) now appear on the Live
picture too \u2014 a pale-blue outline with the object's name,
in a calmer style than the pet's box. An object whose last
check says it moved gets a dashed red outline and a
"\u00b7 moved" tag. The outlines show the same per-check state
the Zones cards show. A new Settings switch, "Show outlines
on Live" (on by default), turns the picture's outlines
\u2014 the pet's box and the objects' outlines together
\u2014 off or back on; detection itself is the same either way.

## 1.12.75 — Zones editor: stale warning cleared, interrupted drags abandoned; download card re-checks every 15 minutes

Two fixes. (1) In the Zones editor, the red "That rectangle is too small" warning used to stay on screen for the rest of the session once it had appeared — nothing ever cleared it, so it sat underneath correctly drawn zones contradicting them. Starting a new draw, or landing a good rectangle, now clears the old message; a fresh too-small drag still warns as before. An interrupted drag (a system gesture, a second finger, the editor rebuilding mid-drag) could also strand the editor in its dragging state — freezing the zones refresh and leaving a phantom rectangle painted; an interrupted drag is now abandoned cleanly, with nothing committed and no state changed. Most of the outline movement in the report that prompted this was the editor working as designed — every drag on the picture redraws the selected zone — and that behaviour is unchanged. (2) The Settings "Get the Dragon Learner app" card used to re-read the phone app's update feed only every 6 hours, so it could offer an old phone version for hours after a new one was released. It now re-checks every 15 minutes, and a failed check retries on the same 15-minute cadence while keeping the last known good version on the button. The GPU variant has both fixes; its version stays at 1.12.52.

## 1.12.74 — Zones editor: the picture stops flashing

In the Zones editor, every tap — picking a zone, switching between Rectangle and Outline, cancelling, even typing a mark's name — rebuilt the whole editor and downloaded the camera picture again from scratch. Until each new copy arrived, the picture area collapsed to a thin strip, so the snapshot and your drawn zones blinked in and out for the whole session (worst exactly while drawing). Now the editor recognises the picture it is already showing: rebuilds repaint the zones and lists but keep the very same loaded picture in place, and the picture only changes when it genuinely is a new one (for example when you pin a fresh frame with Update picture). Nothing about how zones save or how detection works has changed. The GPU variant has the same fix; its version stays at 1.12.52.

## 1.12.73 — Get the phone app from Settings

Settings now has a "Get the Dragon Learner app" card, between Notifications and System: one button downloads the Dragon Learner companion app for Android phones, straight from the project's releases. The button always offers the newest released version — the add-on reads the same update feed the phone app itself uses, and if that feed can't be reached it falls back to the current version pinned in the add-on — and the card says plainly which version the button will fetch. The detector works exactly the same without the phone app; the card carries no settings and changes nothing about how the detector runs. The GPU variant gains the same card in its Settings; its version stays at 1.12.52.

## 1.12.72 — Teach on demand: ask the detector for a picture from the phone

Until now the phone's Teach screen only worked when the detector had a question waiting. With a phone paired, Teach now has a request button: it asks the add-on for the camera's current picture, and the add-on answers with a fresh frame — at most 30 seconds old at the moment of the request — sent sealed, exactly like a teach question. The picture opens in the phone's outline view; draw the box and send, and the answer is filed as a lesson from the original frame, through the same path as any teach answer. If the camera can't provide a fresh picture (down, frozen, or the frame can't be prepared for the phone), the phone is told plainly that no picture is available — it never waits in silence and never receives an old picture dressed up as a new one. Only one requested picture waits at a time: asking again replaces the previous one. Requested pictures live only in the phone's Teach queue; the panel's own Teach queue is unchanged. Asking is rate-limited, asking twice with the same request is harmless, and the pairing token is checked before any frame is captured. The GPU variant does not have the phone teach features and is unchanged; its version stays at 1.12.52.

## 1.12.71 — Teach-to-phone wiring restored (it was silently off in 1.12.69 and 1.12.70)

A stacking error in 1.12.69 replaced the app's startup file with a copy from before the teach-to-phone feature, dropping the block that imports and starts the teach sync. The teach module itself shipped in both versions, but nothing ever started it: on installs running 1.12.69 or 1.12.70, teach questions were never published to the phone and phone answers were never received — the phone's Teach inbox simply stayed empty. Answering in the panel was never affected, and no lessons or questions were lost; questions asked on the add-on during that window are still waiting there and will reach the phone once this update is running. This version restores the exact original wiring and adds a test that pins it, so the loss cannot recur silently. Nothing else changed. The GPU variant never had the teach-to-phone feature and is unchanged; its version stays at 1.12.52.

## 1.12.70 — Empty Behaviour report hides itself, cage-object Remove is instant, logging controls gathered into Settings

Three panel fixes. (1) The Behaviour report — the Today-by-hour table, the Last-2-days rows and the Timeline — no longer renders at all when nothing has been recorded, on the Presence tab and in the full report; time the animal was not seen ("unknown") does not count as activity, and the report returns unchanged the moment anything real is recorded. The notes about zones that have not been drawn still show as before, and activity tracking being off is unchanged. (2) Removing a cage object now takes the card off the screen the moment Remove is tapped and only puts it back if the removal actually fails on the device, instead of sitting there waiting for a full status round trip. (3) The diagnostics and logging controls that lived in a hub on the Live tab are now one "Help & support" card at the end of Settings: a single "Copy support report" button (it runs all checks fresh, then copies the support bundle), a quiet link to download the same bundle as a file, a link to download the latest frame, and the camera-connection test. The Live hub and the jump buttons into it are gone; what the bundle contains and every address behind the buttons are unchanged. The GPU variant received the same changes; its version stays at 1.12.52.

## 1.12.69 — Presence no longer flickers on a single missed look

One missed scan used to flip the presence state straight to "absent" — seen live as Appeared 11:27:32, Disappeared 11:27:36 — and the panel events, snapshots and the Home Assistant presence sensor all chattered with it. Now presence still turns on the instant the animal is seen, but it only turns off once the animal has not been seen for 15 seconds, so one bad frame (or a few) changes nothing, while a real disappearance still shows within about 15 seconds. The panel keeps showing the honest "last seen" time throughout, so a held state is never hiding how long ago the animal was actually seen. Nothing else changed: detection itself is untouched, a failed or frozen camera still publishes nothing at all (never a fake "absent"), and there is no new setting — the 15 seconds is a fixed internal value, the same in both variants.

## 1.12.68 — Kaggle training uploads fixed, and a failed run no longer strands its lessons

Three fixes in the Learn cycle, all found from a real failed run. (1) Creating the training dataset on Kaggle now actually uploads the lesson folders: the create step ran without the folder-upload mode, so Kaggle skipped the train/valid/test folders and stored an almost-empty dataset. It now uploads them the same way dataset updates already did. (2) A dataset that exists but could not be downloaded is no longer mistaken for a missing one: after a failed download the app checks whether the dataset exists and says so plainly ("exists but could not be downloaded") instead of trying to create a second one over it — which also means a refused login is now reported as a download problem, not a missing dataset. A create step that Kaggle answers with an error message is caught too, even when it reports success. (3) If a run fails at the dataset step, its packaged lessons are handed back as "prepared" instead of being stranded: the lessons stay packaged, and tapping Start retrain retries the same lessons instead of finding "no new lessons to train on" while the lessons sit unused on the box. The GPU variant received the fixes that apply to it (it has no sign-in dataset check); its version stays at 1.12.52.

## 1.12.67 — Teach questions can now be answered on the phone (Dragon Learner)

The detector's "Is this your pet?" questions can now also be answered in the Dragon Learner phone app, not only in this panel. The add-on sends its newest uncertain pictures (at most 20) to the paired phone over the same paired, authenticated MQTT connection the app already uses for lessons, and the phone's answers — Yes, No, or a drawn box — file as lessons from the original camera frame, exactly as a panel answer does; an answer given in the panel withdraws the question from the phone, and the reverse. Each picture is sealed (encrypted) before it is published, under keys derived from the current pairing token: only the paired phone can open it, changing the pairing re-seals every waiting picture under the new token and makes answers from the old pairing worthless, and a picture whose rotation tag could misalign a drawn box is never sent (it stays answerable here). The panel's Teach behaviour is unchanged, detection is untouched, and nothing new listens for connections — the add-on still only connects out. This is the main variant only; the GPU variant is unchanged.

## 1.12.66 — "Latest frame" tag shrunk so it stops covering the picture

On the Live tab, the two small pills at the top of the picture — the camera name on the left and the frame pill on the right ("Latest frame", "Snapshots", or the LIVE wording) — are now about half their former height: tighter padding, tighter spacing, and text kept at the panel's 12px legibility floor instead of shrinking it. They stay pinned to the top of the picture exactly where they were, and they only changed where they already appear — no picture gained a tag it did not have, and no other view changed. Nothing else moves: the picture, the detection box, and every other page are untouched. The GPU variant received the same fix; its version stays at 1.12.52.

## 1.12.65 — Behaviour history tells the truth: restarts keep the day, undrawn zones named, manual feeding log removed

Three fixes in the Presence tab's Behaviour history. (1) Restarting the add-on (for example for an update) no longer wipes the day's activity: the day's totals were held in memory and written over the stored day on every scan, so a restart reset "today" to zero in the last-days list even though the numbers were still in the add-on's own database. The stored day is now loaded back when the add-on starts, so a restart is invisible in the totals. (2) The section now shows the numbers it already records: each hour and each day also lists "elsewhere" (seen, but not in a drawn zone) and "unknown" (not seen, or no usable scan), and the day list shows "rest" beside "active" — a still animal was previously invisible, because only basking / hide / feed and active were printed. A zone that has not been drawn no longer prints a misleading 0.0 either: the section names it once in words ("No Hide zone drawn — hide time is not tracked") and leaves its column out. The full report's Behaviour history section shows the same. (3) The manual feeding log is removed: the "Fed …" entry box, the Log feeding button and the manual entries list are gone from the Feeding section, because feeding records are the AI's job. The AI's side is unchanged — the Feed zone, feed minutes and the possible-feeding events with their Yes / No answers all stay exactly as they were. Nothing is deleted on existing installs: a feeding log recorded by an older version stays in the activity database file, simply no longer shown, and no setting changes. The GPU variant received the same fixes; its version stays at 1.12.52.

## 1.12.64 — Enlarged drawing picture: zone and cage outlines now sit on the picture

In the Zones and Cage objects drawing windows, tapping "Enlarge picture" made the picture full-screen — but the outlines stayed mapped to the whole screen while the picture itself is letterboxed (centred, with black bars) inside that screen. A zone outline therefore rendered up in the black bar at the wrong size — on a phone the Basking outline sat above the picture and about three times too tall — and drawing a new rectangle or outline in the enlarged view mapped taps against the screen instead of the picture too. The enlarged view now maps everything — saved zone outlines and their name labels, camera-moved proposal outlines, drawing drafts, cage-object rectangles and proposals, and the tap/drag positions themselves — onto the picture's real rectangle inside the screen. Nothing changes outside the enlarged view: where the picture fills its frame (every other state of these windows, and every other picture in the panel, including the live view and its detection box) the mapping is exactly as before. No setting, section or saved data changes. The GPU variant received the same fix; its version stays at 1.12.52.

## 1.12.63 — Detection label no longer clips at the frame edge; two settings pointers show a real arrow

Two small panel fixes. (1) The label on the detection box drawn over the camera picture ("your pet's name · 87%") is sized by its text and anchored to the box's left edge, so when the animal was near the right-hand side of the picture the end of the label ran past the picture's edge and was clipped away. The label now shifts left just enough to sit fully inside the picture — never past the left edge either — and is left exactly where it was when it already fits. The box itself, its colours and the label wording are unchanged. (2) Two pointer lines (under Behaviour history and above the Learn section) showed the raw characters "\u2192" instead of an arrow, because the page's text carried an escaped arrow the browser displays literally; they now show the real arrow, "Settings → AI toggles". Nothing else changes: no section, setting, button, field or route is added, removed or renamed, and detection, saving and the form token behave exactly as in 1.12.62. The GPU variant received the same fixes; its version stays at 1.12.52.

## 1.12.62 — Audio: silent-track hunt and honest diagnostics wording

Two fixes for the audio (handling-noise) listening in HTTP-JPEG mode. (1) The audio-only listener decoded only the stream's FIRST audio track. A feed can carry more than one audio track and the first is not always the microphone — a silent placeholder track can sit in front of the real one, in which case the app reported "silent" forever while the sound was on the next track. The listener now abandons a track that produces nothing but near-silence for a full minute (and has never produced anything louder) and tries the next track, up to track 4, then settles back on the first track and stops. A track that ever produces a non-silent window is kept for good, and a track that turns out not to exist falls back to the first track without being reported as a missing-track error. (2) The diagnostics audio check contradicted the panel: for the "silent" state (a track IS arriving, measuring near-silence) and for a no-track state with a recorded error, it fell through to "no audio has arrived yet". It now says what is actually happening — near-silence with the measured level for the silent state, and the recorded error for the no-track state; "still connecting" is kept for a stream that genuinely has not delivered anything yet. Audio remains loudness-only: samples are measured and discarded, nothing is recorded or stored. The GPU variant received the same fixes; its version stays at 1.12.52.

## 1.12.61 — Panel visual redesign: charcoal, sand and terracotta look

Visual redesign of the panel only — everything works exactly as before. The panel now wears a warm monitoring look: a dark charcoal base with warm sand text and borders, terracotta primary buttons and active tab, and restrained amber highlights (warm paper colours in the light scheme). Cards are larger with softer corners and subtle shadows; the live camera view is framed as the centrepiece; the tab bar carries small icons; section headings carry a small amber marker. The typeface is Inter, included inside the page itself (a subset, SIL Open Font License 1.1) — the panel makes no external requests and stays fully self-contained. Zone colours are warmed to match: the Hide zone is now a dusty blue-grey and custom marks use a warm palette instead of neon; the Basking amber and Feed green are unchanged, and the detection box colours (mint = detected, amber dashed = maybe) are unchanged. No section, setting, button, field or route is added, removed or renamed; saving, the form token, camera sources, detection and training behave exactly as in 1.12.60. The GPU variant received the same redesign; its version stays at 1.12.52.

## 1.12.60 — Zones drawing window fix: picture that would not load, outline controls in the wrong mode

Two faults in the Zones section's drawing window, both fixed. (1) The outline drawing controls — Finish outline, Undo point, Cancel drawing and the outline help line — were on show even when Rectangle was the chosen draw mode and no outline was being drawn; they now appear only while an outline is actually being drawn in Outline mode. (2) The frozen picture for drawing could fail to load once (for example when its picture request was answered at a moment no frame was available) and then stayed broken — a thin strip with the picture's alt text and no picture — for as long as the page stayed open, because the section's regular refresh never retries a picture that has not loaded. The section now retries the picture on its refresh while it has never loaded, without disturbing a drawing in progress; a picture that has loaded is still a still and is never refreshed on its own. No zones, marks or settings change: saved zones load and save exactly as before. The GPU variant received the same fix; its version stays at 1.12.52.

## 1.12.59 — Phone lessons from the Dragon Learner app

Settings gains a "Connect Dragon Learner" group. The Dragon Learner phone app (version 0.2.0 or newer) does one thing: you take a photo of your pet with your phone, outline the animal, and send it. Tapping the group's Connect button on the phone opens the app already paired — no addresses or passwords to type; the same pairing is also shown as a QR code for a phone scanning a computer screen, and as a copyable link. Pairing uses a per-install pairing token (stored in the add-on's own data, resettable from the section) on top of the existing authenticated MQTT connection; no new ports are opened. Photos sent from the phone are filed into the same learning as lessons taught in this panel — they count toward the Learn trigger and are merged into training the same way. The add-on confirms each photo only once it is actually filed, so the app never marks a photo delivered before it is. This feature needs the Dragon Learner app 0.2.0 or newer; the GPU variant does not include it in this version.

## 1.12.58 — Motion on/off switch in Settings

Settings gains a Motion group with a "Motion detection" switch (new option motion_enabled, on by default, so existing installs behave exactly as before). The switch controls only the backup detector that runs when the AI model can't load; the AI's own picture checks are never affected by it, and the hint under the switch says exactly that. With the switch off, a model that can't load no longer falls back to motion: detection shows as unavailable ("AI unavailable — motion is off"), nothing is published rather than a fake absence, and activity time counts as unknown. Panel status, check-now, diagnostics and the full report name the new state instead of calling it motion-only. The activity tracker's active/rest split is unchanged — it is measured from the AI's detection boxes, not from pixel motion, so the switch does not touch it.

## 1.12.57 — Live detection box names your pet on the live view

The detection box drawn over the Live tab's camera picture (and the Teach live card) now labels the animal with the name from the pet_name setting when one is set, together with the detection's real confidence percentage; the dashed "maybe" box carries the same name, and a blank pet_name keeps the class label. The label flips inside the box when the box sits near the top of the frame, so the name is never clipped by the picture's edge. Through a brief live-stream stall, a stream picture that stays on screen keeps its box and its "from the check" caption instead of dropping them.

## 1.12.56 — Fresh-defaulted scrub: no owner information ships with the add-on

Personal-information scrub of both add-on variants. A new pet_name option (blank by default) replaces the hard-coded pet name in panel copy and messages: the panel and notifications use the name the installer enters, or a generic phrase when it is blank. Comments, docstrings, tests and fixtures no longer carry any person's name, household camera or room names, private LAN addresses, or account usernames — fixtures use generic example values (documentation-range addresses, example hosts). This changelog is condensed to one factual line per version. The GPU variant received the same scrub; its version stays at 1.12.52 (see the note at its 1.12.52 entry). Fresh installs are fully generic; anything an installer enters is saved on their own Home Assistant only.

## 1.12.55 — Loose-ends sweep: shipped defaults scrubbed, stale wording corrected

## 1.12.54 — Dataset bootstrap in the app: no PC seeding or migration steps

## 1.12.53 — Kaggle nightly Learn, fully automatic: Auto-promote wired up, nightly runner, dated morning record

## 1.12.52 — Scan-failed ProgrammingError fix: check-now no longer dies on the activity database

## 1.12.51 — Audio bar fix: bar/graph that actually moves, in silent too

## 1.12.50 — Audio round 2: near-silent floor, unrounded RMS, verifiable audio

## 1.12.49 — Teach both-ways: AI asks you AND you tell it

## 1.12.48 — Live failure fix: check-now reason, audio silent, labelmap + v3 pin

## 1.12.47 — Check-now + Add-on CPU tile (Main + Zones, one effort)

## 1.12.46 — Zones: how many objects are in each zone

## 1.12.45 — Zones: no alerts for cage objects, AI learns where stuff is

## 1.12.44 — Zones: Update picture actually changes + persists + AI reference, object-move auto on Re-baseline, no false new place

## 1.12.43 — CPU logger in the add-on log (main-chat scope)

## 1.12.42 — Zones: Save-zones token retry, new-picture knowing, camera-shift scale/reshaping, object-move Phase 2, enlarged Back bar

## 1.12.41 — Combined Zones update: camera-shift auto-move, Zones simplification, full-size drawing, Zones lamp cleanup

## 1.12.40 — Hub paragraph shortened, cage drag stale message, Zones drawer Update picture

## 1.12.39 — Live noise bar in Audio & handling only

## 1.12.38 — Teach + Learn, simplified: one Send button, the rest in Advanced

## 1.12.37 — Cage Update picture actually changes + RTSP audio for the AI in JPEG and live

## 1.12.36 — Zones: manual "Update picture" after moving the camera

## 1.12.35 — Teach cage objects, same way as the animal

## 1.12.34 — Diagnostics & downloads: ONE section, plus the four missing tools

## 1.12.33 — Cage objects: picture no longer flashes in/out

## 1.12.32 — Diagnostics & downloads hub (one place for all reports)

## 1.12.31 — Zones: cage save actually recovers (Ingress absolute-path fix)

## 1.12.30 — Zones: on-demand object suggester (YOLOX-Nano, bowl only)

## 1.12.29 — Zones: cage objects (baseline memory, no object AI yet)

## 1.12.28 — AI toggle switches in one Settings card (switches only)

## 1.12.27 — Dragon-only: heating_lamp removed from detection, MQTT and panel

## 1.12.26 — Heating-lamp presence card removed (panel only)

## 1.12.25 — Learn cycle actually works + Learn bug report

## 1.12.24 — Teach live card in HTTP-JPEG mode

## 1.12.23 — HTTP-JPEG transient tolerance (go2rtc 500s no longer flip the source)

## 1.12.22 — Activity tracking ON/OFF toggle in the Presence tab

## 1.12.21 — Live AI ask in Teach (no standalone draw button)

## 1.12.20 — Learning ON/OFF toggle in the Learn section

## 1.12.19 — Snapshots off the front page; taught snapshots leave the Teach queue

## 1.12.18 — HTTP-JPEG camera source (go2rtc frame.jpeg)

## 1.12.17 (2026-10-25) — Teach live card rescue + frozen/slow live fix

## 1.12.16 (2026-10-25) — live feed stays live

## 1.12.15 (2026-10-25) — audit fixes: blank-camera MQTT, README rename/docs, watchdog wording

## 1.12.13 (UNRELEASED — live stays live, snaps stay separate)

## 1.12.12 (UNRELEASED — fixes the proven hero recovery bug)

## 1.12.10 (2026-10-25) — Learn on its own (rebased onto 1.12.9)

## 1.12.9

## 1.12.8 (2026-10-25)

## 1.12.7

## 1.12.6 (2026-10-25)

## 1.12.5 (2026-10-25)

## 1.12.4 (2026-10-25)

## 1.12.3 (2026-10-25)

## 1.12.2 (2026-10-25)

## 1.12.1 (2026-10-25)

## 1.12.0 (2026-10-25)

## 1.11.0 (2026-10-25)

## 1.10.4 (2026-10-25)

## 1.10.3 (2026-10-25)

## 1.10.2 (2026-10-25)

## 1.10.1 (2026-10-25)

## 1.10.0 (2026-10-25)

## 1.9.10 (2026-10-24)

## 1.9.9 (2026-10-24)

## 1.9.8 (2026-10-24)

## 1.9.7 (2026-10-24)

## 1.9.6 (2026-10-24)

## 1.9.5 (2026-10-24)

## 1.9.4 (2026-10-24)

## 1.9.3 (2026-10-24)

## 1.9.2 (2026-10-24)

## 1.9.1 (2026-10-24)

## 1.9.0 (2026-10-24)

## 1.8.0 (2026-10-24)

## 1.7.1 (2026-10-24)

## 1.7.0 (2026-10-24)

## 1.6.0 (2026-10-24)

## 1.5.4 (2026-10-24)

## 1.5.3 (2026-10-24)

## 1.5.2 (2026-10-24)

## 1.5.1 (2026-10-24)

## 1.5.0 (2026-10-24)

## 1.4.1

## 1.4.0

## 1.3.0

## 1.2.0

## 1.1.5

## 1.1.4

## 1.1.3

## 1.1.2

## 1.1.1

## 1.1.0

## 1.0.0
