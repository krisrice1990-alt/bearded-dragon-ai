"""Load and validate the add-on options written by the Supervisor.

The Supervisor writes the configured options to /data/options.json before the
add-on starts. Every value has a safe default so the add-on also runs with an
empty or missing options file (useful for local testing).
"""
from __future__ import annotations

import json
import os

OPTIONS_PATH = os.environ.get("BD_OPTIONS_PATH", "/data/options.json")

KNOWN_NOTIFY_EVENTS = (
    "camera_offline",
    "camera_recovered",
    "camera_stale",
    "hiding_long",
    "activity_unusual",
    "feeding_possible",
    "handling_possible",
    "crash",
    "retrain",
)
LOG_LEVELS = ("debug", "info", "warning", "error")

#: Inference-source modes (v1.12.0, explicit choice — the
#: review's P1): the owner picks ONE source in Settings
#: (Camera & scanning) and there is no silent auto-pick
#: between sources and no silent fallback either way.
#: "direct_rtsp" (default) = the camera's RTSP stream
#: (live_stream_url), the healthy go2rtc feed; "home_assistant_camera"
#: = the Home Assistant camera chain (one held-open MJPEG
#: stream, then camera_proxy snapshots). CPU inference is
#: the engine in both modes; VA-API decode stays as it is.
#: Inference-source modes (v1.12.2): the owner picks one in
#: Settings (Camera & scanning) and finds the camera
#: themselves — there is no auto-detect. "home_assistant_auto"
#: was removed in v1.12.2 (see validate_config/load_config):
#: a stored auto config waits with a plain message, it is
#: never silently resolved or switched.
SOURCE_MODES = ("direct_rtsp", "home_assistant_camera", "http_jpeg")


class ConfigError(Exception):
    """Raised when the add-on configuration is missing or invalid."""


DEFAULTS = {
    # Camera (v1.12.2): "" means NO camera configured —
    # detection waits until the owner types the entity id.
    # There is no auto-detect any more: the word "auto" is
    # rejected (see validate_config), and a stored "auto"
    # is cleared at load (see load_config) — it was the old
    # auto opt-in and means nothing now.
    # Pet name (v1.12.56): the installer's own name for their
    # animal, used in panel copy and notifications. Ships blank:
    # no name is baked into the add-on, and blank copy falls back
    # to a generic phrase ("your pet"). Display only — detection
    # never reads it.
    "pet_name": "",
    "camera_entity": "",
    # Inference source (v1.12.0): which feed detection
    # (and the panel live view) reads from. The user picks
    # one in Settings (Camera & scanning); the default is
    # direct_rtsp — the go2rtc RTSP feed is the healthy
    # one and the HA entities are gone. In RTSP mode the
    # camera_entity option is ignored entirely (no HA
    # lookup happens at startup); in HA mode the RTSP
    # URL is ignored (audio needs RTSP mode — see below).
    "source_mode": "direct_rtsp",
    # HTTP-JPEG source (feature): poll snapshot_url every
    # http_jpeg_scan_interval seconds (default 2s) instead of
    # holding an RTSP/ffmpeg reader. Blank by default
    # (v1.12.55): no camera address ships with the add-on —
    # the user pastes their own JPEG URL in Settings, and
    # http_jpeg mode with a blank URL is refused plainly
    # (see validate_config), never silently filled in.
    "snapshot_url": "",
    "http_jpeg_scan_interval": 2,
    "http_jpeg_timeout_seconds": 5,
    # Frozen HTTP-JPEG feed: identical image for this long is
    # reported frozen, not fresh evidence (separate from the
    # 600s frozen_frame_seconds used for RTSP/HA, where a
    # still animal is common and a 2s poller would trip far
    # sooner on a genuinely static terrarium picture).
    "http_jpeg_frozen_seconds": 60,
    "scan_interval": 10,
    "analysis_width": 192,
    "motion_threshold": 25,
    "min_blob_area": 120,
    # Motion fallback switch (v1.12.58): ON (default) keeps the
    # motion backup detector for when the AI model can't load;
    # OFF removes the fallback — a model that can't load is an
    # honest "unavailable" instead. It never gates the AI's
    # own picture checks.
    "motion_enabled": True,
    "confidence_threshold": 0.45,
    "basking_zone": [0.55, 0.05, 0.95, 0.45],
    "hide_zone": [0.02, 0.55, 0.30, 0.95],
    "feed_zone": [0.40, 0.60, 0.60, 0.95],
    # Zones v2 (v1.7.0): ALL zones/marks as one JSON string —
    # [{id, name, classic, shape, points}]. "" means "not set
    # yet": the classic three options above are then the seed
    # (see seed_zones_from_classics). Once zones_json holds a
    # list (even "[]"), it is the canonical zone list and
    # validate_config keeps the three classic options in sync
    # with it (bounding rect per classic, [] when removed), so
    # the activity tracker keeps reading plain rectangles.
    "zones_json": "",
    "basking_settle_seconds": 120,
    "moving_motion_threshold": 0.02,
    "hide_timeout_minutes": 30,
    # Activity tracking (zone/session history, app/activity.py). Off by
    # default: presence behaviour is unchanged until it is switched on.
    "activity_enabled": False,
    "activity_gap_seconds": 300,
    "snapshot_on_event": True,
    # Read-only sidebar panel (app/webui.py), served via Home Assistant
    # Ingress only — no host port is published. panel_port must match
    # config.yaml's ingress_port.
    "panel_enabled": True,
    "panel_port": 8099,
    # Live picture overlays (v1.12.76): the detection box
    # and the cage-object outlines on the panel's Live
    # picture. Display only — detection and publishing
    # never read this.
    "show_live_overlays": True,
    "show_cage_object_outlines": True,
    # Live stream URL (v1.11.0, RTSP-only; v1.12.0: RTSP
    # mode only): the full RTSP URL of the camera,
    # credentials included — in direct_rtsp mode the ONLY
    # source for the picture AND detection AND the audio
    # (see app/rtsp_source.py). There is no Home Assistant
    # camera_proxy / MJPEG fallback in that mode. Empty
    # (the default) = no source at all: the panel says so
    # and detection waits. In home_assistant_camera mode
    # this URL is ignored entirely (it may hold a leftover
    # value; it is never read). Masked in the add-on form
    # (schema: password) and never logged or exposed by
    # the panel.
    "live_stream_url": "",
    # VA-API hardware decode (v1.12.4): try the GPU for ffmpeg
    # decode when the owner turns it on. OFF by default — on
    # this box the container cannot see the GPU, so every
    # restart wasted 10–20s on a VA-API attempt that could
    # never work before falling back to CPU. OFF means CPU
    # decode only: the VA-API probe is skipped entirely, no
    # device is ever created, no failed attempt. ON is the old
    # behaviour (probe once, VA-API first, CPU on failure).
    "use_vaapi": False,
    # Audio / handling (v1.11.0, + http_jpeg audio-only
    # listener): listen to the camera's microphone through
    # the RTSP stream — in direct_rtsp mode the SAME stream
    # as the picture (see app/rtsp_source.py), in http_jpeg
    # mode a separate audio-only RTSP listener (see
    # app/rtsp_audio_source.py) while video stays on
    # HTTP-JPEG. There is no separate audio URL. OFF by
    # default: listening in a room must be the owner's
    # explicit switch. The threshold is short-window RMS
    # loudness (0.01..0.9). Audio needs live_stream_url set:
    # Home Assistant's camera_proxy carries video only, so
    # there is no audio to hear without the RTSP stream,
    # and the add-on holds no camera credentials of its own.
    # Audio is loudness measurement only, discarded, never
    # recorded, stored, or played back.
    "audio_enabled": False,
    "audio_threshold": 0.08,
    # Optional Home Assistant binary-sensor activity signals. These are
    # supplemental camera evidence only: they never assert pet presence.
    "tapo_motion_entity": "",
    "tapo_noise_entity": "",
    "blink_motion_entity": "",
    "tapo_noise_min_seconds": 10,
    "tapo_noise_window_seconds": 30,
    "camera_signal_poll_seconds": 2,
    # Camera (v1.10.4, restored for HA mode in v1.12.0):
    # the Home Assistant camera is the detection source in
    # home_assistant_camera mode only — one held-open MJPEG
    # stream, then camera_proxy snapshots (app/main.py).
    # In direct_rtsp mode this chain never runs. The Tapo
    # C200's 2-stream limit is still real — the HA path was
    # flaky before (camera_proxy 500s when the slots fill
    # up) — so the panel, the full report and the
    # diagnostics always say which path each frame came from.
    "max_snapshots": 200,
    "retention_days_observations": 14,
    "retention_days_summaries": 365,
    "retention_days_snapshots": 7,
    # AI model menu (v1.12.3): v1 is the default AND the
    # fallback — a v3 that cannot run never leaves detection
    # without a model when v1 is there.
    "model_version": "v1",
    "model_path": "",
    "model_sha256": "",
    "labelmap_path": "",
    # Dual-model (v1.12.76): the INTERNET slot — a second
    # model file (dragon-only, trained on internet photos)
    # with its own path/labelmap/SHA, plus the two model
    # switches. The switches gate inference only; they
    # never delete a model, a lesson, or any data. The
    # internet slot defaults OFF and its file empty (not
    # installed); the home model defaults ON.
    "internet_model_path": "",
    "internet_labelmap_path": "",
    "internet_model_sha256": "",
    "use_home_model": True,
    "use_internet_model": False,
    # Learn on its own (in-app Kaggle auto-retrain, opt-in):
    # Kaggle remains the default public workflow. "local" leaves lesson
    # packaging on the add-on and lets an owner-run trainer consume it.
    "learn_backend": "kaggle",
    # username is not a secret; the API key is schema type
    # password in config.yaml and must never be logged or
    # exposed by the panel (see app/learn.py + selfconfig.py).
    "learn_enabled": False,
    "learn_kaggle_username": "",
    "learn_kaggle_api_key": "",
    "learn_trigger_min_new": 100,
    "learn_trigger_min_boxed": 60,
    "learn_trigger_min_days": 20,
    "learn_time_cap_days": 90,
    "learn_auto_promote": False,
    # 32-bit ARM (armv7) NCNN engine paths/hashes (app/ncnn_detector.py).
    # Explicit paths win; empty path = derived from model_path at runtime
    # (".onnx" -> ".ncnn.param" / ".ncnn.bin", same folder). Hashes are
    # verified at load exactly like model_sha256; empty = unverified.
    # Internal only — engine selection is by machine architecture, the
    # user never picks an engine in the UI.
    "ncnn_model_param": "",
    "ncnn_model_bin": "",
    "ncnn_param_sha256": "",
    "ncnn_bin_sha256": "",
    # Internal tuning (not exposed in the add-on UI): sub-threshold band for
    # the uncertain-frame collection hook, and its storage.
    "uncertainty_low": 0.20,
    "uncertain_dir": "/data/uncertain",
    "max_uncertain_frames": 200,
    # Ask spot (v1.5.4): where app/feedback.py files the owner's
    # Yes/No verdict lessons on uncertain frames. Internal only.
    "feedback_root": "/share/animal_detector/feedback",
    # Camera-health tuning: a frame byte-identical for this long is
    # treated as a frozen/stale camera image. Internal only.
    "frozen_frame_seconds": 600,
    # Activity history export + backup locations (app/activity.py
    # export_all()/backup_db()). Internal only.
    "export_dir": "/share/animal_detector/exports",
    "backup_dir": "/share/animal_detector/backups",
    "mqtt_host": "",
    "mqtt_port": 1883,
    "mqtt_use_tls": False,
    "mqtt_username": "",
    "mqtt_password": "",
    "discovery_prefix": "homeassistant",
    "notify_service": "",
    "notify_events": ["camera_offline", "camera_recovered",
                      "handling_possible", "crash"],
    # v1.10.0: quiet hours for notifications ("HH:MM", blank =
    # none — both blank or both set, validated below), the
    # cross-frame tracker's grace period, and the continuous
    # feed-zone dwell that counts as a POSSIBLE feeding event.
    "quiet_hours_start": "",
    "quiet_hours_end": "",
    "track_grace_seconds": 30,
    "feeding_settle_seconds": 60,
    # Presence hold: a detection miss does not publish "absent"
    # until the animal has not been seen for this long, so one
    # bad frame cannot flicker the presence state. Internal only.
    "presence_hold_seconds": 15,
    "crash_log_dir": "/share/animal_detector/logs",
    "activity_db_path": "/share/animal_detector/activity.db",
    "log_level": "info",
}


#: The three classic zones: (zones_json "classic" value,
#: classic option key, display name). These are the zones the
#: activity tracker attributes time to; custom marks (classic
#: None) are labels on the picture only.
CLASSIC_ZONES = (
    ("basking", "basking_zone", "Basking"),
    ("hide", "hide_zone", "Hide"),
    ("feed", "feed_zone", "Feed"),
)
CLASSIC_KEYS = {classic: key for classic, key, _name in CLASSIC_ZONES}
ZONE_NAME_MAX = 40
ZONE_POINTS_MAX = 100
ZONE_MIN_SIZE = 0.01


def _validate_zone(name: str, value) -> list:
    # [] is a classic zone the owner removed in the Zones
    # section (v1.7.0): valid, and it means "no such zone" —
    # the activity tracker treats it as unset, never as a
    # default rectangle.
    if isinstance(value, (list, tuple)) and len(value) == 0:
        return []
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise ConfigError(
            f"{name} must be a list of 4 numbers [x1, y1, x2, y2] in 0..1"
        )
    try:
        x1, y1, x2, y2 = (float(v) for v in value)
    except (TypeError, ValueError):
        raise ConfigError(f"{name} must contain numbers only")
    for v in (x1, y1, x2, y2):
        if not 0.0 <= v <= 1.0:
            raise ConfigError(f"{name} values must be between 0 and 1")
    if not (x2 > x1 and y2 > y1):
        raise ConfigError(f"{name} needs x2 > x1 and y2 > y1")
    return [x1, y1, x2, y2]


def bounding_rect(points) -> list:
    """[x1, y1, x2, y2] bounding rectangle of [[x, y], ...]."""
    xs = [float(p[0]) for p in points]
    ys = [float(p[1]) for p in points]
    return [min(xs), min(ys), max(xs), max(ys)]


def parse_zones_json(raw) -> list:
    """Parse + structurally validate a zones_json value.

    Returns the normalised zone list: [{id, name, classic,
    shape, points}] with points as [[x, y], ...] floats in
    0..1 (rect = exactly 2 corner points, poly = >=3
    vertices). An empty string means "not set yet" and
    parses to []. Anything malformed raises ConfigError —
    callers that merely DISPLAY zones catch it and fall back
    to the classic-seeded list (see webui), so a bad saved
    value can never crash the panel; callers that SAVE run
    this through validate_config first, so a bad value is
    never written.
    """
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        return []
    if not isinstance(raw, str):
        raise ConfigError("zones_json must be a JSON string")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"zones_json is not valid JSON: {exc}") from exc
    if not isinstance(data, list):
        raise ConfigError("zones_json must be a JSON list of zones")
    zones = []
    seen_ids: set = set()
    seen_names: set = set()
    seen_classics: set = set()
    for i, entry in enumerate(data):
        where = f"zones_json[{i}]"
        if not isinstance(entry, dict):
            raise ConfigError(f"{where} must be an object")
        zid = str(entry.get("id") or "").strip()
        if not zid or len(zid) > 64:
            raise ConfigError(f"{where} needs a short non-empty id")
        if zid in seen_ids:
            raise ConfigError(f"zones_json has duplicate id {zid!r}")
        seen_ids.add(zid)
        name = str(entry.get("name") or "").strip()
        if not name:
            raise ConfigError(f"{where} needs a name")
        if len(name) > ZONE_NAME_MAX:
            raise ConfigError(
                f"{where} name is too long (max {ZONE_NAME_MAX} characters)")
        if name.casefold() in seen_names:
            raise ConfigError(
                f"zones_json has two zones named {name!r} — "
                "pick a different name")
        seen_names.add(name.casefold())
        classic = entry.get("classic")
        if classic is not None:
            if classic not in CLASSIC_KEYS:
                raise ConfigError(
                    f"{where} classic must be basking, hide, feed or null")
            if classic in seen_classics:
                raise ConfigError(
                    f"zones_json has two {classic} zones")
            seen_classics.add(classic)
        shape = entry.get("shape")
        if shape not in ("rect", "poly"):
            raise ConfigError(f"{where} shape must be rect or poly")
        raw_points = entry.get("points")
        if not isinstance(raw_points, list):
            raise ConfigError(f"{where} points must be a list")
        if shape == "rect" and len(raw_points) != 2:
            raise ConfigError(f"{where} rect needs exactly 2 points")
        if shape == "poly" and len(raw_points) < 3:
            raise ConfigError(f"{where} outline needs at least 3 points")
        if len(raw_points) > ZONE_POINTS_MAX:
            raise ConfigError(f"{where} has too many points")
        points = []
        for p in raw_points:
            if not isinstance(p, (list, tuple)) or len(p) != 2:
                raise ConfigError(f"{where} points must be [x, y] pairs")
            try:
                x, y = float(p[0]), float(p[1])
            except (TypeError, ValueError):
                raise ConfigError(f"{where} points must be numbers")
            if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
                raise ConfigError(f"{where} points must be between 0 and 1")
            points.append([x, y])
        rect = bounding_rect(points)
        if rect[2] - rect[0] < ZONE_MIN_SIZE \
                or rect[3] - rect[1] < ZONE_MIN_SIZE:
            raise ConfigError(
                f"{where} is too small "
                f"(min {ZONE_MIN_SIZE} of the frame per side)")
        zones.append({
            "id": zid, "name": name, "classic": classic,
            "shape": shape, "points": points,
        })
    return zones


def zones_json_dumps(zones: list) -> str:
    """Canonical zones_json string for a validated zone list."""
    return json.dumps(zones, separators=(",", ":"))


def sync_classic_zones(zones: list) -> dict:
    """Classic option values for a zone list: the bounding
    rect of each classic present, [] for each classic removed
    (absent from the list)."""
    by_classic = {z["classic"]: z for z in zones if z.get("classic")}
    synced = {}
    for classic, key, _name in CLASSIC_ZONES:
        zone = by_classic.get(classic)
        synced[key] = bounding_rect(zone["points"]) if zone else []
    return synced


def seed_zones_from_classics(cfg: dict) -> list:
    """The zone list implied by the classic options alone:
    one rect per classic that is set (a 4-number list); a
    classic that is [] (removed) or missing seeds nothing.
    Used when zones_json is empty — an existing calibration
    loads into the Zones drawer exactly as it was."""
    zones = []
    for classic, key, name in CLASSIC_ZONES:
        value = cfg.get(key)
        if isinstance(value, (list, tuple)) and len(value) == 4:
            try:
                x1, y1, x2, y2 = (float(v) for v in value)
            except (TypeError, ValueError):
                continue
            zones.append({
                "id": classic, "name": name, "classic": classic,
                "shape": "rect",
                "points": [[x1, y1], [x2, y2]],
            })
    return zones


def resolved_zones(cfg: dict) -> list:
    """The effective zone list for a config/settings dict:
    zones_json when it holds a list, else the classic seed.
    Raises ConfigError on a malformed zones_json — display
    callers catch it and fall back to the seed."""
    raw = cfg.get("zones_json")
    if isinstance(raw, str) and raw.strip() != "":
        return parse_zones_json(raw)
    return seed_zones_from_classics(cfg)


def load_config(path: str = OPTIONS_PATH) -> dict:
    """Read options file, apply defaults, validate. Returns a plain dict."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except FileNotFoundError:
        raw = {}
    except json.JSONDecodeError as exc:
        raise ConfigError(f"options file {path} is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"options file {path} must contain a JSON object")

    cfg = dict(DEFAULTS)
    for key, value in raw.items():
        if value is not None:
            cfg[key] = value

    # Stale auto residue (v1.12.2 removed auto-detect): the
    # word "auto" as the entity was the old opt-in — clear
    # it, never honour it. In RTSP mode the entity is
    # ignored anyway; in camera mode blank means "no camera
    # configured" and detection waits.
    if str(cfg.get("camera_entity", "")).strip().lower() == "auto":
        cfg["camera_entity"] = ""
    if str(cfg.get("source_mode", "")).strip().lower() \
            == "home_assistant_auto":
        # A STORED auto config must NOT fail to start — the
        # add-on has to stay up so the panel can say plainly
        # that auto-detect was removed and the owner can pick
        # the camera. Validate everything ELSE against a
        # placeholder mode, then hand the worker the waiting
        # config (mode kept, so it can name it; no camera —
        # an auto config never carries an entity).
        cfg["camera_entity"] = ""
        probe = dict(cfg)
        probe["source_mode"] = "direct_rtsp"
        validated = validate_config(probe)
        validated["source_mode"] = "home_assistant_auto"
        return validated

    return validate_config(cfg)


def validate_config(cfg: dict) -> dict:
    """Validate a merged config dict and normalise it in place.

    This is exactly the validation load_config() applies after
    merging the options file over DEFAULTS, factored out so the
    panel's settings writer (app/selfconfig.py) can run a proposed
    save through the SAME checks before anything is written.
    Raises ConfigError on the first problem found.
    """
    # v1.10.4: the 1.10.3 camera options (camera_source,
    # frigate_url, frigate_camera) are gone — a saved 1.10.3
    # config still carrying them is accepted and the stale
    # keys are dropped here, never honoured.
    for _stale in ("camera_source", "frigate_url", "frigate_camera"):
        cfg.pop(_stale, None)
    # Inference source (v1.12.2): an explicit choice, no
    # silent default beyond direct_rtsp (the healthy feed).
    # The mode decides what camera_entity means, so it is
    # validated FIRST. Auto-detect was removed in v1.12.2:
    # a NEW config may not select it (a STORED auto config
    # is grandfathered by load_config below — it waits with
    # this same plain message instead of failing to start).
    from camera_resolve import AUTO_REMOVED_MESSAGE
    mode = str(cfg.get("source_mode", "direct_rtsp")).strip().lower()
    if mode == "home_assistant_auto":
        raise ConfigError(AUTO_REMOVED_MESSAGE)
    if mode not in SOURCE_MODES:
        raise ConfigError(
            "source_mode must be 'direct_rtsp', "
            "'home_assistant_camera' or 'http_jpeg', "
            f"got {mode!r}")
    cfg["source_mode"] = mode
    entity = str(cfg["camera_entity"]).strip()
    if entity.lower() == "auto":
        # The word "auto" was the old auto-detect opt-in; it
        # means nothing now, in any mode.
        raise ConfigError(AUTO_REMOVED_MESSAGE)
    if entity == "":
        # Blank means "no camera configured" — detection
        # waits and the panel says so.
        cfg["camera_entity"] = ""
    elif not entity.startswith("camera."):
        raise ConfigError(
            f'camera_entity must be a Home Assistant camera entity id '
            f'like "camera.terrarium", got {entity!r}'
        )
    else:
        cfg["camera_entity"] = entity

    # AI model menu (v1.12.3): v1 or v3, nothing else.
    model_version = str(cfg.get("model_version", "v1") or "v1").strip().lower()
    if model_version not in ("v1", "v3"):
        raise ConfigError(
            f"model_version must be 'v1' or 'v3', got "
            f"{model_version!r}")
    cfg["model_version"] = model_version

    cfg["basking_zone"] = _validate_zone("basking_zone", cfg["basking_zone"])
    cfg["hide_zone"] = _validate_zone("hide_zone", cfg["hide_zone"])
    cfg["feed_zone"] = _validate_zone("feed_zone", cfg["feed_zone"])

    # Zones v2 (v1.7.0): zones_json, when it holds a list, is
    # canonical — validate it structurally and keep the three
    # classic options in sync with it (bounding rect per
    # classic, [] when the classic was removed), so every
    # consumer of the classic options (the activity tracker
    # above all) sees exactly the drawn zones as rectangles.
    # An empty zones_json means "not set yet": the classics
    # stand as they are and seed the drawer on load.
    zones_raw = cfg.get("zones_json", "")
    if zones_raw is None:
        zones_raw = ""
    if not isinstance(zones_raw, str):
        raise ConfigError("zones_json must be a JSON string")
    if zones_raw.strip() == "":
        cfg["zones_json"] = ""
    else:
        zones = parse_zones_json(zones_raw)
        cfg["zones_json"] = zones_json_dumps(zones)
        for key, rect in sync_classic_zones(zones).items():
            cfg[key] = rect

    if not 2 <= int(cfg["scan_interval"]) <= 3600:
        raise ConfigError("scan_interval must be between 2 and 3600 seconds")

    if not 0 <= int(cfg["frozen_frame_seconds"]) <= 86400:
        raise ConfigError(
            "frozen_frame_seconds must be between 0 and 86400 seconds")

    cfg["motion_enabled"] = bool(cfg.get("motion_enabled", True))
    cfg["activity_enabled"] = bool(cfg["activity_enabled"])
    cfg["panel_enabled"] = bool(cfg["panel_enabled"])
    cfg["show_live_overlays"] = bool(cfg.get("show_live_overlays", True))
    cfg["show_cage_object_outlines"] = bool(
        cfg.get("show_cage_object_outlines", True))
    cfg["use_home_model"] = bool(cfg.get("use_home_model", True))
    cfg["use_internet_model"] = bool(cfg.get("use_internet_model", False))
    # live_stream_url (v1.11.0, RTSP-only; v1.12.0: RTSP
    # mode only): blank means no source (detection waits);
    # set, it must be an rtsp:// URL — an http/file path
    # here would be a misconfiguration, not a stream. The
    # shape is validated in either mode (a leftover value
    # is still a value), but the URL is only READ in
    # direct_rtsp mode.
    # HTTP-JPEG source: when selected, snapshot_url must be
    # an http(s) URL; when set in any mode it must still be a
    # well-formed http(s) URL (never an rtsp/file path here).
    # The URL is shown exactly in Settings/diagnostics/report;
    # only a credential inside it is redacted in log output
    # (see http_jpeg_source.redact_url_credentials).
    from http_jpeg_source import is_http_jpeg_url
    cfg["snapshot_url"] = str(cfg.get("snapshot_url") or "").strip()
    if cfg["snapshot_url"] and not is_http_jpeg_url(cfg["snapshot_url"]):
        raise ConfigError(
            "snapshot_url must be an http:// or https:// URL, "
            f"got {cfg['snapshot_url']!r}")
    if mode == "http_jpeg" and not cfg["snapshot_url"]:
        raise ConfigError(
            "snapshot_url is required when source_mode is "
            "'http_jpeg' — paste the JPEG URL, e.g. "
            "http://camera-host.example/api/frame.jpeg?src=camera")
    if not 2 <= int(cfg.get("http_jpeg_scan_interval", 2)) <= 3600:
        raise ConfigError(
            "http_jpeg_scan_interval must be between 2 and 3600 seconds")
    if not 1 <= int(cfg.get("http_jpeg_timeout_seconds", 5)) <= 60:
        raise ConfigError(
            "http_jpeg_timeout_seconds must be between 1 and 60 seconds")
    if not 0 <= int(cfg.get("http_jpeg_frozen_seconds", 60)) <= 86400:
        raise ConfigError(
            "http_jpeg_frozen_seconds must be between 0 and 86400 seconds")
    from audio_listener import valid_rtsp_url
    cfg["live_stream_url"] = str(cfg["live_stream_url"]).strip()
    if not valid_rtsp_url(cfg["live_stream_url"]):
        raise ConfigError(
            "live_stream_url must be an rtsp:// URL, e.g. "
            "rtsp://user:pass@192.0.2.42:554/stream2")

    # Audio / handling (v1.11.0): threshold is RMS loudness,
    # and enabling audio without a stream URL is a clean
    # rejection — silently not listening would be worse than
    # refusing to start that way. In home_assistant_camera
    # mode (v1.12.0) audio is also a clean rejection: HA's
    # camera_proxy carries video only, so there is no audio
    # to hear without the RTSP stream.
    # VA-API toggle (v1.12.4): a switch, not a guess — a
    # non-bool stored value is a config error. (The panel
    # parses the checkbox into a real bool before the writer
    # sees it, and the Supervisor schema enforces bool, so a
    # real config only ever carries True/False here.)
    _use_vaapi = cfg.get("use_vaapi", False)
    if not isinstance(_use_vaapi, bool):
        raise ConfigError(
            f"use_vaapi must be true or false, got {_use_vaapi!r}")
    cfg["use_vaapi"] = _use_vaapi
    cfg["audio_enabled"] = bool(cfg.get("audio_enabled", False))
    for key in ("tapo_motion_entity", "tapo_noise_entity",
                "blink_motion_entity"):
        entity = str(cfg.get(key) or "").strip()
        if entity and not entity.startswith("binary_sensor."):
            raise ConfigError(f"{key} must be a binary_sensor entity id")
        cfg[key] = entity
    try:
        cfg["tapo_noise_min_seconds"] = int(
            cfg.get("tapo_noise_min_seconds", 10))
    except (TypeError, ValueError) as exc:
        raise ConfigError("tapo_noise_min_seconds must be an integer") from exc
    if not 5 <= cfg["tapo_noise_min_seconds"] <= 300:
        raise ConfigError("tapo_noise_min_seconds must be between 5 and 300")
    for key, low, high in (("tapo_noise_window_seconds", 10, 300),
                           ("camera_signal_poll_seconds", 1, 10)):
        try:
            cfg[key] = int(cfg.get(key, DEFAULTS[key]))
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{key} must be an integer") from exc
        if not low <= cfg[key] <= high:
            raise ConfigError(f"{key} must be between {low} and {high}")
    try:
        threshold = float(cfg.get("audio_threshold", 0.08))
    except (TypeError, ValueError):
        raise ConfigError(
            "audio_threshold must be a number between 0.01 and 0.9")
    if not 0.01 <= threshold <= 0.9:
        raise ConfigError(
            "audio_threshold must be between 0.01 and 0.9")
    cfg["audio_threshold"] = threshold
    if cfg["audio_enabled"] and not cfg["live_stream_url"]:
        raise ConfigError(
            "audio_enabled needs live_stream_url: paste the "
            "camera's RTSP URL first")
    if cfg["audio_enabled"] and cfg["source_mode"] not in (
            "direct_rtsp", "http_jpeg"):
        raise ConfigError(
            "audio_enabled needs source_mode direct_rtsp or "
            "http_jpeg: Home Assistant's camera_proxy carries "
            "video only, so handling noises can only be heard "
            "over the RTSP stream (in http_jpeg mode the AI "
            "hears a separate audio-only RTSP listener while "
            "video stays on HTTP-JPEG)")
    # http_jpeg + audio: video stays on HTTP-JPEG; audio comes
    # from a separate audio-only RTSP listener on
    # live_stream_url (see app/rtsp_audio_source.py). It is
    # allowed here because the RTSP URL is still the camera's
    # own stream — only the video path changed, not the audio
    # source. home_assistant_camera stays rejected above: HA
    # camera_proxy carries video only, so there is no audio
    # track to listen to in that mode.

    if not 30 <= int(cfg["activity_gap_seconds"]) <= 3600:
        raise ConfigError(
            "activity_gap_seconds must be between 30 and 3600 seconds")

    level = str(cfg["log_level"]).lower()
    if level not in LOG_LEVELS:
        raise ConfigError(f"log_level must be one of {LOG_LEVELS}")
    cfg["log_level"] = level

    events = cfg["notify_events"] or []
    unknown = [e for e in events if e not in KNOWN_NOTIFY_EVENTS]
    if unknown:
        raise ConfigError(
            f"unknown notify_events {unknown}; known: {list(KNOWN_NOTIFY_EVENTS)}"
        )

    # Pet name (v1.12.56): free display text; normalised to a
    # stripped string, blank stays blank (generic copy).
    cfg["pet_name"] = str(cfg.get("pet_name") or "").strip()

    notify_service = str(cfg["notify_service"]).strip()
    if notify_service and "." not in notify_service:
        raise ConfigError(
            "notify_service must look like 'notify.mobile_app_phone' "
            "(domain.service)"
        )
    cfg["notify_service"] = notify_service

    # v1.10.0 quiet hours: both blank (no quiet hours) or both
    # "HH:MM" (24-hour). One without the other, or a malformed
    # time, is a clean rejection, never a guessed window.
    from diagnostics import quiet_hours_valid
    quiet_ok, quiet_err = quiet_hours_valid(
        cfg.get("quiet_hours_start"), cfg.get("quiet_hours_end"))
    if not quiet_ok:
        raise ConfigError(quiet_err)
    cfg["quiet_hours_start"] = str(cfg.get("quiet_hours_start") or "").strip()
    cfg["quiet_hours_end"] = str(cfg.get("quiet_hours_end") or "").strip()
    if not 5 <= int(cfg.get("track_grace_seconds", 30)) <= 300:
        raise ConfigError(
            "track_grace_seconds must be between 5 and 300 seconds")
    cfg["track_grace_seconds"] = int(cfg["track_grace_seconds"])
    if not 10 <= int(cfg.get("feeding_settle_seconds", 60)) <= 600:
        raise ConfigError(
            "feeding_settle_seconds must be between 10 and 600 seconds")
    cfg["feeding_settle_seconds"] = int(cfg["feeding_settle_seconds"])
    if not 0 <= int(cfg.get("presence_hold_seconds", 15)) <= 120:
        raise ConfigError(
            "presence_hold_seconds must be between 0 and 120 seconds")
    cfg["presence_hold_seconds"] = int(cfg["presence_hold_seconds"])

    # Learn on its own: thresholds must be sane, boxed cannot
    # exceed new, and enabling learning without Kaggle
    # credentials is a clean rejection, never a silent no-op.
    # The key value itself is never included in any error.
    cfg["learn_enabled"] = bool(cfg.get("learn_enabled"))
    cfg["learn_backend"] = str(
        cfg.get("learn_backend", "kaggle") or "kaggle").strip().lower()
    if cfg["learn_backend"] not in ("kaggle", "local"):
        raise ConfigError("learn_backend must be 'kaggle' or 'local'")
    cfg["learn_kaggle_username"] = str(cfg.get("learn_kaggle_username") or "").strip()
    cfg["learn_kaggle_api_key"] = str(cfg.get("learn_kaggle_api_key") or "")
    cfg["learn_trigger_min_new"] = int(cfg.get("learn_trigger_min_new", 100))
    cfg["learn_trigger_min_boxed"] = int(cfg.get("learn_trigger_min_boxed", 60))
    cfg["learn_trigger_min_days"] = int(cfg.get("learn_trigger_min_days", 20))
    cfg["learn_time_cap_days"] = int(cfg.get("learn_time_cap_days", 90))
    cfg["learn_auto_promote"] = bool(cfg.get("learn_auto_promote"))
    if not 10 <= cfg["learn_trigger_min_new"] <= 1000:
        raise ConfigError("learn_trigger_min_new must be between 10 and 1000")
    if not 0 <= cfg["learn_trigger_min_boxed"] <= cfg["learn_trigger_min_new"]:
        raise ConfigError("learn_trigger_min_boxed must be between 0 and learn_trigger_min_new")
    if not 1 <= cfg["learn_trigger_min_days"] <= 90:
        raise ConfigError("learn_trigger_min_days must be between 1 and 90")
    if not 7 <= cfg["learn_time_cap_days"] <= 365:
        raise ConfigError("learn_time_cap_days must be between 7 and 365")
    if (cfg["learn_enabled"] and cfg["learn_backend"] == "kaggle"
            and (not cfg["learn_kaggle_username"]
                 or not cfg["learn_kaggle_api_key"])):
        raise ConfigError(
            "learn_enabled needs a Kaggle username and API key "
            "— sign in from the panel's Learn on its own section first")

    return cfg
