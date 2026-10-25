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
    "crash",
)
LOG_LEVELS = ("debug", "info", "warning", "error")


class ConfigError(Exception):
    """Raised when the add-on configuration is missing or invalid."""


DEFAULTS = {
    # Camera: "" (or "auto") means auto-detect at startup — the worker
    # asks Home Assistant for its cameras and watches the one it finds
    # (app/camera_resolve.py). An explicit entity id always wins.
    # load_config() derives the boolean "camera_auto" flag from this.
    "camera_entity": "",
    "scan_interval": 10,
    "analysis_width": 192,
    "motion_threshold": 25,
    "min_blob_area": 120,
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
    # Optional live view override (app/liveview.py): the full RTSP
    # URL of the camera, credentials included, for the panel's live
    # MJPEG view — an advanced override for a smoother picture
    # only. View-only — detection never uses it. Empty (the
    # default) = the live view uses the camera the app already
    # watches through Home Assistant (app/hastream.py), with an
    # honest stills fallback when that stream does not answer.
    # Masked in the add-on form (schema: password) and never
    # logged or exposed by the panel.
    "live_stream_url": "",
    # Camera source (v1.10.2): which camera path detection may
    # use. "frigate" (the default) is today's Frigate-only
    # behaviour — Frigate's latest.jpg and nothing else, no
    # stream, no snapshot, no other camera, ever.
    # "frigate_or_ha" adds the Home Assistant camera path as a
    # fallback, Frigate first: one held-open HA MJPEG stream,
    # then camera_proxy snapshots (configured entity only on
    # a 5xx — the camera is full — the other cameras only
    # when the configured one is missing, a 404; v1.10.3
    # never snapshots while the stream session is held).
    # The Tapo C200's 2-stream limit is still real — the HA
    # path was flaky before (camera_proxy 500s when the slots
    # fill up) — so the panel, the full report and the
    # diagnostics always say which path each frame came from.
    "camera_source": "frigate",
    # Frigate — the default detection source (v1.9.5 first,
    # v1.9.9 auto-detect, v1.9.10 Frigate-only, v1.10.2 adds
    # the opt-in Home Assistant fallback above): the worker
    # fetches Frigate's latest.jpg for this camera first, and
    # only falls back to Home Assistant when camera_source is
    # "frigate_or_ha". Both blank (the default) = auto-detect
    # probes the known Frigate add-on addresses and adopts the
    # camera when Frigate has exactly one, or exactly one
    # credible match to the enclosure camera.
    # These two settings are optional advanced overrides:
    # a camera name with a blank URL means the Home Assistant
    # add-on default (http://ccab4aaf-frigate:5000, filled in
    # by validate_config); a URL without a camera name is
    # valid too — it is probed first, and the camera is
    # filled in by auto-detect. The URL is a plain setting,
    # never a secret.
    "frigate_url": "",
    "frigate_camera": "",
    "max_snapshots": 200,
    "retention_days_observations": 14,
    "retention_days_summaries": 365,
    "retention_days_snapshots": 7,
    "model_path": "",
    "model_sha256": "",
    "labelmap_path": "",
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
    "notify_events": ["camera_offline", "camera_recovered", "crash"],
    # v1.10.0: quiet hours for notifications ("HH:MM", blank =
    # none — both blank or both set, validated below), the
    # cross-frame tracker's grace period, and the continuous
    # feed-zone dwell that counts as a POSSIBLE feeding event.
    "quiet_hours_start": "",
    "quiet_hours_end": "",
    "track_grace_seconds": 30,
    "feeding_settle_seconds": 60,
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

    return validate_config(cfg)


def validate_config(cfg: dict) -> dict:
    """Validate a merged config dict and normalise it in place.

    This is exactly the validation load_config() applies after
    merging the options file over DEFAULTS, factored out so the
    panel's settings writer (app/selfconfig.py) can run a proposed
    save through the SAME checks before anything is written.
    Raises ConfigError on the first problem found.
    """
    entity = str(cfg["camera_entity"]).strip()
    if entity.lower() in ("", "auto"):
        cfg["camera_entity"] = ""
        cfg["camera_auto"] = True
    elif not entity.startswith("camera."):
        raise ConfigError(
            f'camera_entity must be a Home Assistant camera entity id '
            f'like "camera.terrarium" (or blank / "auto" to detect the '
            f'camera automatically), got {entity!r}'
        )
    else:
        cfg["camera_entity"] = entity
        cfg["camera_auto"] = False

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

    cfg["activity_enabled"] = bool(cfg["activity_enabled"])
    cfg["panel_enabled"] = bool(cfg["panel_enabled"])
    cfg["live_stream_url"] = str(cfg["live_stream_url"]).strip()

    # Camera source (v1.10.2): "frigate" (default, Frigate-only
    # as since v1.9.10) or "frigate_or_ha" (Frigate first, Home
    # Assistant camera as fallback). Blank means the default;
    # anything else is rejected, never guessed about.
    camera_source = str(cfg.get("camera_source") or "").strip().lower()
    if camera_source == "":
        camera_source = "frigate"
    if camera_source not in ("frigate", "frigate_or_ha"):
        raise ConfigError(
            "camera_source must be 'frigate' (Frigate only) or "
            "'frigate_or_ha' (Frigate first, Home Assistant "
            f"camera as fallback), got {cfg.get('camera_source')!r}"
        )
    cfg["camera_source"] = camera_source

    # Frigate, the default detection source (v1.9.10 Frigate-only;
    # v1.10.2 adds the opt-in Home Assistant fallback above): a
    # camera name with a blank URL means the Home Assistant
    # add-on default; a URL without a camera name is valid —
    # auto-detect probes that URL first and fills the camera
    # in when Frigate has exactly one (or exactly one
    # credible match); blank + blank probes the known
    # add-on addresses. The URL must be plain http(s), and
    # the camera name a plain Frigate camera name (no path
    # characters, no whitespace).
    frigate_url = str(cfg.get("frigate_url") or "").strip()
    frigate_camera = str(cfg.get("frigate_camera") or "").strip()
    if frigate_camera and not frigate_url:
        from frigate import DEFAULT_BASE_URL
        frigate_url = DEFAULT_BASE_URL
    if frigate_url and not (
            frigate_url.startswith("http://")
            or frigate_url.startswith("https://")):
        raise ConfigError(
            "frigate_url must start with http:// or https://, "
            f"got {frigate_url!r}"
        )
    if frigate_camera and (
            any(ch.isspace() for ch in frigate_camera)
            or any(ch in frigate_camera for ch in "/?#@\\")
            or ".." in frigate_camera):
        raise ConfigError(
            "frigate_camera must be a plain Frigate camera name "
            f"(no slashes or spaces), got {frigate_camera!r}"
        )
    cfg["frigate_url"] = frigate_url
    cfg["frigate_camera"] = frigate_camera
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

    return cfg
