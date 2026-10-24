# Changelog

## 1.1.5

- Clearer MQTT startup failure: if the broker is configured but
  cannot be reached, the add-on now logs a plain
  `MQTT unavailable: cannot reach MQTT broker at <host>:<port>`
  error and stops — the same clean exit as a missing broker —
  instead of writing a crash report for an expected failure.
- Install guide corrected: the model setup steps now download the
  released model file (`bearded_dragon.onnx` from the project's
  GitHub release) instead of pointing at a local training folder,
  so an install done purely from GitHub has everything it needs.

## 1.1.4

- Older Intel PCs now work: Home Assistant builds the add-on on your
  own machine, so the build checks the CPU — an x86_64 processor
  without AVX2 (older Intel, e.g. pre-Haswell) automatically gets a
  compatible set of runtime libraries (onnxruntime 1.17.3 / numpy
  1.26.4) instead of the current ones, whose binaries cannot run on
  those CPUs. Machines with AVX2 and ARM machines are unchanged.

## 1.1.3

- Crash logs: a fatal crash now writes a timestamped report to
  `/share/animal_detector/logs/` before the add-on exits (newest 20
  kept). The Supervisor watchdog is enabled, so the add-on restarts
  by itself; on the next start the crash is surfaced in the log and,
  if a `notify_service` is set with the new `crash` notify event,
  sent as a Home Assistant notification (phone app, email — whatever
  notify service you point it at).

## 1.1.2

- `scan_interval` range widened: pick anything from 2 seconds to
  1 hour (3600 seconds). Default stays 10 seconds.

## 1.1.1

- `scan_interval` default back to 10 seconds (owner's choice). The
  2–300 second range stays, so near-live checks are still one setting
  away; publish-on-change, heartbeat and event snapshots from 1.1.0
  are unchanged.

## 1.1.0

- Near-live by default: `scan_interval` default is now 3 seconds
  (was 10), and the allowed range widened to 2–300 seconds.
- Presence is published on change, with a retained-state heartbeat
  refresh about once a minute — near-live scanning without flooding
  MQTT or Home Assistant's history.
- Snapshots: on every presence change the frame is saved as a photo
  to `/share/animal_detector/snapshots/` (newest 200 kept;
  `snapshot_on_event` / `max_snapshots` options — they existed in the
  options and are now wired in).

## 1.0.0

- Initial release: train-your-own animal detection for Home Assistant
  (full-frame detection via camera_proxy, MQTT discovery presence +
  last-seen sensors, outbound-only, detection only).
