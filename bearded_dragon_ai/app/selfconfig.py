"""Save this add-on's OWN options from the sidebar panel.

Owner decision (2026-10-24, v1.5.2): the panel's Settings section
is a form — the owner edits this app's settings in the sidebar
instead of the add-on's Configuration tab. This amends the panel's
original read-only rule for exactly one write path, fenced in:

- The only thing written is THIS add-on's own options, through
  the Supervisor API for the add-on itself:
  POST /addons/self/options, then POST /addons/self/restart (the
  settings apply at startup, as they always have). Since the
  v1.5.5 hotfix the restart is DEFERRED (~2 seconds, via an
  injectable scheduler): it fires only after the options write
  AND the panel's save response have completed, because an
  immediate restart could cut that response off mid-flight and
  leave the owner staring at a raw browser error. The restart's
  own outcome is logged when it fires; it is no longer part of
  the save's return value.
- Nothing here can reach Home Assistant state or services: no
  /core/api calls, no service calls, no other add-on. Detection-
  only toward the home is untouched.
- The option set is OPTION_KINDS below — the options the
  Supervisor schema (config.yaml) declares. Internal app tuning
  keys are never written.
- Credentials (mqtt_password, live_stream_url): the form's
  password fields start blank; blank on save means KEEP the
  current value, merged here on the server side. A secret value
  therefore never travels to the page, and no option VALUE is
  ever logged — log lines name changed keys only.
- Before anything is written, the merged options run through the
  same validation the app applies at load (config.validate_config,
  the checks behind config.load_config). A validation error means
  nothing is written at all.

Authentication mirrors app/ha_api.py: SUPERVISOR_TOKEN from the
environment, Bearer header, http://supervisor base. The transport
is injectable so tests never touch a network.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request

from config import (  # noqa: E402
    DEFAULTS,
    LOG_LEVELS,
    SOURCE_MODES,
    ConfigError,
    validate_config,
)

log = logging.getLogger("animal_detector.selfconfig")

SUPERVISOR_BASE = "http://supervisor"
OPTIONS_PATH = "/addons/self/options"
RESTART_PATH = "/addons/self/restart"
INFO_PATH = "/addons/self/info"

#: How long after a successful options write the restart fires
#: (v1.5.5): long enough for the panel's save response to reach
#: the browser, short enough to feel immediate.
RESTART_DELAY_SECONDS = 2.0


def _timer_scheduler(delay: float, fn) -> None:
    """Production restart scheduler: a daemon timer thread."""
    timer = threading.Timer(delay, fn)
    timer.daemon = True
    timer.start()

#: The credential options: blank in a save means "keep current".
PASSWORD_KEYS = ("mqtt_password", "live_stream_url", "learn_kaggle_api_key")

#: Explicit clear for a password option: blank cannot mean
#: "clear", because blank means "keep" (above) — a log out
#: that posted a blank key would silently KEEP the key.
#: Posting CLEAR_PASSWORD for a password key writes "".
#: It is only ever used by the panel's log-out path, never
#: as a value a user types, and merge_options converts it
#: to "" — it is never written to options itself.
CLEAR_PASSWORD = "__CLEAR_PASSWORD__"

#: Every editable option and its form kind, in config.yaml order.
#: Kinds: bool, int, float, str, password, port, zone ([float] x4),
#: zones_json (the Zones v2 list as one JSON string, app/config.py),
#: strlist ([str]), log_level (dropdown of config.LOG_LEVELS),
OPTION_KINDS = {
    "pet_name": "str",
    "camera_entity": "str",
    "secondary_camera_entity": "str",
    "secondary_model_path": "str",
    "secondary_model_sha256": "str",
    "scan_interval": "int",
    "analysis_width": "int",
    "motion_enabled": "bool",
    "motion_threshold": "int",
    "min_blob_area": "int",
    "confidence_threshold": "float",
    "basking_zone": "zone",
    "hide_zone": "zone",
    "feed_zone": "zone",
    "zones_json": "zones_json",
    "basking_settle_seconds": "int",
    "moving_motion_threshold": "float",
    "hide_timeout_minutes": "int",
    "activity_enabled": "bool",
    "activity_gap_seconds": "int",
    "snapshot_on_event": "bool",
    "panel_enabled": "bool",
    "show_live_overlays": "bool",
    "show_cage_object_outlines": "bool",
    "source_mode": "source_mode",
    "snapshot_url": "str",
    "http_jpeg_scan_interval": "int",
    "http_jpeg_timeout_seconds": "int",
    "http_jpeg_frozen_seconds": "int",
    "live_stream_url": "password",
    "use_vaapi": "bool",
    "audio_enabled": "bool",
    "audio_threshold": "float",
    "max_snapshots": "int",
    "retention_days_observations": "int",
    "retention_days_summaries": "int",
    "retention_days_snapshots": "int",
    "model_version": "model_version",
    "model_path": "str",
    "model_sha256": "str",
    "labelmap_path": "str",
    "internet_model_path": "str",
    "internet_labelmap_path": "str",
    "internet_model_sha256": "str",
    "use_home_model": "bool",
    "use_internet_model": "bool",
    "learn_backend": "learn_backend",
    "learn_enabled": "bool",
    "learn_kaggle_username": "str",
    "learn_kaggle_api_key": "password",
    "learn_trigger_min_new": "int",
    "learn_trigger_min_boxed": "int",
    "learn_trigger_min_days": "int",
    "learn_time_cap_days": "int",
    "learn_auto_promote": "bool",
    "mqtt_host": "str",
    "mqtt_port": "port",
    "mqtt_use_tls": "bool",
    "mqtt_username": "str",
    "mqtt_password": "password",
    "discovery_prefix": "str",
    "notify_service": "str",
    "notify_events": "strlist",
    "quiet_hours_start": "str",
    "quiet_hours_end": "str",
    "track_grace_seconds": "int",
    "feeding_settle_seconds": "int",
    "log_level": "log_level",
}


#: Dropdown choices for the kinds that render as a <select>
#: in the panel (app/webui.py fieldHtmlFor): log_level,
#: source_mode (v1.12.0: the explicit inference-source choice),
#: and model_version (v1.12.3: the v1/v3 AI model menu).
FIELD_CHOICES = {
    "log_level": list(LOG_LEVELS),
    "source_mode": list(SOURCE_MODES),
    "model_version": ["v1", "v3"],
    "learn_backend": ["kaggle", "local"],
}


def settings_fields() -> list[dict]:
    """Form field descriptors for the panel, in display order."""
    fields = []
    for key, kind in OPTION_KINDS.items():
        field = {"key": key, "kind": kind}
        if kind in FIELD_CHOICES:
            field["choices"] = list(FIELD_CHOICES[kind])
        fields.append(field)
    return fields


def merge_options(current: dict, submitted: dict) -> dict:
    """The complete option set to write: current values overlaid
    with the submitted ones, restricted to OPTION_KINDS.

    Blank password fields keep the current value — the page never
    receives a secret, so a blank can only mean "unchanged".
    Unknown submitted keys are dropped, never written.
    """
    merged = {}
    for key in OPTION_KINDS:
        merged[key] = current.get(key, DEFAULTS.get(key))
    for key, value in submitted.items():
        if key not in OPTION_KINDS:
            continue
        if key in PASSWORD_KEYS and value == CLEAR_PASSWORD:
            merged[key] = ""  # explicit clear (log out), never written as-is
            continue
        if key in PASSWORD_KEYS and (value is None or str(value) == ""):
            continue  # blank password = keep the current value
        merged[key] = value
    return merged


def _supervisor_transport(token, base, timeout):
    """The production transport: (method, path, payload) ->
    (status, body_bytes), mirroring app/ha_api.py's request shape.
    Raises OSError/urllib errors on transport failure."""

    def transport(method, path, payload):
        data = (json.dumps(payload).encode("utf-8")
                if payload is not None else None)
        req = urllib.request.Request(base + path, data=data, method=method)
        if token:
            req.add_header("Authorization", "Bearer " + token)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read()
            except Exception:
                body = b""
            return exc.code, body

    return transport


class SelfConfigWriter:
    """Writes this add-on's own options via the Supervisor API.

    ``current_config`` is the resolved config the app started with;
    after a successful save it is updated to the saved values, so a
    later save's blank-password merge keeps the NEWEST values.
    """

    def __init__(self, current_config: dict, transport=None,
                 token: str | None = None, base: str = SUPERVISOR_BASE,
                 timeout: int = 15, restart_scheduler=None,
                 restart_delay: float = RESTART_DELAY_SECONDS):
        self._current = dict(current_config)
        if transport is None:
            if token is None:
                token = os.environ.get("SUPERVISOR_TOKEN", "")
            transport = _supervisor_transport(
                token, base.rstrip("/"), timeout)
        self._transport = transport
        # Injectable so tests capture the restart instead of
        # waiting on a real timer (v1.5.5 deferred restart).
        self._restart_scheduler = restart_scheduler or _timer_scheduler
        self._restart_delay = float(restart_delay)

    def save(self, submitted: dict) -> tuple[bool, str]:
        """Validate, write, schedule the restart. (ok, message).

        ok is True once the options are written and the restart
        is scheduled — the restart fires ~RESTART_DELAY_SECONDS
        later, after the caller's response has had time to
        reach the browser, and its outcome is logged then. If
        the restart cannot even be scheduled, the message says
        to restart by hand. Validation and write failures
        return ok False and write nothing further.
        """
        merged = merge_options(self._current, submitted)
        full = dict(DEFAULTS)
        full.update(self._current)
        full.update(merged)
        try:
            validated = validate_config(full)
        except ConfigError as exc:
            return False, f"Settings not saved: {exc}"
        payload = {key: validated[key] for key in OPTION_KINDS}
        changed = sorted(
            key for key in OPTION_KINDS
            if payload[key] != self._current.get(key, DEFAULTS.get(key)))
        try:
            status, _body = self._transport(
                "POST", OPTIONS_PATH, {"options": payload})
        except Exception:
            log.error("settings save failed: Supervisor unreachable")
            return False, ("Settings could not be saved: the "
                           "Supervisor could not be reached.")
        if status not in (200, 201):
            log.error(
                "settings save refused by the Supervisor (HTTP %s)",
                status)
            return False, ("Settings could not be saved: the "
                           f"Supervisor returned HTTP {status}.")
        self._current.update(payload)
        log.info(
            "settings saved from the panel; changed keys: %s",
            ", ".join(changed) if changed else "none")

        def _restart():
            # Fires after the save response is away (v1.5.5).
            # The outcome can only be logged — the owner has
            # already been told the app is restarting; if the
            # Supervisor refuses, the log is the honest record
            # and the app simply keeps running on old settings
            # until a manual restart.
            try:
                status, _body = self._transport(
                    "POST", RESTART_PATH, None)
            except Exception:
                log.error(
                    "settings save: deferred restart request failed")
                return
            if status in (200, 201):
                log.info("settings save: deferred restart accepted")
            else:
                log.error(
                    "settings save: deferred restart refused by "
                    "the Supervisor (HTTP %s)", status)

        try:
            self._restart_scheduler(self._restart_delay, _restart)
        except Exception:
            log.error("settings save: restart could not be scheduled")
            return True, "Saved — restart the app to apply."
        return True, ("Settings saved. The app is restarting "
                      "to apply them.")


def _version_key(version: str) -> tuple | None:
    """A dotted version as a tuple of ints, or None if it is not
    plain numeric (an unparsable version is never guessed about)."""
    try:
        return tuple(int(part) for part in str(version).split("."))
    except ValueError:
        return None


def version_newer(latest: str, current: str) -> bool:
    """True only when `latest` is plainly newer than `current`."""
    new, old = _version_key(latest), _version_key(current)
    if new is None or old is None:
        return False
    width = max(len(new), len(old))
    new += (0,) * (width - len(new))
    old += (0,) * (width - len(old))
    return new > old


class UpdateChecker:
    """Is a newer version of this add-on waiting in Home Assistant?

    Reads the app's own add-on info (GET /addons/self/info) through
    the same Supervisor transport as the settings writer, cached
    for at least ten minutes between checks. Home Assistant does
    NOT let an add-on update itself — the Supervisor deliberately
    blocks that — so this only ever READS: the panel shows a banner
    linking to the app's own page in Home Assistant, where the real
    Update button lives. Nothing here calls any update endpoint.

    update_available() returns {"current", "latest", "slug"} only
    when the info call plainly reports a newer version; a missing
    or unreadable field means no banner, never a guess.
    """

    def __init__(self, transport=None, token: str | None = None,
                 base: str = SUPERVISOR_BASE, timeout: int = 15,
                 cache_seconds: float = 600.0, clock=time.monotonic):
        if transport is None:
            if token is None:
                token = os.environ.get("SUPERVISOR_TOKEN", "")
            transport = _supervisor_transport(
                token, base.rstrip("/"), timeout)
        self._transport = transport
        self._cache_seconds = float(cache_seconds)
        self._clock = clock
        self._checked_at: float | None = None
        self._update: dict | None = None

    def update_available(self) -> dict | None:
        now = self._clock()
        if (self._checked_at is not None
                and now - self._checked_at < self._cache_seconds):
            return self._update
        self._checked_at = now
        self._update = self._fetch()
        return self._update

    def _fetch(self) -> dict | None:
        try:
            status, body = self._transport("GET", INFO_PATH, None)
        except Exception:
            return None
        if status != 200:
            return None
        try:
            info = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        data = info.get("data") if isinstance(info, dict) else None
        if not isinstance(data, dict):
            data = info if isinstance(info, dict) else {}
        current = str(data.get("version") or "")
        latest = str(data.get("version_latest") or "")
        if not current or not latest:
            return None
        if not version_newer(latest, current):
            return None
        return {
            "current": current,
            "latest": latest,
            "slug": str(data.get("slug") or ""),
        }
