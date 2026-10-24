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
    "basking_settle_seconds": 120,
    "moving_motion_threshold": 0.02,
    "hide_timeout_minutes": 30,
    # Activity tracking (zone/session history, app/activity.py). Off by
    # default: presence behaviour is unchanged until it is switched on.
    "activity_enabled": False,
    "activity_gap_seconds": 300,
    "temperature_entity": "",
    "humidity_entity": "",
    "snapshot_on_event": True,
    # Read-only sidebar panel (app/webui.py), served via Home Assistant
    # Ingress only — no host port is published. panel_port must match
    # config.yaml's ingress_port.
    "panel_enabled": True,
    "panel_port": 8099,
    # Optional live view (app/liveview.py): the full RTSP URL of the
    # camera, credentials included, for the panel's live MJPEG view.
    # View-only — detection never uses it. Empty = latest-frame view
    # only. Masked in the add-on form (schema: password) and never
    # logged or exposed by the panel.
    "live_stream_url": "",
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
    "crash_log_dir": "/share/animal_detector/logs",
    "activity_db_path": "/share/animal_detector/activity.db",
    "log_level": "info",
}


def _validate_zone(name: str, value) -> list:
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

    if not 2 <= int(cfg["scan_interval"]) <= 3600:
        raise ConfigError("scan_interval must be between 2 and 3600 seconds")

    if not 0 <= int(cfg["frozen_frame_seconds"]) <= 86400:
        raise ConfigError(
            "frozen_frame_seconds must be between 0 and 86400 seconds")

    cfg["activity_enabled"] = bool(cfg["activity_enabled"])
    cfg["panel_enabled"] = bool(cfg["panel_enabled"])
    cfg["live_stream_url"] = str(cfg["live_stream_url"]).strip()
    if not 30 <= int(cfg["activity_gap_seconds"]) <= 3600:
        raise ConfigError(
            "activity_gap_seconds must be between 30 and 3600 seconds")

    for key in ("temperature_entity", "humidity_entity"):
        value = str(cfg[key]).strip()
        if value and "." not in value:
            raise ConfigError(
                f"{key} must be a Home Assistant entity id like "
                f"'sensor.terrarium_temperature', got {value!r}"
            )
        cfg[key] = value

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

    return cfg
