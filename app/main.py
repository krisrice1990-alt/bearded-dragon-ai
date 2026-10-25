"""Animal Detector add-on worker — headless, outbound-only.

Loop (every ``scan_interval`` seconds):
  1. Get one JPEG frame — Frigate first (Worker._fetch_frame):
     ``GET {base}/api/{camera}/latest.jpg`` for the selected
     Frigate camera — Frigate already holds a stream open, so
     its frame costs the camera no new session. In the default
     "frigate" mode (camera_source, Frigate-only since v1.9.9)
     there is NO fallback: no Home Assistant snapshot, no
     held-open MJPEG stream, no other camera. In
     "frigate_or_ha" mode (v1.10.2, opt-in) a Frigate failure
     falls through to the Home Assistant camera: one held-open
     MJPEG stream, then camera_proxy snapshots. When no source
     can serve a valid frame, the cycle counts as a camera
     failure (presence is NOT published from a missing frame,
     and the panel reports the Frigate status plainly) and the
     next cycle retries with bounded backoff (10s -> 20s ->
     40s ... capped at 60s). When no camera name is configured,
     the worker discovers Frigate at startup and again (at most
     every 30 minutes) while no camera is adopted, so a Frigate
     installed later is picked up without a restart — and
     adopts a camera only when Frigate has exactly one, or
     exactly one credible match to the enclosure camera
     (app/frigate.py match_camera), never guessing between
     several.
  2. Run the FULL frame through the detector (user's ONNX model, or the
     motion fallback). No motion gate: a motionless animal still counts.
  3. Publish presence per class via MQTT discovery (binary_sensor +
     last-seen sensor, retained, Last-Will availability).
  4. If the model's best candidate was a near-miss, save the frame for
     relabeling (the retrain loop hook).
  5. If activity tracking is enabled (``activity_enabled``), feed the
     best detection's centre to the zone/session tracker
     (app/activity.py) and publish the activity sensors; the tracker
     is None otherwise and presence behaviour is unchanged.
  6. Camera health: consecutive fetch failures are counted — at 3 in
     a row a camera-offline bout opens (and, if configured, the
     ``camera_offline`` notification fires once); the first success
     after a bout sends ``camera_recovered``. A frame that stays
     byte-identical for ``frozen_frame_seconds`` marks the camera
     stale: the tracker is then fed as if the camera were down
     (time counts unknown) and ``camera_stale`` can notify once per
     bout, while presence keeps publishing from the frozen frame.

This process opens NO listening sockets and accepts NO inbound
connections — every connection is one it initiates. Service calls to
Home Assistant stay restricted to `notify` by app/ha_api.py.

A fatal crash is written as a timestamped report to the crash log
directory (default /share/animal_detector/logs, kept across restarts)
before the process exits; on the next start the newest report is
surfaced in the log and, if a notify service is configured with the
`crash` event enabled, sent as a Home Assistant notification. The
Supervisor watchdog (config.yaml) restarts the add-on after a crash.

Run as ``python3 -u /app/main.py`` (see run.sh).
"""
from __future__ import annotations

import hashlib
import io
import logging
import os
import sys
import time
import traceback
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from activity import ActivityTracker  # noqa: E402
from camera_resolve import CameraResolveError, resolve_camera_entity  # noqa: E402
from config import ConfigError, load_config  # noqa: E402
from detector import make_detector  # noqa: E402
from diagnostics import AlertDedup, in_quiet_hours, run_checks  # noqa: E402
from frigate import (FrigateError, FrigateLive, auto_detect,  # noqa: E402
                    fetch_latest_jpeg, match_camera,
                    test_connection as frigate_test_connection)
from tracker import SpikeTracker  # noqa: E402
from ha_api import CameraUnavailable, HAError, HomeAssistantAPI  # noqa: E402
from hastream import HaCameraStream  # noqa: E402
from liveview import LiveView  # noqa: E402
from model_download import ModelDownloader  # noqa: E402
from mqtt_pub import MqttError, MqttPublisher, resolve_mqtt_settings  # noqa: E402
from selfconfig import SelfConfigWriter, UpdateChecker, settings_fields  # noqa: E402
from uncertain import UncertainFrameCollector  # noqa: E402
from webui import PanelServer, PanelState  # noqa: E402

log = logging.getLogger("animal_detector")

# Near-live scanning checks the camera every few seconds; presence is
# republished on CHANGE, plus a heartbeat refresh of the retained state
# at least this often, so fast scanning never floods MQTT or HA history.
HEARTBEAT_SECONDS = 60.0

# Startup wait for the MQTT broker: resolution + connect are retried
# on this cadence for this long before startup gives up (see
# connect_mqtt_publisher). Module-level so tests can shrink them
# instead of waiting ten real minutes.
MQTT_WAIT_SECONDS = 600.0
MQTT_RETRY_SECONDS = 30.0

# Config keys whose values are credentials. The sidebar panel lists
# settings for the owner, but these are shown as "set" / "not set"
# only — the values never reach the panel (panel_settings below).
PANEL_SECRET_KEYS = ("mqtt_password", "live_stream_url")


MAX_CRASH_LOGS = 20


def write_crash_log(directory: str, exc: BaseException, keep: int = MAX_CRASH_LOGS):
    """Write a timestamped crash report and prune old ones. Best-effort:
    returns the report path, or None if the directory is unwritable."""
    try:
        os.makedirs(directory, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime())
        path = os.path.join(directory, f"crash_{stamp}.log")
        body = "".join(
            traceback.format_exception(type(exc), exc, exc.__traceback__)
        )
        with open(path, "w") as fh:
            fh.write(f"Animal Detector crash at {stamp}\n\n{body}")
        files = sorted(
            (
                os.path.join(directory, f)
                for f in os.listdir(directory)
                if f.startswith("crash_")
            ),
            key=os.path.getmtime,
        )
        for old in files[: max(0, len(files) - keep)]:
            os.unlink(old)
        return path
    except OSError:
        return None


def unreported_crash_logs(directory: str) -> list[str]:
    """Crash reports not yet surfaced (reported ones gain a suffix)."""
    try:
        return sorted(
            os.path.join(directory, f)
            for f in os.listdir(directory)
            if f.startswith("crash_") and f.endswith(".log")
        )
    except OSError:
        return []


def mark_crash_reported(path: str) -> None:
    try:
        os.replace(path, path + ".reported")
    except OSError:
        pass


def report_previous_crashes(config: dict, ha) -> None:
    """Surface crash reports left by previous runs: always in the log,
    plus a Home Assistant notification when one is configured for the
    `crash` event. Reports stay on disk afterwards (renamed .reported).
    """
    directory = str(config.get("crash_log_dir", "/share/animal_detector/logs"))
    pending = unreported_crash_logs(directory)
    if not pending:
        return
    for path in pending:
        log.warning("previous crash log found: %s", path)
    service = str(config.get("notify_service", "")).strip()
    events = config.get("notify_events") or []
    if service and "crash" in events:
        newest = pending[-1]
        try:
            with open(newest) as fh:
                detail = fh.read()[-1200:]
        except OSError:
            detail = "(could not read the crash log file)"
        try:
            ha.notify(
                service,
                "Animal Detector crashed",
                f"A previous run crashed. Newest crash log: {newest}\n\n{detail}",
            )
        except Exception:
            log.exception("crash notification failed")
    for path in pending:
        mark_crash_reported(path)


def _frame_array(jpeg_bytes: bytes, analysis_width: int):
    """JPEG bytes -> numpy RGB array downscaled to analysis_width."""
    import numpy as np
    from PIL import Image

    img = Image.open(io.BytesIO(jpeg_bytes)).convert("RGB")
    if analysis_width and img.width > analysis_width:
        h = max(1, round(img.height * analysis_width / img.width))
        img = img.resize((analysis_width, h))
    return np.asarray(img)


class Worker:
    """One poll cycle, factored for testability (run_once)."""

    def __init__(self, config: dict, ha, detector, publisher, collector,
                 tracker=None, panel=None, stream=None,
                 on_frigate_adopted=None, frigate_auto_detect=None,
                 frigate_reprobe_seconds=1800.0):
        self.config = config
        self.ha = ha
        self.detector = detector
        self.publisher = publisher
        self.collector = collector
        self.tracker = tracker
        self.panel = panel
        # Frigate auto-detect callback (v1.9.9): main() passes a
        # callable (base_url, camera) that swaps the panel's live
        # view to Frigate when adoption happens mid-run. None in
        # tests and in any caller that does not own a panel.
        self._on_frigate_adopted = on_frigate_adopted
        # Injectable discovery (tests pass a fake; production
        # uses app/frigate.py auto_detect). The reprobe gap is
        # injectable for the same reason.
        self._frigate_auto_detect = frigate_auto_detect or auto_detect
        self._frigate_reprobe_seconds = float(frigate_reprobe_seconds)
        # Camera source (v1.10.2): "frigate" (default) keeps
        # Frigate-only detection — the worker NEVER reads
        # frames from the held-open MJPEG stream or a
        # camera_proxy snapshot. "frigate_or_ha" adds the Home
        # Assistant camera path as a fallback, Frigate first:
        # one held-open MJPEG stream (self.stream, acquired
        # once and held while Frigate is down, released the
        # moment Frigate answers again so the Tapo stream slot
        # is freed), then camera_proxy snapshots. The `stream`
        # argument is kept in both modes so existing callers
        # keep constructing the same way; in frigate mode
        # detection ignores it entirely — the shared stream
        # belongs to the panel's live view, which is a view,
        # never a detection source.
        self.stream = stream
        self._camera_source = str(
            config.get("camera_source") or "frigate").strip().lower() \
            or "frigate"
        self._ha_fallback = self._camera_source == "frigate_or_ha"
        # Detection's hold on the shared stream (ha mode only):
        # True while detection has acquired it. The panel's live
        # view holds its own acquires on the same object.
        self._detection_stream_held = False
        # Which path the last good frame actually came from:
        # "frigate" / "stream" / "snapshot", None before the
        # first good frame. Diagnostics and the panel report
        # this, never a guess.
        self._last_frame_source: str | None = None
        # Frigate frame source: the ONLY detection source.
        # A blank URL was already defaulted to the Home
        # Assistant add-on address by validate_config.
        self._frigate_url = str(config.get("frigate_url") or "").strip()
        self._frigate_camera = str(
            config.get("frigate_camera") or "").strip()
        # Frigate auto-detect (v1.9.9): an explicit camera name
        # always wins and is never re-probed. Otherwise the
        # worker probes the known Frigate add-on addresses at
        # startup (below) and adopts a camera only when
        # Frigate has exactly one, or exactly one credible
        # match to the enclosure camera (match_camera) —
        # several cameras are recorded in _frigate_discovered
        # and never guessed. _frigate_auto marks an adopted
        # camera (as opposed to a configured one);
        # _frigate_probed records that a probe has happened at
        # all, so the panel and the full report can tell
        # "looked, nothing there" from "never looked";
        # _frigate_found_url is the base URL of the Frigate
        # the last probe actually reached (None when none
        # answered); _frigate_last_probe_at (monotonic) gates
        # the lazy re-probe in _fetch_frame.
        self._frigate_explicit = bool(self._frigate_camera)
        self._frigate_auto = False
        self._frigate_discovered: list[str] = []
        self._frigate_probed = False
        self._frigate_found_url: str | None = None
        self._frigate_last_probe_at = 0.0
        # Frigate health (v1.9.10): consecutive failed frame
        # fetches, the last failure (message + kind, from
        # FrigateError), whether a frame ever arrived, and
        # when the last good frame arrived. The panel status
        # and the full report are built from these — never
        # from a guess. Reset on every good frame.
        self._frigate_consec_failures = 0
        self._frigate_last_error: str | None = None
        self._frigate_last_error_kind: str | None = None
        self._frigate_had_frame = False
        self._frigate_last_frame_at: str | None = None
        self._camera_labels_cache: list[tuple[str, str | None]] | None = None
        if not self._frigate_explicit:
            self._probe_frigate()
        self._panel_conf: dict = {}
        self._activity_published: dict[str, tuple] = {}
        self.threshold = float(config.get("confidence_threshold", 0.45))
        self.low = float(config.get("uncertainty_low", 0.20))
        self.entity = config["camera_entity"]
        self.classes: list[str] = list(getattr(detector, "class_names", ()) or ())
        if not self.classes:
            self.classes = ["motion"] if detector.mode == "motion" else ["class_0"]
            if detector.mode == "model":
                log.warning(
                    "model has no class names (no labelmap file, no ONNX "
                    "metadata); publishing as class_0 — set labelmap_path"
                )
        self._last_seen: dict[str, str] = {}
        self._published: dict[str, tuple] = {}
        self._last_publish_at = 0.0
        self.heartbeat = float(config.get("heartbeat_interval", HEARTBEAT_SECONDS))
        # Camera-health state: consecutive-failure bout tracking,
        # frozen-frame (stale image) detection, diagnostic counters.
        self.offline_threshold = 3
        self._consec_failures = 0
        self._offline_bout_open = False
        self._last_fetch_ok = True
        self.frozen_seconds = float(
            config.get("frozen_frame_seconds", 600))
        self._last_frame_hash: str | None = None
        self._frame_streak_start: float | None = None
        self._stale = False
        self._last_frame_iso: str | None = None
        self._failures_date: str | None = None
        self._failures_today = 0
        # Last camera fetch error, verbatim (v1.9.3): the panel
        # and the full report show WHY the camera is down
        # ("camera_proxy ... returned HTTP 500") instead of just
        # that it is offline. Cleared on the next good frame.
        self._last_camera_error: str | None = None
        self._diag_signature: tuple | None = None
        # Activity CSV export + db backup triggers (tracker only).
        self._export_started = False
        self._export_marker: str | None = None
        self.snapshot_on_event = bool(config.get("snapshot_on_event", True))
        self.snapshot_dir = str(
            config.get("snapshot_dir", "/share/animal_detector/snapshots")
        )
        self.max_snapshots = int(config.get("max_snapshots", 200))

        # v1.10.0: cross-frame tracker (one track — Spike), alert
        # dedup, Frigate-state history, inference reuse, diagnostics.
        # The tracker is one track for the bearded dragon only;
        # the zone tracker below stays the source of zone truth.
        self.spike_tracker = SpikeTracker(config)
        self._alert_dedup = AlertDedup(cooldown_s=3600.0)
        self._source_history: list[dict] = []
        self._last_source: str | None = None
        self._last_source_reason: str | None = None
        self._last_inference_hash: str | None = None
        self._last_inference: list | None = None
        self._inference_reused: int = 0
        self._inference_runs: int = 0
        self._last_detection_at: str | None = None
        # Frigate reachability as last seen (for diagnostics):
        # True after a good frame, False after a failed fetch,
        # None before the first fetch attempt.
        self._frigate_reachable: bool | None = None
        self._frigate_error: str | None = None

    def _camera_labels(self) -> list[tuple[str, str | None]]:
        """(entity_id, friendly_name) for Home Assistant cameras.

        Used ONLY to match Frigate camera names to the
        enclosure camera (match_camera). Best-effort and
        cached: a list call that fails yields just the
        configured entity, and a friendly name that cannot
        be read is None — matching then falls back to the
        entity slug alone. Never raises, never invents a
        camera. The entity id is never assumed to equal a
        Frigate camera name; it is only a comparison label.
        """
        if self._camera_labels_cache is not None:
            return self._camera_labels_cache
        labels: list[tuple[str, str | None]] = []
        list_cameras = getattr(self.ha, "list_camera_entities", None)
        cameras: list[str] = []
        if callable(list_cameras):
            try:
                cameras = list(list_cameras() or [])
            except Exception:
                cameras = []
        if not cameras:
            cameras = [self.entity]
        get_state = getattr(self.ha, "get_state", None)
        for entity_id in cameras:
            friendly = None
            if callable(get_state):
                try:
                    state = get_state(entity_id) or {}
                    attrs = state.get("attributes") or {}
                    friendly = attrs.get("friendly_name")
                except Exception:
                    friendly = None
            labels.append((entity_id, friendly))
        self._camera_labels_cache = labels
        return labels

    def _probe_frigate(self) -> bool:
        """One auto-detect probe; adopt a camera, or record why not.

        Tries the configured URL first, then the known Frigate
        add-on addresses (app/frigate.py auto_detect). Returns
        True only when a camera was adopted:
        - exactly one camera in Frigate -> adopt it;
        - several cameras -> adopt exactly one credible match
          to the enclosure camera (match_camera); several
          matches, or none, are recorded and NOT guessed;
        - no cameras -> nothing to adopt (Camera not found);
        - no Frigate answering -> nothing changes.
        Never raises: discovery is best-effort, and a probe
        that fails simply means "no Frigate yet". Records the
        attempt time so the lazy re-probe in _fetch_frame
        knows when to try again.
        """
        self._frigate_last_probe_at = time.monotonic()
        self._frigate_probed = True
        try:
            base_url, names = self._frigate_auto_detect(
                self._frigate_url or None)
        except Exception as exc:
            log.warning("Frigate auto-detect failed: %s", exc)
            self._frigate_discovered = []
            self._frigate_found_url = None
            return False
        if base_url is None:
            self._frigate_discovered = []
            self._frigate_found_url = None
            return False
        self._frigate_found_url = base_url
        self._frigate_discovered = list(names)
        if not names:
            log.info(
                "Frigate found at %s but it lists no cameras — "
                "add the camera to Frigate's config", base_url)
            return False
        if len(names) == 1:
            return self._adopt_frigate(base_url, names[0])
        matched, matched_names = match_camera(
            names, self._camera_labels())
        if matched is not None:
            log.info(
                "Frigate found at %s with %d cameras; %r matches "
                "the enclosure camera — adopting it",
                base_url, len(names), matched)
            return self._adopt_frigate(base_url, matched)
        log.info(
            "Frigate found at %s with %d cameras (%s) — no "
            "unique match to the enclosure camera; not "
            "guessing — set frigate_camera to pick one",
            base_url, len(names), ", ".join(names))
        return False

    def rediscover_frigate(self) -> tuple[bool, str]:
        """Force one discovery probe now (panel retry button).

        Ignores the 30-minute re-probe gap. Returns
        (ok, message) for the panel: an explicit camera needs
        no discovery; an already-adopted camera needs none
        either; otherwise the probe runs and the message says
        what it found, in the panel's plain words.
        """
        if self._frigate_explicit:
            return (False,
                    "Frigate camera is set explicitly — clear "
                    "frigate_camera to use auto-discovery.")
        if self._frigate_auto:
            return (True,
                    f"Already using Frigate camera "
                    f"{self._frigate_camera} — no change.")
        self._frigate_last_probe_at = 0.0
        adopted = self._probe_frigate()
        if adopted:
            return (True,
                    f"Found Frigate camera {self._frigate_camera} — "
                    f"detection is using Frigate now.")
        status = self.frigate_status()
        if status.startswith("Multiple possible cameras"):
            names = ", ".join(self._frigate_discovered)
            return (False,
                    f"Frigate found {len(self._frigate_discovered)} "
                    f"cameras ({names}) — set frigate_camera to "
                    f"pick one.")
        if status == "Camera not found":
            return (False,
                    "Frigate answered but lists no cameras — add "
                    "the camera to Frigate's config.")
        return (False,
                "Frigate not found — still discovering; check "
                "that Frigate is installed and running.")

    def _adopt_frigate(self, base_url: str, camera: str) -> bool:
        """Adopt one discovered Frigate camera as the frame source.

        Sets the effective URL/camera and marks the adoption,
        then tells main() through the adoption callback, so
        the panel's live view can switch to Frigate too. The
        callback is best-effort: a failure there never breaks
        detection.
        """
        self._frigate_url = str(base_url).strip()
        self._frigate_camera = str(camera).strip()
        self._frigate_auto = True
        log.info(
            "Frigate auto-detected: camera %r at %s — Frigate "
            "is now the first detection source%s",
            self._frigate_camera, self._frigate_url,
            "" if self._ha_fallback else
            " (and the only one — camera_source is frigate)")
        if self._on_frigate_adopted is not None:
            try:
                self._on_frigate_adopted(
                    self._frigate_url, self._frigate_camera)
            except Exception:
                log.exception(
                    "Frigate adoption callback failed (detection "
                    "is unaffected)")
        return True

    def frigate_status(self) -> str:
        """The Frigate connection status, in the panel's words.

        Exactly one of: "Discovering Frigate" (no Frigate
        found yet — discovery keeps retrying), "Connecting to
        Frigate" (a camera is selected but no frame has
        arrived yet), "Connected — receiving frames",
        "Frigate unavailable — retrying" (a selected camera
        whose frames keep failing), "Camera not found"
        (Frigate answered but lists no cameras, or the
        selected camera is not in Frigate), "Multiple
        possible cameras — selection required" (several
        cameras, no unique match), "Invalid frame received"
        (Frigate answered with bytes that are not a JPEG),
        "Authentication or permission error" (Frigate
        refused the request, HTTP 401/403).
        """
        if self._frigate_auto or self._frigate_explicit:
            if not self._frigate_had_frame \
                    and self._frigate_consec_failures == 0 \
                    and self._frigate_last_error is None:
                return "Connecting to Frigate"
            if self._frigate_had_frame \
                    and self._frigate_consec_failures == 0:
                return "Connected — receiving frames"
            kind = self._frigate_last_error_kind
            if kind == "invalid_frame":
                return "Invalid frame received"
            if kind == "auth":
                return "Authentication or permission error"
            if kind == "not_found":
                return "Camera not found"
            return "Frigate unavailable — retrying"
        if not self._frigate_probed or self._frigate_found_url is None:
            return "Discovering Frigate"
        if not self._frigate_discovered:
            return "Camera not found"
        if len(self._frigate_discovered) > 1:
            return "Multiple possible cameras — selection required"
        return "Connecting to Frigate"

    def _frigate_panel_state(self) -> dict:
        """The Frigate outcome, for panel.update() calls."""
        return {
            "camera_source": self._camera_source,
            "frigate_auto": self._frigate_auto,
            "frigate_discovered": list(self._frigate_discovered),
            "frigate_camera": self._frigate_camera,
            "frigate_url": self._frigate_url,
            "frigate_probed": self._frigate_probed,
            "frigate_status": self.frigate_status(),
            "frigate_last_frame_at": self._frigate_last_frame_at,
            "frigate_failures": self._frigate_consec_failures,
            "frigate_last_error": self._frigate_last_error,
        }

    def _note_source_change(self, status: str,
                            reason: str | None = None) -> None:
        """Record + log every Frigate-state change, never silently.

        Rebased (v1.10.0 on Frigate-only 1.9.10): the history
        tracks Frigate connection states — the plain-words
        values from frigate_status() — not frame-source
        switches, because Frigate is the only detection
        source and there is nothing to switch to. The first
        state of a run is recorded too (from "none").
        v1.10.2: in "frigate_or_ha" mode the history tracks
        the frame source instead — "frigate" / "stream" /
        "snapshot" / "no frame" — because that is what the
        owner needs to see changing; the Frigate connection
        state is still reported per cycle in the panel and
        the full report. Callers pass the right vocabulary
        for the mode; this method only dedups and records.
        """
        if status == self._last_source:
            return
        entry = {
            "at": datetime.now().astimezone().isoformat(),
            "from": self._last_source,
            "to": status,
            "reason": reason or self._last_source_reason or "status changed",
        }
        self._source_history.append(entry)
        self._source_history = self._source_history[-20:]
        log.info("frigate status changed: %s -> %s (%s)",
                 entry["from"], status, entry["reason"])
        self._last_source = status

    def test_frigate_connection(self) -> dict:
        """Test the configured Frigate connection (panel button).

        No adoption, no source switch — frigate.test_connection
        only probes /api/config and latest.jpg and reports.
        """
        return frigate_test_connection(
            self._frigate_url, self._frigate_camera)

    def diagnostics_state(self) -> dict:
        """Facts the diagnostics checks need, as known right now."""
        import shutil
        free_mb = None
        try:
            free_mb = shutil.disk_usage("/share").free / (1024 * 1024)
        except Exception:
            free_mb = None
        model_path = str(self.config.get("model_path") or "")
        model_loaded = getattr(self.detector, "mode", "") == "model"
        sha_matches = None
        if model_loaded and model_path:
            try:
                import hashlib as _hashlib
                digest = _hashlib.sha256()
                with open(model_path, "rb") as fh:
                    for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                        digest.update(chunk)
                from webui import EXPECTED_SHA256
                sha_matches = digest.hexdigest() == EXPECTED_SHA256
            except Exception:
                sha_matches = None
        return {
            "frigate_url": self._frigate_url,
            "frigate_camera": self._frigate_camera,
            "frigate_reachable": self._frigate_reachable,
            "frigate_error": self._frigate_error,
            # Which camera path detection may use, and which
            # path the last good frame actually came from
            # ("frigate" / "stream" / "snapshot", None before
            # the first good frame). Diagnostics words its
            # Frigate check from the mode, so a missing Frigate
            # is a warning in ha mode, not a failure.
            "camera_source": self._camera_source,
            "frame_source": self._last_frame_source,
            "frame_at": (self._frigate_last_frame_at
                         or self._last_frame_iso),
            "stale": self._stale,
            "camera_ok": self._last_fetch_ok,
            "camera_error": self._last_camera_error,
            "model_loaded": model_loaded,
            "model_path": model_path,
            "model_sha_matches": sha_matches,
            "last_detection_at": self._last_detection_at,
            "mqtt_connected": None,
            "storage_free_mb": free_mb,
            "storage_path": "/share",
            "activity_enabled": bool(self.config.get("activity_enabled")),
            "activity_db_ok": self.tracker is not None,
        }

    def run_diagnostics(self) -> dict:
        """Run all checks; returns {checks, summary, at}."""
        checks = run_checks(self.diagnostics_state())
        from diagnostics import diagnostics_summary
        return {"checks": checks,
                "summary": diagnostics_summary(checks),
                "at": datetime.now().astimezone().isoformat()}

    def _update_frigate_status(self) -> None:
        """Record the Frigate status after a good frame.

        frigate_status() is computed from the health fields
        (_frigate_had_frame, _frigate_consec_failures,
        _frigate_last_error_kind), so there is nothing to
        recompute — this records the state change in the
        history. The panel itself is updated by run_once
        through _frigate_panel_state(). In "frigate_or_ha"
        mode the history tracks the frame source instead
        (run_once records it), so this is a no-op there —
        a good Frigate frame must not insert a Frigate-status
        entry into a frame-source history.
        """
        if self._ha_fallback:
            return
        self._note_source_change(
            self.frigate_status(), reason="Frigate answered latest.jpg")

    def _release_detection_stream(self) -> None:
        """Release detection's hold on the shared HA stream.

        Frees the Tapo stream slot the moment Frigate answers
        again (or the stream itself fails). A no-op when
        detection holds nothing — in frigate mode, and in ha
        mode before the first fallback. The panel's live view
        holds its own acquires on the same stream object, so
        releasing detection's hold never stops a viewer.
        """
        if not self._detection_stream_held:
            return
        self._detection_stream_held = False
        if self.stream is None:
            return
        try:
            self.stream.release()
        except Exception:
            log.debug("releasing detection stream hold failed",
                      exc_info=True)

    def _fetch_frame_from_ha(self):
        """One frame from Home Assistant — the ha-mode fallback.

        Only ever called when camera_source is "frigate_or_ha"
        and Frigate could not serve a frame this cycle:
        (1) the ONE held-open MJPEG stream (HaCameraStream) —
        acquired once and held while Frigate is down, so the
        camera pays one stream slot, not one per cycle; a
        failed stream releases the hold and falls through; a
        merely stale stream takes NO snapshot while its
        session is held (v1.10.3 — snapshotting while
        streaming is what saturates the camera's 2-stream
        limit);
        (2) camera_proxy snapshots — the configured entity
        only on a 5xx (the camera is full; the other cameras
        would hit the same full camera), the other cameras
        Home Assistant knows about only when the configured
        one is missing (404). No retry into saturation.
        Returns (jpeg_bytes, "stream"|"snapshot", entity_id).
        Raises HAError when every HA path failed too — the
        message names what was tried, so the panel can say so
        instead of guessing.
        """
        stream = self.stream
        if stream is not None:
            if not self._detection_stream_held:
                try:
                    acquired = stream.acquire()
                except Exception:
                    acquired = False
                if acquired:
                    self._detection_stream_held = True
            if self._detection_stream_held:
                try:
                    frame, _seq = stream.latest()
                    stream_ok = stream.ok()
                except Exception:
                    frame, stream_ok = None, False
                if frame is not None and stream_ok:
                    self._last_frame_source = "stream"
                    return frame, "stream", self.entity
                # Held but no fresh frame: a failed stream
                # releases the hold (it cools down and can be
                # re-acquired later); a merely stale one keeps
                # its hold and may recover on its own.
                try:
                    failed = stream.failed()
                except Exception:
                    failed = False
                if failed:
                    self._release_detection_stream()
                else:
                    # v1.10.3: the stream session is still held
                    # (stale, not dead). Snapshotting now would
                    # open a second session on the same Tapo
                    # sub-stream while the stream session is
                    # alive — the pattern that saturates the
                    # camera's 2-stream limit. No snapshot this
                    # cycle: the stream may recover on its own,
                    # and the stall detector marks it failed
                    # soon enough for snapshots to take over.
                    raise HAError(
                        "Home Assistant camera stream is stale "
                        "(no fresh frame) and no snapshot was "
                        "taken while the stream session is held")
        # Snapshots — only reached when NO stream session is
        # held (a held stale stream raised above instead of
        # snapshotting). The fetch function is looked up, not
        # assumed: a Home Assistant client without one cannot
        # serve snapshots, and that is a plain error, never a
        # crash in the scan cycle.
        fetch_snapshot = getattr(self.ha, "fetch_snapshot", None)
        if fetch_snapshot is None:
            raise HAError(
                "Home Assistant camera fetch is not available "
                "in this run — no snapshot path to fall back to")
        # v1.10.3: a 5xx means the camera is saturated, so only
        # the configured entity is tried — the other cameras
        # would hit the same full camera with more sessions.
        # Only a 404 (that entity is gone) earns a try of the
        # other cameras Home Assistant knows about.
        try:
            jpeg = fetch_snapshot(self.entity)
        except CameraUnavailable as exc:
            last_error: Exception | None = exc
            try:
                others = [c for c in
                          (self.ha.list_camera_entities() or [])
                          if c != self.entity]
            except Exception:
                others = []
            for entity in sorted(others):
                try:
                    jpeg = fetch_snapshot(entity)
                except CameraUnavailable as exc2:
                    last_error = exc2
                    continue
                except HAError:
                    # Another camera failing any other way is
                    # saturation again, not a missing entity.
                    raise
                self._last_frame_source = "snapshot"
                return jpeg, "snapshot", entity
            raise HAError(
                "Home Assistant camera "
                + (f"{self.entity} (and {len(others)} other "
                   f"camera(s))" if others else self.entity)
                + " could not serve a frame"
                + (f": {last_error}" if last_error is not None else ""))
        self._last_frame_source = "snapshot"
        return jpeg, "snapshot", self.entity

    def _fetch_frame(self):
        """One frame — Frigate first, Home Assistant when allowed.

        ``GET {base}/api/{camera}/latest.jpg`` for the
        selected Frigate camera is always tried first. In
        the default "frigate" mode there is no fallback: no
        Home Assistant snapshot, no held-open MJPEG stream,
        no other camera — a Frigate failure raises HAError
        and the cycle counts as a camera failure. In
        "frigate_or_ha" mode a Frigate failure (or no Frigate
        camera selected yet) falls through to the Home
        Assistant chain (_fetch_frame_from_ha): one held-open
        stream, then camera_proxy snapshots. A stale Frigate
        frame is caught the same way as any frozen picture:
        the worker's no-change staleness check. Raises
        HAError when no source could serve a frame — the
        cycle then counts as a camera failure and detection
        publishes nothing, instead of pretending a frame was
        processed. A successful fetch resets the Frigate
        failure count (bounded backoff resets with it) and
        records the frame time.
        Returns (jpeg_bytes, "frigate"|"stream"|"snapshot",
        entity_id). Single-threaded by construction: run_once
        is the only caller and the worker loop is sequential,
        so frame requests can never overlap.
        """
        # Lazy re-probe (v1.9.9): no camera adopted yet and the
        # last probe was over the reprobe gap ago — a Frigate
        # installed (or started) after this app booted is
        # picked up without a restart. An explicit camera
        # never re-probes, and a probe that already adopted
        # never runs again.
        if not self._frigate_explicit and not self._frigate_auto:
            if (time.monotonic() - self._frigate_last_probe_at
                    >= self._frigate_reprobe_seconds):
                self._probe_frigate()
        frigate_error: Exception | None = None
        if self._frigate_camera:
            try:
                jpeg = fetch_latest_jpeg(
                    self._frigate_url, self._frigate_camera)
            except FrigateError as exc:
                self._frigate_consec_failures += 1
                self._frigate_last_error = str(exc)
                self._frigate_last_error_kind = getattr(
                    exc, "kind", "unavailable")
                self._frigate_reachable = False
                self._frigate_error = str(exc)
                frigate_error = exc
            except Exception as exc:  # defensive: never a fake frame
                self._frigate_consec_failures += 1
                self._frigate_last_error = str(exc)
                self._frigate_last_error_kind = "unavailable"
                self._frigate_reachable = False
                self._frigate_error = str(exc)
                frigate_error = exc
            else:
                self._frigate_consec_failures = 0
                self._frigate_last_error = None
                self._frigate_last_error_kind = None
                self._frigate_reachable = True
                self._frigate_error = None
                self._frigate_had_frame = True
                self._frigate_last_frame_at = (
                    datetime.now().astimezone().isoformat())
                self._update_frigate_status()
                # Frigate is back: free the Tapo stream slot
                # detection was holding while it was down.
                self._release_detection_stream()
                self._last_frame_source = "frigate"
                return jpeg, "frigate", self.entity
        if not self._ha_fallback:
            if not self._frigate_camera:
                raise HAError(
                    "no Frigate camera selected yet "
                    f"({self.frigate_status().lower()}) — detection "
                    "waits for Frigate instead of using another "
                    "camera source")
            raise HAError(str(frigate_error))
        # Home Assistant fallback (v1.10.2, opt-in): Frigate
        # failed this cycle, or no Frigate camera is selected
        # yet — try the Home Assistant camera instead of
        # counting the cycle as a failure straight away.
        try:
            return self._fetch_frame_from_ha()
        except HAError as exc:
            if frigate_error is not None:
                raise HAError(
                    f"Frigate camera {self._frigate_camera} "
                    f"failed: {frigate_error}; Home Assistant "
                    f"camera failed too: {exc}") from exc
            raise HAError(
                "No Frigate camera selected yet "
                f"({self.frigate_status().lower()}); Home "
                f"Assistant camera failed too: {exc}") from exc

    def cycle_interval(self) -> float:
        """Seconds to wait between scan cycles.

        The base scan_interval while the camera answers; while
        it keeps failing, the wait doubles every 3 consecutive
        failures (10s -> 20s -> 40s), capped at 60s — bounded
        exponential backoff, so a Frigate that is refusing
        connections is not hammered every 10 seconds. A good
        frame resets it (via _consec_failures).
        """
        base = int(self.config.get("scan_interval", 10))
        step = self._consec_failures // 3
        return float(min(60, base * (2 ** step)))

    def run_once(self) -> dict:
        """One frame -> detect -> publish cycle. Returns a summary dict."""
        summary = {
            "camera_ok": True,
            "present": {},
            "uncertain_saved": None,
            "snapshot_saved": None,
        }
        try:
            jpeg, frame_source, frame_entity = self._fetch_frame()
        except HAError as exc:
            # Camera down ≠ animal absent: publish nothing this cycle.
            # In "frigate" mode the failure is always a Frigate
            # failure — there is no other source to fall back
            # to. In "frigate_or_ha" mode it means Frigate AND
            # the Home Assistant camera both failed this cycle
            # (_fetch_frame names both). Either way no frame
            # means no detection this cycle, never a pretended
            # one. Log flooding guard: the same failure repeats
            # every scan while the camera is down, so only a NEW
            # error (or the first of a bout) is a warning;
            # repeats are debug.
            _msg = str(exc)
            if _msg != self._last_camera_error:
                log.warning("camera fetch failed: %s", _msg)
            else:
                log.debug("camera fetch failed: %s", _msg)
            summary["camera_ok"] = False
            self._last_camera_error = _msg
            self._last_fetch_ok = False
            self._consec_failures += 1
            if self._ha_fallback:
                # History tracks the frame source in ha mode:
                # no frame came from anywhere this cycle.
                self._note_source_change("no frame", reason=_msg)
            else:
                self._note_source_change(
                    self.frigate_status(), reason=_msg)
            self._note_failure_today()
            if self._consec_failures >= self.offline_threshold and \
                    not self._offline_bout_open:
                self._offline_bout_open = True
                if self._ha_fallback:
                    self._notify_camera_event(
                        "camera_offline",
                        "Animal Detector: camera offline",
                        f"Camera {self.entity} could not be fetched "
                        f"from Frigate or Home Assistant "
                        f"{self._consec_failures} times in a row. "
                        f"Detection is paused until a camera answers "
                        f"again — presence has not changed, a failed "
                        f"camera is not an absent animal.")
                else:
                    self._notify_camera_event(
                        "camera_offline",
                        "Animal Detector: camera offline",
                        f"Frigate camera {self._frigate_camera or 'not selected yet'} "
                        f"could not be fetched "
                        f"{self._consec_failures} times in a row. Detection "
                        f"is paused until Frigate answers again — presence "
                        f"has not changed, a failed camera is not an "
                        f"absent animal.")
            heartbeat_due = (
                time.monotonic() - self._last_publish_at) >= self.heartbeat
            if self.tracker is not None:
                # The tracker counts camera-down time as unknown; it
                # never opens or closes a session because of it.
                now_dt = datetime.now().astimezone()
                for cls in self.classes:
                    if cls == "bearded_dragon":
                        self.spike_tracker.update(now_dt, [])
                    events = self.tracker.observe(
                        now_dt, cls, None, camera_ok=False)
                    self._handle_activity_events(events)
                self._publish_activity(heartbeat_due)
                self.export_activity()
            self._publish_diagnostics(heartbeat_due)
            if self.panel is not None:
                self.panel.update(
                    camera_ok=False,
                    failures_today=self._failures_today,
                    camera_error=self._last_camera_error,
                    candidate=None,
                    detections=[],
                    source_history=list(self._source_history),
                    inference_reused=self._inference_reused,
                    inference_runs=self._inference_runs,
                    **self._frigate_panel_state())
            return summary
        # Camera health: a successful fetch closes any offline bout
        # (one recovery notification), and the frame hash drives
        # frozen-frame (stale image) detection.
        if self._offline_bout_open:
            self._offline_bout_open = False
            self._notify_camera_event(
                "camera_recovered",
                "Animal Detector: camera recovered",
                f"Camera {self.entity} is fetching frames again "
                f"after {self._consec_failures} failed attempt(s).")
        self._consec_failures = 0
        self._last_fetch_ok = True
        self._last_camera_error = None
        self._last_frame_iso = datetime.now().astimezone().isoformat()
        if self._ha_fallback:
            # History tracks the frame source in ha mode: which
            # path this frame actually came from.
            self._note_source_change(
                frame_source, reason=f"frame from {frame_source}")
        else:
            self._note_source_change(
                self.frigate_status(),
                reason="Frigate answered latest.jpg")
        self._update_frame_streak(jpeg)

        # v1.10.0 CPU saving: a byte-identical frame from an
        # expensive model detector (ONNX/NCNN — the flag is only
        # set there) reuses the last inference instead of
        # re-running the model on the same picture. Time-in-zone
        # is still credited every cycle below, and the frozen
        # frame check above is separate: a still animal is NOT
        # a frozen camera — frozen only fires after
        # frozen_frame_seconds of identical frames.
        frame_hash = self._last_frame_hash
        if (getattr(self.detector, "reuse_on_identical_frame", False)
                and frame_hash is not None
                and frame_hash == self._last_inference_hash
                and self._last_inference is not None):
            detections = list(self._last_inference)
            self._inference_reused += 1
        else:
            frame = _frame_array(jpeg, int(self.config.get("analysis_width", 640)))
            detections = self.detector.detect(frame)
            self._last_inference_hash = frame_hash
            self._last_inference = list(detections)
            self._inference_runs += 1
        # Show the detection (v1.7.1; Teach-live overlay in
        # v1.6.0): this cycle's detections split for the panel,
        # measured here, never reconstructed in the panel.
        # `panel_detections` is EVERY detection at/above the
        # working threshold — the same detections and the same
        # threshold the presence loop below publishes from, so
        # the overlay and the presence tiles always agree.
        # `candidate` is ONLY the best unsure-band candidate
        # (at/above the uncertainty floor, below the threshold)
        # and only when nothing passed: the overlay's dashed
        # "maybe" state. Below the floor, or nothing reported,
        # both are empty — nothing is drawn up.
        def _panel_box(d):
            return {
                "label": d.label,
                "confidence": float(d.confidence),
                "box": [float(d.x1), float(d.y1),
                        float(d.x2), float(d.y2)],
            }

        panel_detections = [
            _panel_box(d) for d in detections
            if d.confidence >= self.threshold]
        candidate = None
        if not panel_detections and detections:
            best_det = max(detections, key=lambda d: d.confidence)
            if self.low <= best_det.confidence < self.threshold:
                candidate = _panel_box(best_det)
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime())
        heartbeat_due = (time.monotonic() - self._last_publish_at) >= self.heartbeat
        published_any = False
        changed: list[str] = []
        best_overall = 0.0
        now_dt = datetime.now().astimezone()
        for cls in self.classes:
            cls_dets = [d for d in detections if d.label == cls]
            confs = [d.confidence for d in cls_dets]
            best = max(confs) if confs else 0.0
            best_overall = max(best_overall, best)
            present = best >= self.threshold
            self._panel_conf[cls] = best if confs else None
            if present:
                self._last_seen[cls] = now_iso
            signature = (present, self._last_seen.get(cls))
            prev = self._published.get(cls)
            if prev is not None and prev[0] != present:
                changed.append(cls)
            if heartbeat_due or prev != signature:
                self.publisher.publish_presence(
                    cls,
                    present,
                    confidence=best if confs else None,
                    last_seen_iso=self._last_seen.get(cls),
                )
                self._published[cls] = signature
                published_any = True
            summary["present"][cls] = present
            if present:
                self._last_detection_at = now_iso
            if self.tracker is not None:
                strong = [d for d in cls_dets
                          if d.confidence >= self.threshold]
                # v1.10.0 cross-frame tracking (Spike only): the
                # tracker dedups the same animal across scans, so
                # a still dragon is one continuing track, not a
                # new event every cycle. The centre fed to the
                # zone tracker is the tracked box's centre.
                track_center = None
                track_conf = None
                if cls == "bearded_dragon":
                    track = self.spike_tracker.update(now_dt, strong)
                    if track.get("matched") and track.get("center"):
                        track_center = track["center"]
                        track_conf = track.get("confidence")
                center = (
                    track_center if track_center is not None else (
                        max(strong, key=lambda d: d.confidence).center
                        if strong else None)
                )
                best_conf = track_conf if track_conf is not None else (
                    max((d.confidence for d in strong), default=None))
                # While the frame is stale (frozen image), the
                # tracker is fed as if the camera were down: the
                # time counts unknown and no session opens or closes
                # on a picture that is not changing. Presence above
                # still uses the frozen frame's detections as before.
                events = self.tracker.observe(
                    now_dt, cls, center, camera_ok=not self._stale,
                    confidence=best_conf)
                self._handle_activity_events(events)
        if published_any:
            self._last_publish_at = time.monotonic()
        if self.tracker is not None:
            self._publish_activity(heartbeat_due)
            self.export_activity()
        self._publish_diagnostics(heartbeat_due)
        if changed and self.snapshot_on_event:
            summary["snapshot_saved"] = self._save_snapshot(jpeg, changed)
        saved = self.collector.consider(
            jpeg, best_overall, low=self.low, high=self.threshold
        )
        summary["uncertain_saved"] = saved
        if self.panel is not None:
            for cls in changed:
                self.panel.add_event(
                    "appeared" if summary["present"][cls] else "disappeared",
                    cls, now_iso,
                    snapshot=summary.get("snapshot_saved"))
            self.panel.update(
                frame=jpeg,
                frame_at=self._last_frame_iso,
                present=dict(summary["present"]),
                confidence=dict(self._panel_conf),
                last_seen=dict(self._last_seen),
                camera_ok=True,
                stale=self._stale,
                failures_today=self._failures_today,
                camera_error=None,
                frame_source=frame_source,
                frame_entity=frame_entity,
                candidate=candidate,
                detections=panel_detections,
                source_history=list(self._source_history),
                inference_reused=self._inference_reused,
                inference_runs=self._inference_runs,
                **self._frigate_panel_state())
        return summary

    def _save_snapshot(self, jpeg: bytes, changed_classes: list[str]):
        """Save the event frame as a snapshot photo; prune to the cap.

        Snapshots land in snapshot_dir (default
        /share/animal_detector/snapshots) named by time and the classes
        whose presence changed, e.g. 20261024_113052_bearded_dragon.jpg.
        Best-effort: a failed save never breaks the scan cycle.
        """
        try:
            os.makedirs(self.snapshot_dir, exist_ok=True)
            stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime())
            name = f"{stamp}_{'_'.join(changed_classes)}.jpg"
            path = os.path.join(self.snapshot_dir, name)
            with open(path, "wb") as fh:
                fh.write(jpeg)
            if self.max_snapshots > 0:
                files = sorted(
                    (
                        os.path.join(self.snapshot_dir, f)
                        for f in os.listdir(self.snapshot_dir)
                        if f.endswith(".jpg")
                    ),
                    key=os.path.getmtime,
                )
                for old in files[: max(0, len(files) - self.max_snapshots)]:
                    os.unlink(old)
            log.info("snapshot saved: %s", path)
            return path
        except OSError as exc:
            log.warning("snapshot save failed: %s", exc)
            return None

    # -- camera health ---------------------------------------------------
    def _note_failure_today(self) -> None:
        today = datetime.now().astimezone().date().isoformat()
        if self._failures_date != today:
            self._failures_date = today
            self._failures_today = 0
        self._failures_today += 1

    def _update_frame_streak(self, jpeg: bytes) -> None:
        """Frozen-frame detection from raw frame bytes.

        A streak of byte-identical frames reaching
        ``frozen_frame_seconds`` marks the camera stale; the stale
        notification fires once, when the bout opens. A different
        frame ends the bout (and re-arms the notification).
        """
        digest = hashlib.sha256(jpeg).hexdigest()
        now_mono = time.monotonic()
        if digest != self._last_frame_hash:
            self._last_frame_hash = digest
            self._frame_streak_start = now_mono
            self._stale = False
            return
        if self._frame_streak_start is None:
            self._frame_streak_start = now_mono
            return
        if not self._stale and \
                (now_mono - self._frame_streak_start) >= self.frozen_seconds:
            self._stale = True
            log.warning(
                "camera frame unchanged for %.0fs — treating the "
                "image as stale", self.frozen_seconds)
            self._notify_camera_event(
                "camera_stale",
                "Animal Detector: camera image stale",
                f"Camera {self.entity} has returned the identical "
                f"frame for over {int(self.frozen_seconds // 60)} "
                f"minutes. Activity time in this period counts as "
                f"unknown; check the camera if this persists.")

    def _notify_camera_event(self, event: str, title: str,
                             message: str) -> None:
        """Send a camera-health notification if opted in. Best-effort.

        v1.10.0: quiet hours suppress non-urgent camera
        notifications (the event is still logged and recorded).
        Repeat suppression is already once-per-bout in the
        callers (offline opens one bout, stale fires once when
        the bout opens), so no extra dedup is applied here —
        a new bout after a recovery must still notify.
        """
        log.info("camera event: %s (%s)", event, self.entity)
        service = str(self.config.get("notify_service", "")).strip()
        enabled = self.config.get("notify_events") or []
        if not service or event not in enabled:
            return
        if in_quiet_hours(datetime.now().astimezone(),
                          self.config.get("quiet_hours_start"),
                          self.config.get("quiet_hours_end")):
            log.info("camera event %s suppressed by quiet hours", event)
            return
        try:
            self.ha.notify(service, title, message)
        except Exception:
            log.exception("camera event notification failed")

    def _camera_status(self) -> str:
        if not self._last_fetch_ok:
            return "offline"
        if self._stale:
            return "stale"
        return "ok"

    def _publish_diagnostics(self, heartbeat_due: bool) -> None:
        """Publish camera-health diagnostics on change / heartbeat.

        The diagnostic entities exist only when activity tracking is
        enabled (their discovery configs are part of that block), so
        publishing is tied to the tracker being present, exactly like
        _publish_activity.
        """
        publish = getattr(self.publisher, "publish_diagnostics", None)
        if self.tracker is None or publish is None:
            return
        signature = (
            self._camera_status(),
            self._last_frame_iso,
            self._failures_today,
        )
        if heartbeat_due or signature != self._diag_signature:
            try:
                publish(*signature)
            except Exception:
                log.exception("diagnostics publish failed")
                return
            self._diag_signature = signature

    def export_activity(self) -> None:
        """CSV export + database backup for the activity tracker.

        Runs once at worker startup (forced from main) and again
        whenever the tracker has finalized a day (day rollover).
        Best-effort: failures are warnings, never fatal to scanning.
        """
        if self.tracker is None:
            return
        marker = getattr(self.tracker, "last_rollover_date", None)
        due = (not self._export_started) or (
            marker is not None and marker != self._export_marker)
        if not due:
            return
        try:
            self.tracker.export_all()
        except Exception:
            log.warning("activity CSV export failed", exc_info=True)
        try:
            self.tracker.backup_db()
        except Exception:
            log.warning("activity database backup failed", exc_info=True)
        self._export_started = True
        if marker is not None:
            self._export_marker = marker

    # -- activity tracking (optional; tracker is None when disabled) ----
    def _handle_activity_events(self, events) -> None:
        """Notify on tracker events the user opted into. Best-effort.

        v1.10.0: "feeding_possible" notifies (when opted in via
        notify_events — it is a known event only when listed)
        as a POSSIBLE event, never as "Spike ate". Quiet hours
        suppress it, and the dedup suppresses a repeat of the
        same event type for the same class inside an hour.
        """
        if not events:
            return
        service = str(self.config.get("notify_service", "")).strip()
        enabled = self.config.get("notify_events") or []
        for event in events:
            etype = event.get("type")
            if etype not in ("hiding_long", "activity_unusual",
                            "feeding_possible"):
                continue
            cls = event.get("class", "animal")
            reason = event.get("reason", "")
            log.info("activity event: %s %s (%s)", etype, cls, reason)
            if not service or etype not in enabled:
                continue
            if in_quiet_hours(datetime.now().astimezone(),
                              self.config.get("quiet_hours_start"),
                              self.config.get("quiet_hours_end")):
                log.info("activity event %s suppressed by quiet hours",
                         etype)
                continue
            if not self._alert_dedup.should_send(f"activity:{etype}:{cls}"):
                log.info("activity event %s deduped (repeat in the hour)",
                         etype)
                continue
            if etype == "hiding_long":
                title = "Animal Detector: hiding a long time"
                message = (
                    f"{cls}: {reason}. This is from camera zone/time "
                    f"tracking only — a look at the enclosure is the "
                    f"way to check."
                )
            elif etype == "feeding_possible":
                title = "Animal Detector: possible feeding"
                message = (
                    f"{cls}: {reason} This is a possible feeding "
                    f"event from time in the feed zone — it is not "
                    f"proof Spike ate. Confirm or correct it in the "
                    f"panel's Feeding section."
                )
            else:
                title = "Animal Detector: unusual activity pattern"
                message = (
                    f"{reason}. This is an unusual pattern compared "
                    f"with the animal's own recent routine and is "
                    f"worth a look — it is not a health diagnosis."
                )
            try:
                self.ha.notify(service, title, message)
            except Exception:
                log.exception("activity event notification failed")

    def _publish_activity(self, heartbeat_due: bool) -> None:
        """Publish activity snapshots on change, or on the heartbeat.

        "Change" means zone or basking-visit count changed; the
        minute counters ride along. This bounds activity traffic to
        roughly the presence heartbeat rate instead of every scan.
        """
        publish = getattr(self.publisher, "publish_activity", None)
        if self.tracker is None or publish is None:
            return
        for cls in self.classes:
            snapshot = self.tracker.today_snapshot(cls)
            signature = (snapshot.get("current_zone"),
                         snapshot.get("basking_visits"))
            if heartbeat_due or self._activity_published.get(cls) != signature:
                publish(cls, snapshot)
                self._activity_published[cls] = signature

    def run_forever(self) -> None:
        interval = int(self.config.get("scan_interval", 10))
        log.info(
            "worker running: camera=%s classes=%s interval=%ss",
            self.entity,
            self.classes,
            interval,
        )
        while True:
            started = time.time()
            try:
                self.run_once()
            except Exception:  # keep the worker alive across surprises
                log.exception("poll cycle failed")
            elapsed = time.time() - started
            # Back off while the camera keeps failing (v1.9.5):
            # the wait grows with consecutive failures instead
            # of hammering a refusing camera every 10 seconds.
            wait = max(1.0, self.cycle_interval() - elapsed)
            time.sleep(wait)


def make_live_source(config: dict, ha, shared_stream=None, frigate=None):
    """The panel's live-view source (v1.8.0) — VIEW ONLY.

    This is the panel's picture: detection takes its frames
    from Frigate first (Worker._fetch_frame, Frigate-only
    by default since v1.9.9) and never reads the live view's
    frames as a view — in "frigate_or_ha" mode (v1.10.2)
    detection holds its OWN acquire on the same shared
    stream object when Frigate is down, so one stream serves
    both, but the live view never feeds detection on its
    own. Precedence: a configured ``live_stream_url`` (the
    optional advanced RTSP override, for a smoother picture)
    wins and yields the always-on RTSP grabber exactly as
    before v1.8.0. Next (v1.9.9): an adopted Frigate camera
    — ``frigate`` is (base_url, camera) — yields the
    viewer-gated FrigateLive poller, so the live view comes
    from Frigate's latest.jpg instead of the Home Assistant
    stream that keeps dying as the Tapo's stream slots are
    taken. With no URL set and no Frigate adopted — the
    default — the source is the camera the app already
    watches, streamed through Home Assistant
    (app/hastream.py): viewer-gated, so nothing is started
    here; the panel starts it when a viewer arrives. The
    panel labels whichever source is showing (status()
    live_source), so a Home Assistant picture is never
    dressed up as a Frigate one.
    """
    live_url = str(config.get("live_stream_url", "")).strip()
    if live_url:
        return LiveView(live_url)
    if frigate is not None:
        base_url, camera = frigate
        return FrigateLive(base_url, camera)
    if shared_stream is not None:
        return shared_stream
    return HaCameraStream(
        str(config.get("camera_entity", "")), ha.open_camera_stream)


def panel_settings(config: dict) -> dict:
    """The resolved config for the read-only sidebar panel.

    Keys are sorted for a stable display. Credential values
    (PANEL_SECRET_KEYS) are replaced by "set"/"not set" — the real
    values never leave this process for the panel, and are never
    logged here either.
    """
    shown = {}
    for key in sorted(config):
        value = config[key]
        if key in PANEL_SECRET_KEYS:
            shown[key] = "set" if str(value or "").strip() else "not set"
        elif isinstance(value, (str, int, float, bool, list, dict)) \
                or value is None:
            shown[key] = value
        else:
            shown[key] = str(value)
    return shown


def connect_mqtt_publisher(config, ha, classes, *,
                           wait_seconds=MQTT_WAIT_SECONDS,
                           retry_seconds=MQTT_RETRY_SECONDS,
                           sleep=time.sleep):
    """Resolve the MQTT broker and connect, waiting out a slow start.

    After a host reboot the broker add-on can start slower than
    this one; exiting on the first failure (the old behaviour) left
    the detector dead until someone restarted it by hand. Broker
    resolution and the connection are therefore retried every
    ``retry_seconds`` for up to ``wait_seconds``, logging a waiting
    line each time; only when the window expires is the last
    MqttError re-raised, and main() exits with the usual message —
    a genuinely missing broker still fails, just after a fair wait.
    Once a broker is found, behaviour is exactly as before.
    """
    deadline = time.monotonic() + max(0.0, float(wait_seconds))
    while True:
        try:
            settings = resolve_mqtt_settings(config, ha)
            publisher = MqttPublisher(
                settings,
                config["camera_entity"],
                classes,
                discovery_prefix=config.get(
                    "discovery_prefix", "homeassistant"),
                activity_enabled=bool(config.get("activity_enabled", False)),
            )
            publisher.connect()
            return publisher
        except MqttError as exc:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            delay = min(float(retry_seconds), remaining)
            log.info(
                "MQTT broker not available yet (%s); waiting and "
                "retrying in %.0fs", exc, delay)
            sleep(delay)


def main() -> int:
    try:
        config = load_config()
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    logging.basicConfig(
        level=getattr(logging, str(config["log_level"]).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    ha = HomeAssistantAPI()
    try:
        config["camera_entity"] = resolve_camera_entity(config, ha)
    except CameraResolveError as exc:
        log.error("camera selection: %s", exc)
        return 2
    try:
        report_previous_crashes(config, ha)
        # Frigate live view holder (v1.9.9): the worker's
        # adoption callback (defined below, before the Worker
        # is built) stores a swapped-in FrigateLive here so
        # shutdown can stop it. Defined up front so the
        # finally block below can always name it.
        frigate_live_holder: dict = {}
        detector, mode = make_detector(config)
        log.info("detector mode: %s", mode)
        classes = list(getattr(detector, "class_names", ()) or ()) or (
            ["motion"] if mode.startswith("motion") else ["class_0"]
        )
        try:
            publisher = connect_mqtt_publisher(
                config, ha, classes,
                wait_seconds=MQTT_WAIT_SECONDS,
                retry_seconds=MQTT_RETRY_SECONDS)
        except MqttError as exc:
            log.error("MQTT unavailable: %s", exc)
            return 2
        collector = UncertainFrameCollector(
            config.get("uncertain_dir", "/data/uncertain"),
            max_frames=int(config.get("max_uncertain_frames", 200)),
        )
        tracker = None
        if config.get("activity_enabled"):
            tracker = ActivityTracker(config)
            log.info(
                "activity tracking enabled (db: %s)", tracker.db_path)
        panel = None
        if config.get("panel_enabled", True):
            # The panel's write paths (owner rule changes, v1.5.2
            # + v1.5.4): its settings form saves THIS app's own
            # options through the Supervisor and restarts the app
            # (app/selfconfig.py — the writer validates with the
            # same checks load_config applies before writing); its
            # ask spot files Yes/No verdicts on uncertain frames
            # as training lessons (app/feedback.py) — training
            # data only, never detection or control; and its
            # Teach spot can download the one pinned profile-#1
            # model, fingerprint-verified (app/model_download.py).
            settings_writer = SelfConfigWriter(config)
            update_checker = UpdateChecker()
            panel = PanelState(
                config["camera_entity"],
                mode,
                str(config.get(
                    "snapshot_dir", "/share/animal_detector/snapshots")),
                str(config.get("uncertain_dir", "/data/uncertain")),
                settings=panel_settings(config),
                settings_fields=settings_fields(),
                on_save=settings_writer.save,
                update_checker=update_checker.update_available,
                # Ask spot (v1.5.4): the folder feedback.py files
                # verdict lessons into (internal config default,
                # /share/animal_detector/feedback).
                feedback_root=str(config.get(
                    "feedback_root", "/share/animal_detector/feedback")),
                # One-tap model download (v1.5.4): fetches the
                # pinned profile-#1 model into the same folder
                # the chooser scans, SHA-256-verified before it
                # lands (app/model_download.py). Exactly one
                # pinned file — no arbitrary URLs.
                model_downloader=ModelDownloader("/share/animal_detector"),
                # "What to look for" chooser (v1.5.3): the panel
                # scans this folder display-only for model files
                # the owner can pick as model_path. The detector's
                # real mode string (``mode`` above, from
                # make_detector) is already the panel's mode, so
                # the chooser's AI on/off line is the running
                # app's actual mode, never a guess.
                model_dir="/share/animal_detector",
                # Full app report (v1.9.0): crash report names
                # and today's activity snapshots for the "Copy
                # full report" button — names only for crashes,
                # and both are optional: the report says so
                # when either is absent.
                crash_log_dir=str(config.get(
                    "crash_log_dir", "/share/animal_detector/logs")),
                activity_summary=(
                    (lambda: [tracker.today_snapshot(c)
                              for c in classes])
                    if tracker is not None else None),
            )
            panel.set_meta(
                scan_interval_s=float(config.get("scan_interval", 10.0)),
                confidence_threshold=float(
                    config.get("confidence_threshold", 0.45)),
                uncertainty_low=float(
                    config.get("uncertainty_low", 0.20)),
            )
        # One shared MJPEG stream for the PANEL live view only
        # (v1.8.0; detection stopped using it in v1.9.9 —
        # detection is Frigate-only and never reads this
        # stream). Only when no RTSP override is set; with
        # one, the panel keeps its own RTSP source. Best-
        # effort: a stream that cannot even be constructed
        # (no opener on this host) leaves the panel without a
        # live view instead of failing startup.
        shared_stream = None
        if not str(config.get("live_stream_url", "")).strip():
            try:
                shared_stream = HaCameraStream(
                    config["camera_entity"], ha.open_camera_stream)
            except Exception:
                log.warning(
                    "shared camera stream unavailable; panel "
                    "live view will use stills", exc_info=True)
                shared_stream = None
        # Frigate live view (v1.9.9): when the worker adopts a
        # Frigate camera mid-run, the panel's live view swaps
        # to Frigate's latest.jpg (app/frigate.py FrigateLive)
        # instead of the dying Home Assistant stream. The
        # swap is safe: PanelState.attach_live only replaces
        # the stored source, and /live.mjpg captures the
        # source it acquired, so a request already streaming
        # keeps its old source and releases that same one —
        # no acquire/release leak across the swap. The RTSP
        # override, when set, still wins and is never swapped
        # away. The holder keeps the swapped-in source so
        # shutdown can stop it (main's live_view variable
        # still names the source attached at startup).
        def _on_frigate_adopted(base_url: str, camera: str) -> None:
            if panel is None:
                return
            if str(config.get("live_stream_url", "")).strip():
                return  # the RTSP override wins; Frigate stays detection-only
            source = FrigateLive(base_url, camera)
            frigate_live_holder["source"] = source
            panel.attach_live(source)
            log.info(
                "panel live view switched to Frigate "
                "(camera %r)", camera)

        worker = Worker(config, ha, detector, publisher, collector,
                        tracker=tracker, panel=panel, stream=shared_stream)
        # The adoption callback is set as an attribute, not a
        # constructor argument, on purpose: main() is also run
        # with stand-in Workers (tests) that mimic the older
        # constructor, and a mid-run adoption must reach the
        # panel through this hook. A startup adoption already
        # happened inside the constructor above, before this
        # line — the live-view choice below reads
        # worker._frigate_auto for exactly that case, so
        # nothing is lost.
        worker._on_frigate_adopted = _on_frigate_adopted
        # The panel's retry button (v1.9.10): wire the
        # worker's rediscover_frigate() into the panel after
        # the worker exists — the panel was built first, so
        # it could not arrive in its constructor. A panel
        # without a worker keeps offering no retry.
        if panel is not None:
            panel.set_frigate_rediscover(worker.rediscover_frigate)
        # v1.10.0: the panel's diagnostics / test-connection /
        # history plumbing — the worker owns the facts, the panel
        # only displays them. Tracker attachment is what makes
        # the Behaviour history and Feeding sections live.
        if panel is not None:
            if tracker is not None:
                panel.attach_tracker(tracker)
            panel.set_diagnostics_provider(worker.run_diagnostics)
            panel.set_test_connection(worker.test_frigate_connection)
        panel_server = None
        if panel is not None:
            panel_server = PanelServer(
                panel, int(config.get("panel_port", 8099)))
            try:
                panel_server.start()
            except OSError as exc:
                # The panel is only a view; the detector must run
                # even if the panel cannot start.
                log.error("sidebar panel could not start: %s", exc)
                panel_server = None
        live_view = None
        if panel is not None:
            # The live view lives on the panel: no panel, no live
            # view. View-only — the live view never feeds
            # detection on its own (in "frigate_or_ha" mode
            # detection holds its own acquire on the same shared
            # stream when Frigate is down), and a stream URL is
            # never logged. Default source (v1.8.0): the watched
            # camera through Home Assistant, viewer-gated, so it
            # is attached but NOT started here (the panel starts
            # it when a viewer arrives). The optional RTSP
            # override keeps its always-on behaviour.
            # v1.9.9: a Frigate camera adopted at startup (the
            # worker's probe ran in its constructor, so the
            # callback above already attached a FrigateLive to
            # the panel) is reused here rather than built twice.
            if "source" in frigate_live_holder:
                live_view = frigate_live_holder["source"]
            elif worker._frigate_auto:
                live_view = FrigateLive(
                    worker._frigate_url, worker._frigate_camera)
            else:
                live_view = make_live_source(config, ha, shared_stream)
            panel.attach_live(live_view)
            if isinstance(live_view, LiveView):
                live_view.start()
        if tracker is not None:
            worker.export_activity()
        try:
            worker.run_forever()
        except KeyboardInterrupt:
            pass
        finally:
            if live_view is not None:
                live_view.stop()
            elif shared_stream is not None:
                # No panel, so no live view owns the stream:
                # detection held it alone.
                shared_stream.stop()
            swapped = frigate_live_holder.get("source")
            if swapped is not None and swapped is not live_view:
                # A mid-run adoption swapped the panel to a
                # FrigateLive after live_view was attached at
                # startup; stop that one too.
                try:
                    swapped.stop()
                except Exception:
                    pass
            if panel_server is not None:
                panel_server.stop()
            publisher.disconnect()
            if tracker is not None:
                tracker.close()
    except Exception as exc:  # fatal: save a crash report, then exit
        crash_dir = str(
            config.get("crash_log_dir", "/share/animal_detector/logs")
        )
        path = write_crash_log(crash_dir, exc)
        log.exception("fatal crash - report saved to %s", path)
        service = str(config.get("notify_service", "")).strip()
        if service and "crash" in (config.get("notify_events") or []):
            try:
                ha.notify(
                    service,
                    "Animal Detector crashed",
                    f"The add-on crashed and stopped. Crash log: {path}",
                )
                if path:
                    mark_crash_reported(path)
            except Exception:
                pass
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
