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


def _provider_label(provider: str) -> str:
    """Plain words for a probed inference provider (v1.12.0).

    The review's GPU policy: report the ACTUAL provider, in
    words the owner can read — "CPU (ONNX Runtime)", never a
    claimed GPU. Unknown provider strings pass through
    unchanged (never invented, never hidden).
    """
    if provider == "CPUExecutionProvider":
        return "CPU (ONNX Runtime)"
    if provider == "NCNN (CPU)":
        return "CPU (NCNN)"
    return provider


def run_checks(state: dict) -> list[dict]:
    """One readable diagnostics run from already-known facts.

    ``state`` keys (all optional; a missing fact is reported as
    "unknown", never invented):
    frame_source, frame_at (ISO), stale (bool),
    camera_ok (bool/None), camera_error, model_loaded (bool),
    model_path, model_sha_matches (bool/None), last_detection_at,
    mqtt_connected (bool/None), storage_free_mb, storage_path,
    activity_enabled, activity_db_ok (bool/None),
    source_mode, source_label,
    model_provenance (dict from app/detector.model_provenance).
    """
    checks: list[dict] = []
    state = dict(state or {})

    # Inference source (v1.12.0): which feed detection reads
    # from, and which camera/URL it is — the RTSP host only
    # (never the full URL), the HA entity id. A missing
    # camera choice is a warning, never a silent default.
    # Absent entirely (an older caller that does not report
    # a source) means no check at all — a missing fact is
    # reported as unknown, never invented.
    source_mode = state.get("source_mode")
    source_label = str(state.get("source_label") or "")
    if source_mode is not None:
        if source_mode == "home_assistant_auto":
            # Stale auto config (v1.12.3 removed auto-detect):
            # the add-on waits — never a silent pick.
            checks.append(_check(
                "source", "Inference source", "warn",
                "Auto-detect was removed — find the camera "
                "yourself: paste the RTSP URL in Settings "
                "(Camera & scanning) for Direct RTSP, or type "
                "the camera entity id for Home Assistant "
                "camera. Detection is waiting until you pick one."))
        elif source_mode in ("direct_rtsp", "home_assistant_camera", "http_jpeg"):
            if source_label and "no camera chosen yet" not in source_label:
                checks.append(_check(
                    "source", "Inference source", "ok",
                    f"Detection reads from {source_label}."))
            elif source_mode == "home_assistant_camera":
                checks.append(_check(
                    "source", "Inference source", "warn",
                    "Inference source is Home Assistant camera but "
                    "no camera chosen yet — type the camera entity "
                    "id in Settings (Camera & scanning). Detection "
                    "is waiting."))
            else:
                checks.append(_check(
                    "source", "Inference source", "warn",
                    "Inference source mode is set but the active "
                    "camera is not known in this run."))
        else:
            checks.append(_check(
                "source", "Inference source", "warn",
                "Inference source mode is unknown in this run."))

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
        reconnects = state.get("rtsp_reconnects")
        detail = f"Latest frame at {frame_at} from {source}."
        if isinstance(reconnects, int) and reconnects > 0:
            detail += (f" The RTSP stream reconnected "
                       f"{reconnects} time(s) this run.")
        checks.append(_check(
            "frames", "Frames fresh", "ok", detail))
    else:
        checks.append(_check(
            "frames", "Frames fresh", "warn",
            "No frame has arrived yet in this run."))

    # Model. Provenance (v1.12.0) names the real inference
    # provider and whether the model SHA is verified — the
    # provider is probed at load (CPUExecutionProvider on
    # this box), never a claimed GPU.
    prov = state.get("model_provenance") or {}
    provider = str(prov.get("provider") or "")
    provider_label = _provider_label(provider)
    # Legacy CPU (v1.12.0): the E7500 test PC has no AVX2, so
    # the legacy-CPU runtime is what runs inference there —
    # said in the model detail when the host reports no AVX2.
    legacy_note = ""
    if state.get("cpu_avx2") is False:
        legacy_note = (" Legacy-CPU runtime: this host has no "
                       "AVX2 (see requirements-legacy-cpu.txt).")
    # Provider probe (v1.12.0): the provider was proven with a
    # real inference at load, not just session creation.
    probe_note = ""
    if prov.get("provider_probed"):
        probe_note = " Probed with a real inference at startup."
    if state.get("model_loaded") is True:
        if state.get("model_sha_matches") is True:
            checks.append(_check(
                "model", "AI model loaded", "ok",
                "Model loaded and its SHA-256 matches the pinned "
                "download"
                + (f" ({state.get('model_path')})."
                   if state.get("model_path") else ".")
                + (f" Inference provider: {provider_label}."
                   if provider_label else "")
                + probe_note
                + (" Model SHA verified."
                   if prov.get("sha_verified") else "")
                + legacy_note))
        elif state.get("model_sha_matches") is False:
            checks.append(_check(
                "model", "AI model loaded", "fail",
                "A model is loaded, but its SHA-256 does NOT match "
                "the pinned download — a different model is "
                "configured. Check model_path / model_sha256."
                + (f" Inference provider: {provider_label}."
                   if provider_label else "")
                + legacy_note))
        else:
            detail = ("Model loaded, but its SHA-256 could not be "
                      "compared with the pinned download.")
            if prov.get("sha_verified") is False:
                detail += (" The model SHA is not verified — no "
                           "SHA was configured, or it does not "
                           "match the file on disk.")
            if prov.get("sha_adopted"):
                # Upgrade migration (v1.12.0): the model still
                # runs on its adopted hash — it was NOT silently
                # degraded to motion. Pin the hash in the
                # add-on options to lock it.
                detail += (
                    " Upgrade note: no SHA was pinned in this "
                    "config, so this run adopted the current "
                    "file's hash"
                    + (f" ({str(prov.get('model_sha256') or '')[:12]}…)."
                       if prov.get("model_sha256") else ".")
                    + " Set model SHA-256 in the add-on options "
                    "to pin it.")
            if provider_label:
                detail += f" Inference provider: {provider_label}."
            detail += probe_note + legacy_note
            checks.append(_check(
                "model", "AI model loaded", "warn", detail))
    elif state.get("model_loaded") is False:
        if state.get("motion_enabled") is False:
            _model_detail = (
                "No AI model is loaded and motion is off — "
                "detection is unavailable, so nothing here is "
                "the AI recognising the pet.")
        else:
            _model_detail = (
                "No AI model is loaded — detection is motion "
                "only, so nothing here is the AI recognising "
                "the pet.")
        checks.append(_check(
            "model", "AI model loaded", "fail", _model_detail))
    else:
        checks.append(_check(
            "model", "AI model loaded", "warn",
            "Model state is unknown in this run."))

    # Last detection.
    last_det = state.get("last_detection_at")
    if last_det:
        checks.append(_check(
            "detection", "Last successful detection", "ok",
            f"The pet (or a tracked class) was last detected at {last_det}."))
    else:
        checks.append(_check(
            "detection", "Last successful detection", "warn",
            "No detection has been recorded yet in this run — "
            "that can mean the pet is out of view, hiding, or the "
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

    # Audio / handling (v1.11.0). Off is fine — listening is
    # the owner's explicit switch, never a fault. On but not
    # hearing anything, or errored, is worth saying plainly.
    if state.get("audio_enabled") is not True:
        checks.append(_check(
            "audio", "Audio listening", "ok",
            "Audio listening is off — the camera's microphone "
            "is not being heard. Turn it on in Settings (Camera "
            "& scanning) to hear handling noises."))
    elif state.get("audio_status") == "listening":
        checks.append(_check(
            "audio", "Audio listening", "ok",
            "Listening to the camera's microphone (RTSP audio "
            "only). Loudness is measured and the samples are "
            "discarded — no audio is recorded or stored."))
    elif state.get("audio_status") == "error":
        checks.append(_check(
            "audio", "Audio listening", "fail",
            "Audio listening is on but not working: "
            + str(state.get("audio_error")
                  or "unknown audio error")
            + ". Handling noises are not being heard."))
    elif state.get("audio_status") == "no_url":
        checks.append(_check(
            "audio", "Audio listening", "fail",
            "Audio listening is on but no audio RTSP URL is "
            "set — paste the camera's RTSP URL in Settings "
            "(Camera & scanning)."))
    elif state.get("audio_status") == "silent":
        # The panel's silent state (v1.12.50): a track IS
        # arriving and being measured — it is just near-
        # silence. Saying "no audio has arrived yet" here (the
        # old fall-through) contradicted the panel in the same
        # bundle: audio HAS arrived; it is the wrong sound.
        rms = state.get("audio_last_rms")
        rms_text = (
            f" (last measured RMS {float(rms):.4f})"
            if isinstance(rms, (int, float)) else "")
        track = state.get("audio_stream_index")
        track_text = (
            f" The app is currently listening on audio track "
            f"{int(track) + 1} of the stream."
            if isinstance(track, int) and track > 0 else "")
        checks.append(_check(
            "audio", "Audio listening", "warn",
            "Audio listening is on and an audio track IS "
            "arriving, but it is near-silence" + rms_text +
            " — not live microphone sound, so handling "
            "noises are not being heard. If the stream has "
            "more than one audio track the app tries each "
            "one; a feed whose tracks are all silent stays "
            "silent — check the microphone is on at the "
            "camera and that the stream address carries the "
            "microphone audio." + track_text))
    elif (state.get("audio_status") == "no_audio"
            and state.get("audio_error")):
        checks.append(_check(
            "audio", "Audio listening", "warn",
            "Audio listening is on but no audio is being "
            "heard: " + str(state.get("audio_error"))
            + ". Handling noises are not being heard."))
    else:
        checks.append(_check(
            "audio", "Audio listening", "warn",
            "Audio listening is on but no audio has arrived yet "
            "— the camera's RTSP audio stream may still be "
            "connecting."))
    # Teach-to-phone (teach contract v1): informational only,
    # and only when the run wired the stats in — a state with
    # no teach_phone entry gets no new check, exactly as
    # before this feature existed.
    teach = state.get("teach_phone")
    if isinstance(teach, dict):
        skipped_bits = []
        if teach.get("skipped_oversize"):
            skipped_bits.append(
                f"{int(teach['skipped_oversize'])} too large to "
                "send")
        if teach.get("skipped_orientation"):
            skipped_bits.append(
                f"{int(teach['skipped_orientation'])} with a "
                "rotation tag (panel-only)")
        if teach.get("skipped_bad_image"):
            skipped_bits.append(
                f"{int(teach['skipped_bad_image'])} unreadable")
        detail = (
            f"{int(teach.get('published') or 0)} of "
            f"{int(teach.get('awaiting') or 0)} waiting Teach "
            "questions are published (sealed) to the paired "
            f"phone; {int(teach.get('answers_filed') or 0)} "
            "answers filed from the phone this run.")
        if skipped_bits:
            detail += " Skipped: " + "; ".join(skipped_bits) + "."
        checks.append(_check(
            "teach_phone", "Teach to phone", "ok", detail))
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
