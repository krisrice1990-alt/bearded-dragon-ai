# Tilt sweep — camera moves up/down at the normal spot (Kris's decision, 2026-10-24 ~15:11 NDT)

Kris's words: "No move it up and down in the normol spot." After two
clarifications (he first declined PTZ at ~11:11, then chose a one-time
re-aim at ~15:10, then corrected to this): the camera stays at its
normal spot, but the detector tilts it DOWN to check the low area the
dragon favours, then back UP to the normal view — on a cycle, so the
AI sees both. Not roaming the cage; two positions, one axis.

## What this changes (stated plainly)

- The detector gets its FIRST control action ever: moving the camera.
  Scope is camera movement ONLY — the standing rule otherwise holds
  (never heating/lighting/switches; HA automations still do switching).
- `ha_api.py`'s guard (refuse every service domain except `notify`)
  must gain a narrow exception: ONE configured PTZ service for ONE
  configured camera entity. Everything else stays refused.
- Zones become PER-POSITION: the basking/hide/feed boxes drawn for the
  normal view are meaningless in the down view. Each position gets its
  own zone set (calibrator used twice, once per position) or activity
  tracking stays normal-view-only. Presence is position-agnostic
  (seen in either view = present).

## Behaviour

1. Cycle: scan at NORMAL → tilt DOWN → settle (~2 s, motion blur) →
   scan → tilt back UP → settle → repeat. Sweep interval option
   (default: every scan cycle alternates position; configurable to
   every-N-cycles if wear/noise is a concern).
2. Presence: dragon seen in either position counts as present;
   absence grace (10–15 min conservative) spans both positions.
3. Failure honesty: if a move fails or times out, log it, stay in
   whatever position actually answers snapshots, keep detecting, and
   surface a camera-health warning — never silently pretend both views
   are being checked. If the camera ends DOWN, the next cycle tries to
   return it UP first.
4. Frozen-frame / camera-health checks must tolerate the view changing
   between positions (compare like-with-like: per position).

## Mechanism (decided at build time by what his HA actually has)

Which integration provides `camera.terrarium` is NOT on record yet —
this decides the move command:
- If ONVIF: `onvif.ptz` service (move/preset) via HA API.
- If the Tapo custom integration: its PTZ service/buttons.
- Fallback if neither exposes PTZ to HA: stop and report — the add-on
  does not talk to the camera directly (no new doors, credentials stay
  out of the add-on; it already reaches the camera only via HA).

Positions are stored PRESETS where the integration offers them
(Kris saves "Normal" and "Down" viewpoints in the Tapo app — the +
slots in his video); otherwise relative tilt moves with a configured
step. Presets are strongly preferred (repeatable framing = zones and
training photos stay valid).

## Presentation — it ships as SETTINGS (Kris, 2026-10-24 ~15:13: "Make it an setting")

The sweep is a user-facing setting in the add-on's configuration, not
hidden internal defaults: it appears in the Settings form (with a
plain-English translation label + a Settings Guide entry, same style
as the safe-settings package) and stays OFF until the user turns it
on. Turning it on is what activates the behaviour in "Behaviour"
above; the options below are exactly what the form shows.

## Config (new options, defaults keep today's behaviour)

- `ptz_sweep_enabled: false` (default OFF — nothing moves until set up)
- `ptz_service:` (e.g. `onvif.ptz`) + `ptz_entity:` (the camera entity)
- `ptz_up_preset:` / `ptz_down_preset:` (names as saved in Tapo/HA)
- `ptz_settle_seconds: 2`, `ptz_every_n_cycles: 1`

## Sequencing (why this isn't coded this minute)

1. The add-on was only just made installable today (store fix +
   blockers, main now c7b04bf); the first live install on Kris's HA
   hasn't happened yet. PTZ can only be verified against the real
   camera + real HA — building it blind, before install, repeats the
   guesswork mistakes.
2. The Project Updates chat has a verified safe-settings package
   (v1.5.0) waiting on Kris's posting OK, editing the same config
   files. The sweep's config options land AFTER that posts, in one
   coordinated change, not as two chats colliding in one tree.
3. At install time: identify the camera's HA integration → pick the
   mechanism above → Kris saves the two presets in the Tapo app →
   build + test the sweep against the live camera.

## Learning App impact

None for the build itself. Later nicety: tag captures with which
position they came from (up/down) so training photos group by view;
label/outline flow unchanged.

## Status

Spec written 2026-10-24 (Learning App chat). NOT built. Next action
triggers: (a) add-on installed on Kris's HA, (b) camera integration
identified, (c) safe-settings package posted (or Kris says fold it in).
