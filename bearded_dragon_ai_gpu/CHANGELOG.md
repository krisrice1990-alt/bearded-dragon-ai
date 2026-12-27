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

## 1.12.77 — Progress section in the panel (GPU variant, version unchanged)

The Teach tab gains the same Progress section as the CPU
variant's 1.12.77: the phone app's Progress block mirrored
from this app's own records — lessons filed with their
answer split and phone-app share, questions waiting for
answers, snapshots waiting to teach, the current model
and the learning state, replacing the old Learning
progress readout — exactly one progress section, as in
the CPU variant. The GPU variant's own version
stays 1.12.52; only its contents change.

## 1.12.76 — Cage objects on Live, a Live-outlines switch, and dual-model checks (GPU variant, version unchanged)

Everything in the CPU variant's 1.12.76 entry applies here:
the cage-object outlines on the Live picture with their
moved treatment, the "Show outlines on Live" switch, and
the dual-model checks — an optional internet-trained,
dragon-only second model slot (own path/labelmap/SHA,
verified like the home model), the "Use my photos model"
and "Use internet photos model" switches, same-still
sequential checks with a union verdict and home-preferred
zone credit, and per-model source-labelled boxes on Live.
The GPU variant's own version stays 1.12.52; only its
contents change.
## 1.12.75 — Zones warning + interrupted-drag fix, download card re-checks every 15 minutes (GPU variant, version unchanged)

The main variant's 1.12.75 clears the Zones editor's stale "too small" warning when a new draw starts or a good rectangle lands, abandons an interrupted drag cleanly instead of stranding the editor mid-drag, and makes the Settings phone-app download card re-check the update feed every 15 minutes instead of every 6 hours. Both fixes are in this variant too; its version deliberately stays at 1.12.52, so nobody wonders why its version did not move with this entry.

## 1.12.74 — Zones editor steady picture (GPU variant, version unchanged)

The main variant's 1.12.74 stops the Zones editor picture flashing in and out while drawing — every editor tap used to rebuild the section and download the picture again. The same fix is in this variant; its version deliberately stays at 1.12.52, so nobody wonders why its version did not move with this entry.

## 1.12.73 — Get the phone app from Settings (GPU variant, version unchanged)

The 1.12.73 Settings download card for the companion phone app is in this variant too — same card, same button, between Notifications and System. This variant's version deliberately stays at 1.12.52, so nobody wonders why its version did not move with this entry.

## 1.12.72 — Teach on demand (GPU variant, version unchanged)

The main variant's 1.12.72 lets a paired phone ask the detector for the camera's current picture and outline it as a teach lesson. This variant does not have the phone teach features and is unchanged, but its version deliberately stays at 1.12.52, so nobody wonders why its version did not move with this entry.

## 1.12.71 — Teach-to-phone wiring restored (GPU variant, version unchanged)

The main variant's 1.12.71 restores the teach-to-phone startup wiring that a stacking error dropped in 1.12.69. This variant never had that feature and is unchanged, but its version deliberately stays at 1.12.52, so nobody wonders why its version did not move with this entry.

## 1.12.70 — Panel fixes (GPU variant, version unchanged)

This variant received the same three panel fixes as the main variant's 1.12.70 (the Behaviour report hides itself when empty, cage-object Remove responds instantly, and the diagnostics/logging controls are gathered into one Help & support card in Settings), but its version deliberately stays at 1.12.52, so nobody wonders why its version did not move with this entry.

## 1.12.69 — Presence hold (GPU variant, version unchanged)

This variant received the same presence-hold change as the main variant's 1.12.69 (presence turns off only after 15 seconds without a sighting, so one missed scan no longer flickers the state), but its version deliberately stays at 1.12.52, so nobody wonders why its version did not move with this entry.

## 1.12.68 — Kaggle upload fix (GPU variant, version unchanged)

This variant received the parts of the main variant's 1.12.68 Kaggle fixes that exist in its code (the dataset-step failure now hands the packaged lessons back as "prepared" so a retry uses the same lessons instead of stranding them; this variant has no sign-in dataset bootstrap, so the create/upload and exists-but-not-downloaded fixes are main-variant only), but its version deliberately stays at 1.12.52, so nobody wonders why its version did not move with this entry.

## 1.12.67 — Teach-to-phone (GPU variant, version unchanged)

The main variant's 1.12.67 (Teach questions answered from the Dragon Learner phone app, with the pictures sealed under the pairing token) does not apply to this variant — it has no phone connection — so this variant is unchanged and its version deliberately stays at 1.12.52, so nobody wonders why its version did not move with this entry.

## 1.12.66 — "Latest frame" tag shrink (GPU variant, version unchanged)

This variant received the same fix as the main variant's 1.12.66 (the two pills at the top of the Live picture — camera name and the frame/mode pill — are about half their former height via tighter padding and spacing, with text kept at the panel's 12px legibility floor; they stay pinned to the top of the picture, changed only where they already appeared, and nothing else in any view changed), but its version deliberately stays at 1.12.52, so nobody wonders why its version did not move with this entry.

## 1.12.65 — Behaviour history honesty and manual feeding log removal (GPU variant, version unchanged)

This variant received the same fixes as the main variant's 1.12.65 (the day's activity totals are loaded back at startup so a restart no longer zeroes "today" in the last-days list; Behaviour history and the full report now show elsewhere / unknown and rest beside active, and name a zone that was never drawn in words instead of printing 0.0 for it; and the manual feeding log — the entry box, the Log feeding button and the manual entries list — is removed, while the AI's possible-feeding events, the Feed zone and feed minutes stay exactly as they were; existing databases keep their old log table in the file, unused, with nothing deleted), but its version deliberately stays at 1.12.52, so nobody wonders why its version did not move with this entry.

## 1.12.64 — Enlarged drawing picture outlines (GPU variant, version unchanged)

This variant received the same enlarged-view fix as the main variant's 1.12.64 (in the Zones and Cage objects drawing windows, the enlarged full-screen picture's outlines, labels, drafts and drawing taps are now mapped onto the picture's real rectangle instead of the whole screen, so they no longer render up in the black letterbox bars at the wrong size; nothing changes outside the enlarged view), but its version deliberately stays at 1.12.52, so nobody wonders why its version did not move with this entry.

## 1.12.63 — Detection label clipping and arrow wording (GPU variant, version unchanged)

This variant received the same two panel fixes as the main variant's 1.12.63 (the detection box's label now shifts left to stay fully inside the picture when the animal is near the right-hand edge, instead of being clipped; and two pointer lines that showed the raw characters "\u2192" now show a real arrow), but its version deliberately stays at 1.12.52, so nobody wonders why its version did not move with this entry.

## 1.12.62 — Audio silent-track hunt and diagnostics wording (GPU variant, version unchanged)

This variant received the same audio fixes as the main variant's 1.12.62 (the audio-only RTSP listener no longer decodes only the stream's first audio track forever: a track that produces nothing but near-silence for a full minute is abandoned for the next track, up to track 4, then it settles back on the first; and the diagnostics audio check no longer says "no audio has arrived yet" for states where a track is arriving but silent, or where a no-track error was recorded), but its version deliberately stays at 1.12.52, so nobody wonders why its version did not move with this entry.

## 1.12.61 — Panel visual redesign (GPU variant, version unchanged)

This variant received the same panel visual redesign as the main variant's 1.12.61 (dark charcoal base with warm sand and terracotta accents and restrained amber highlights, larger softly-rounded cards, icons on the tab bar, the Inter typeface included inside the page with no external requests, warmed zone colours; detection box colours unchanged; no section, setting, button, field or route added, removed or renamed), but its version deliberately stays at 1.12.52, so nobody wonders why its version did not move with this entry.

## 1.12.60 — Zones drawing window fix (GPU variant, version unchanged)

This variant received the same Zones drawing-window fix as the main variant's 1.12.60 (the outline controls — Finish outline, Undo point, Cancel drawing and the outline help line — now appear only while an outline is actually being drawn in Outline mode, not in Rectangle mode; and a drawing picture that failed to load is retried on the section's refresh while it has never loaded, instead of staying broken for the whole session, without disturbing a drawing in progress), but its version deliberately stays at 1.12.52, so nobody wonders why its version did not move with this entry.

## 1.12.59 — Phone lessons from the Dragon Learner app (main variant only, GPU version unchanged)

The main variant's 1.12.59 adds phone lessons from the Dragon Learner app (a "Connect Dragon Learner" group in Settings, pairing over the existing MQTT connection, phone photos filed into the same learning as panel lessons). This feature is not included in the GPU variant in this version, and this variant's version deliberately stays at 1.12.52, so nobody wonders why its version did not move with this entry.

## 1.12.58 — Motion on/off switch in Settings (GPU variant, version unchanged)

This variant received the same motion_enabled switch as the main variant's 1.12.58 (new Motion group in Settings, on by default; off removes the motion fallback so an unloadable model is an honest unavailable state that publishes nothing, with the third-state wording across panel, diagnostics and report), but its version deliberately stays at 1.12.52, so nobody wonders why its version did not move with this entry.

## 1.12.57 — Live detection box names your pet on the live view (GPU variant, version unchanged)

This variant received the same live-box change as the main variant's 1.12.57 (pet_name label with real confidence on the detection box and the "maybe" box, label flip near the frame top, box and caption kept through a brief stream stall), plus the same detector hardening the main variant received in 1.12.54 (a corrupt or unloadable model file now degrades to the motion fallback with the reason recorded, instead of raising the runtime's raw load error), but its version deliberately stays at 1.12.52, so nobody wonders why its version did not move with this entry.

## 1.12.56 — Fresh-defaulted scrub: no owner information ships with the add-on (GPU variant scrubbed, version unchanged)

This variant received the same personal-information scrub as the main variant's 1.12.56 (pet_name option blank by default, generic fixtures and comments, condensed changelog), but its version deliberately stays at 1.12.52, so nobody wonders why its version did not move with this entry.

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

## 1.12.16 (2026-10-25)

## 1.12.15 (2026-10-25) — same audit fixes as CPU 1.12.15, GPU runtime intact

## 1.12.14 (2026-10-25) — GPU build only (rebased onto 1.12.13)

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
