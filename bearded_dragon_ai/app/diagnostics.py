"""Health diagnostics + quiet hours + alert dedup (v1.10.0).

Three small, pure helpers the worker and the panel share:

- :func:`in_quiet_hours`: are notifications quiet right now?
  ``quiet_hours_start`` / ``quiet_hours_end`` are "HH:MM" strings
  (blank = no quiet hours). An overnight window (22:00-07:00)
  works: start > end means "from start, through midnight, to end".
  A malformed value is never guessed about — it is treated as
  "not quiet" and the diagnostics check says so.
- :class:`AlertDedup`: the once-per-bout pattern the camera code
  already used, generalised. ``should_send(key, now, cooldown_s)``
  is True the first time a key fires and False while the same key
  keeps firing inside its cooldown; ``clear(key)`` re-arms it
  when the condition ends, so the next bout notifies again.
  Repeated alerts for the same event are suppressed, a new bout
  is not.
- :func:`run_checks`: the "Run all checks" diagnostics. It takes
  a plain state dict (no I/O, no network — the caller supplies
  the facts it already knows) and returns a list of checks, each
  ``{id, label, status, detail}`` where status is "ok", "warn"
  or "fail" and detail is plain words saying what is wrong and
  why, never just a code. The panel renders these, GET
  /api/diagnostics returns them as JSON, and the full report
  prints them.
"""
from __future__ import annotations

import time
from datetime import datetime


def _parse_hhmm(value) -> tuple[int, int] | None:
    """Parse "HH:MM" to (hour, minute), or None when not parseable."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    parts = text.split(":")
    if len(parts) != 2:
        return None
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour, minute


def in_quiet_hours(now: datetime, start, end) -> bool:
    """True when `now` falls inside the quiet-hours window."""
    s = _parse_hhmm(start)
    e = _parse_hhmm(end)
    if s is None or e is None:
        return False
    if s == e:
        return False  # a zero-length window quiets nothing
    minutes = now.hour * 60 + now.minute
    start_m = s[0] * 60 + s[1]
    end_m = e[0] * 60 + e[1]
    if start_m < end_m:
        return start_m <= minutes < end_m
    # Overnight: quiet from start through midnight to end.
    return minutes >= start_m or minutes < end_m


def quiet_hours_valid(start, end) -> tuple[bool, str | None]:
    """Validate a quiet-hours pair. Returns (ok, error-or-None)."""
    s_raw = "" if start is None else str(start).strip()
    e_raw = "" if end is None else str(end).strip()
    if not s_raw and not e_raw:
        return True, None
    if bool(s_raw) != bool(e_raw):
        return False, "quiet hours need both a start and an end (or neither)"
    if _parse_hhmm(s_raw) is None or _parse_hhmm(e_raw) is None:
        return False, "quiet hours must be HH:MM (24-hour), e.g. 22:00"
    return True, None


class AlertDedup:
    """Suppress repeats of the same alert inside a cooldown."""

    def __init__(self, cooldown_s: float = 3600.0, clock=None):
        self.cooldown_s = float(cooldown_s)
        self._clock = clock or time.monotonic
        self._last: dict[str, float] = {}

    def should_send(self, key: str, now: float | None = None) -> bool:
        moment = self._clock() if now is None else float(now)
        last = self._last.get(key)
        if last is not None and (moment - last) < self.cooldown_s:
            return False
        self._last[key] = moment
        return True

    def clear(self, key: str) -> None:
        self._last.pop(key, None)


def _check(check_id, label, status, detail) -> dict:
    return {"id": check_id, "label": label, "status": status,
            "detail": detail}


def run_checks(state: dict) -> list[dict]:
    """One readable diagnostics run from already-known facts.

    ``state`` keys (all optional; a missing fact is reported as
    "unknown", never invented):
    frigate_url, frigate_camera, frigate_reachable (bool/None),
    frigate_error, camera_source ("frigate" or "frigate_or_ha"),
    frame_source, frame_at (ISO), stale (bool),
    camera_ok (bool/None), camera_error, model_loaded (bool),
    model_path, model_sha_matches (bool/None), last_detection_at,
    mqtt_connected (bool/None), storage_free_mb, storage_path,
    activity_enabled, activity_db_ok (bool/None).
    """
    checks: list[dict] = []
    state = dict(state or {})
    # Camera source mode (v1.10.2): in "frigate_or_ha" mode a
    # missing or unreachable Frigate is a warning, not a
    # failure — detection keeps running on the Home Assistant
    # camera. In "frigate" mode it is a failure, as before.
    ha_mode = str(state.get("camera_source") or "frigate").strip().lower() \
        == "frigate_or_ha"

    # Frigate.
    frigate_url = str(state.get("frigate_url") or "").strip()
    frigate_camera = str(state.get("frigate_camera") or "").strip()
    reachable = state.get("frigate_reachable")
    if not frigate_url and not frigate_camera:
        if ha_mode:
            checks.append(_check(
                "frigate", "Frigate reachable", "warn",
                "No Frigate URL or camera is configured — "
                "detection is using the Home Assistant camera "
                "instead (camera_source is frigate_or_ha). "
                "Frigate is still tried first when it appears, "
                "so set frigate_url / frigate_camera or let "
                "auto-detect find Frigate."))
        else:
            checks.append(_check(
                "frigate", "Frigate reachable", "warn",
                "No Frigate URL or camera is configured, so Frigate is "
                "not in use and detection is waiting for Frigate — "
                "Frigate is the only detection source, there is no "
                "fallback. Set frigate_url / frigate_camera or let "
                "auto-detect find Frigate."))
    elif reachable is True:
        checks.append(_check(
            "frigate", "Frigate reachable", "ok",
            f"Frigate answered at {frigate_url or '(auto-detected)'}"
            + (f" for camera {frigate_camera}." if frigate_camera
               else ".")))
    elif reachable is False:
        if ha_mode:
            checks.append(_check(
                "frigate", "Frigate reachable", "warn",
                "Frigate did not answer at "
                f"{frigate_url or '(auto-detected URL)'}"
                + (f" for camera {frigate_camera}"
                   if frigate_camera else "")
                + ". " + str(state.get("frigate_error") or
                             "Check that Frigate is running and the "
                             "URL is right.")
                + " Detection is using the Home Assistant camera "
                "instead — Frigate is still tried first on every "
                "cycle, so it takes over again when it answers."))
        else:
            checks.append(_check(
                "frigate", "Frigate reachable", "fail",
                "Frigate did not answer at "
                f"{frigate_url or '(auto-detected URL)'}"
                + (f" for camera {frigate_camera}" if frigate_camera else "")
                + ". " + str(state.get("frigate_error") or
                             "Check that Frigate is running and the URL is right.")
                + " Detection is paused until Frigate answers again — "
                "there is no other frame source."))
    else:
        checks.append(_check(
            "frigate", "Frigate reachable", "warn",
            "Frigate has not been checked yet in this run."))

    # Frames fresh?
    frame_at = state.get("frame_at")
    stale = bool(state.get("stale"))
    camera_ok = state.get("camera_ok")
    if camera_ok is False:
        checks.append(_check(
            "frames", "Frames fresh", "fail",
            "The camera is offline. "
            + str(state.get("camera_error") or
                  "No error detail was recorded.")
            + " No new frames are coming in."))
    elif stale:
        checks.append(_check(
            "frames", "Frames fresh", "fail",
            "The latest frame is stale — the camera has returned "
            "the identical picture for a long time, so it is "
            "probably frozen, not a still animal. Activity time "
            "in this period counts as unknown."))
    elif frame_at:
        source = str(state.get("frame_source") or "unknown source")
        checks.append(_check(
            "frames", "Frames fresh", "ok",
            f"Latest frame at {frame_at} from {source}."))
    else:
        checks.append(_check(
            "frames", "Frames fresh", "warn",
            "No frame has arrived yet in this run."))

    # Model.
    if state.get("model_loaded") is True:
        if state.get("model_sha_matches") is True:
            checks.append(_check(
                "model", "AI model loaded", "ok",
                "Model loaded and its SHA-256 matches the pinned "
                "download"
                + (f" ({state.get('model_path')})."
                   if state.get("model_path") else ".")))
        elif state.get("model_sha_matches") is False:
            checks.append(_check(
                "model", "AI model loaded", "fail",
                "A model is loaded, but its SHA-256 does NOT match "
                "the pinned download — a different model is "
                "configured. Check model_path / model_sha256."))
        else:
            checks.append(_check(
                "model", "AI model loaded", "warn",
                "Model loaded, but its SHA-256 could not be "
                "compared with the pinned download."))
    elif state.get("model_loaded") is False:
        checks.append(_check(
            "model", "AI model loaded", "fail",
            "No AI model is loaded — detection is motion only, "
            "so nothing here is the AI recognising Spike."))
    else:
        checks.append(_check(
            "model", "AI model loaded", "warn",
            "Model state is unknown in this run."))

    # Last detection.
    last_det = state.get("last_detection_at")
    if last_det:
        checks.append(_check(
            "detection", "Last successful detection", "ok",
            f"Spike (or a tracked class) was last detected at {last_det}."))
    else:
        checks.append(_check(
            "detection", "Last successful detection", "warn",
            "No detection has been recorded yet in this run — "
            "that can mean Spike is out of view, hiding, or the "
            "camera has not delivered a usable frame yet."))

    # MQTT.
    mqtt = state.get("mqtt_connected")
    if mqtt is True:
        checks.append(_check("mqtt", "MQTT connected", "ok",
                             "Connected to the MQTT broker."))
    elif mqtt is False:
        checks.append(_check(
            "mqtt", "MQTT connected", "fail",
            "Not connected to the MQTT broker — presence and "
            "activity are not reaching Home Assistant."))
    else:
        checks.append(_check(
            "mqtt", "MQTT connected", "warn",
            "MQTT connection state is not tracked in this run."))

    # Storage.
    free_mb = state.get("storage_free_mb")
    if isinstance(free_mb, (int, float)):
        path = str(state.get("storage_path") or "/share")
        if free_mb < 100:
            checks.append(_check(
                "storage", "Storage space", "fail",
                f"Only {free_mb:.0f} MB free on {path} — snapshots "
                "and history may stop being saved. Free space or "
                "lower max_snapshots / retention."))
        elif free_mb < 500:
            checks.append(_check(
                "storage", "Storage space", "warn",
                f"{free_mb:.0f} MB free on {path} — getting low."))
        else:
            checks.append(_check(
                "storage", "Storage space", "ok",
                f"{free_mb:.0f} MB free on {path}."))
    else:
        checks.append(_check(
            "storage", "Storage space", "warn",
            "Free storage could not be measured in this run."))

    # Activity database.
    if state.get("activity_enabled") is False:
        checks.append(_check(
            "activity", "Behaviour history", "warn",
            "Activity tracking is off (activity_enabled is false), "
            "so no behaviour history is being recorded."))
    elif state.get("activity_db_ok") is True:
        checks.append(_check(
            "activity", "Behaviour history", "ok",
            "Activity database is open and recording."))
    elif state.get("activity_db_ok") is False:
        checks.append(_check(
            "activity", "Behaviour history", "fail",
            "The activity database could not be opened — "
            "behaviour history is not being recorded."))
    else:
        checks.append(_check(
            "activity", "Behaviour history", "warn",
            "Activity database state is unknown in this run."))
    return checks


def diagnostics_summary(checks: list[dict]) -> str:
    """One-line verdict: 'all ok', or 'N fail, M warn'."""
    fails = sum(1 for c in checks if c.get("status") == "fail")
    warns = sum(1 for c in checks if c.get("status") == "warn")
    if not fails and not warns:
        return "all checks ok"
    parts = []
    if fails:
        parts.append(f"{fails} failing")
    if warns:
        parts.append(f"{warns} warning")
    return ", ".join(parts)
