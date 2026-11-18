"""Bearded Dragon Detector add-on worker — headless, outbound-only.

Loop (every ``scan_interval`` seconds):
  1. Get one JPEG frame from the ONE chosen inference source
     (v1.12.0, explicit choice — ``source_mode`` in Settings):
     "direct_rtsp" (the default) reads the shared RTSP source
     (app/rtsp_source.py): ONE ffmpeg session on the camera's
     RTSP stream (``live_stream_url``) delivers detection
     frames, the panel live view, and the audio. "home_assistant_camera"
     reads the Home Assistant camera chain (app/hastream.py +
     camera_proxy): one held-open MJPEG stream, then snapshots,
     with the v1.10.3 Tapo rules. There is NO silent fallback
     between sources and no silent auto-pick: when the chosen
     source cannot serve a valid frame, the cycle counts as a
     camera failure (presence is NOT published from a missing
     frame, and the panel reports the camera status plainly)
     and the next cycle retries with bounded backoff (10s ->
     20s -> 40s ... capped at 60s). A blank live_stream_url in
     RTSP mode, or no camera chosen yet in HA mode, means no
     source at all — detection waits and the panel says so.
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
     after a bout sends ``camera_recovered``. HTTP-JPEG only
     (v1.12.23): a transient go2rtc failure (one or two failed
     polls after a good frame) does NOT flip the source to
     "no frame" and does NOT flip the panel/diagnostics status
     to unavailable — the source stays http_jpeg, the last good
     frame stays the displayed frame, and presence stays as last
     published, until 3 consecutive failures (the same
     offline_threshold as the bout, ~6s at the default 2s
     http_jpeg_scan_interval). RTSP / Home Assistant behaviour
     is unchanged: their first failure still flips as before. A frame that stays
     byte-identical for ``frozen_frame_seconds`` marks the camera
     stale: the tracker is then fed as if the camera were down
     (time counts unknown) and ``camera_stale`` can notify once per
     bout, while presence keeps publishing from the frozen frame.
  7. Audio / handling (v1.11.0): the RTSP source's audio track is
     measured for loudness (RMS, samples discarded — see
     app/audio_listener.py) and the spikes are correlated with
     the pet's presence changes (app/handling.py). A spike plus a
     presence change is a POSSIBLE handling event, logged in the
     activity timeline and the panel, and notified when the
     ``handling_possible`` event is enabled. A spike with no
     presence change is logged as "heard a noise", never as a
     handling.

This process opens NO listening sockets and accepts NO inbound
connections — every connection is one it initiates. Service calls to
Home Assistant stay restricted to `notify` by app/ha_api.py.

A fatal crash is written as a timestamped report to the crash log
directory (default /share/animal_detector/logs, kept across restarts)
before the process exits; on the next start the newest report is
surfaced in the log and, if a notify service is configured with the
`crash` event enabled, sent as a Home Assistant notification. The
Supervisor watchdog (config.yaml, /health on port 8099) restarts
the add-on after a crash ONLY if the owner switches Watchdog on
on the add-on's Info page AND the panel is on (panel_enabled,
default on): with the panel off nothing listens on 8099 and the
probe would fail permanently. If either is off, a crash stays
stopped until the add-on is started by hand.

Run as ``python3 -u /app/main.py`` (see run.sh).
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import sys
import threading
import time
import traceback
from datetime import date, datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from activity import ActivityTracker  # noqa: E402
from camera_resolve import (  # noqa: E402
    AUTO_REMOVED_MESSAGE,
    NO_CAMERA_MESSAGE,
    CameraResolveError,
    resolve_camera_entity,
)
from config import ConfigError, load_config, validate_config  # noqa: E402
from cpu_logger import CpuLogger  # noqa: E402
from detector import (Detection, cpu_features, make_detector,
                      model_provenance)  # noqa: E402
from diagnostics import AlertDedup, in_quiet_hours, run_checks  # noqa: E402
from handling import HandlingCorrelator  # noqa: E402
from tracker import PetTracker  # noqa: E402
import learn  # noqa: E402
import kaggle_cycle  # noqa: E402
from ha_api import CameraUnavailable, HAError, HomeAssistantAPI  # noqa: E402
from hastream import HaCameraStream  # noqa: E402
from rtsp_source import RtspSource, rtsp_host  # noqa: E402
from http_jpeg_source import (  # noqa: E402
    DEFAULT_SNAPSHOT_URL, HttpJpegError, HttpJpegSource,
    redact_url_credentials)
from rtsp_audio_source import RtspAudioSource  # noqa: E402
from model_download import ModelDownloader  # noqa: E402
from mqtt_pub import MqttError, MqttPublisher, resolve_mqtt_settings  # noqa: E402
from remote_training import KrisTrainingClient  # noqa: E402
from selfconfig import SelfConfigWriter, UpdateChecker, settings_fields  # noqa: E402
from uncertain import UncertainFrameCollector  # noqa: E402
from webui import PanelServer, PanelState  # noqa: E402

log = logging.getLogger("animal_detector")

# Near-live scanning checks the camera every few seconds; presence is
# republished on CHANGE, plus a heartbeat refresh of the retained state
# at least this often, so fast scanning never floods MQTT or HA history.
HEARTBEAT_SECONDS = 60.0

# v1.12.27 dragon-only: the app is for the bearded dragon, not the
# heating lamp. The v1/v3 ONNX files still contain a heating_lamp
# output class (the labelmap must still list both classes, or the
# detector refuses to load with a class-count mismatch), so the lamp
# is filtered out here, at the detection/publish layer, instead of
# being pretended away in the model file. Full removal needs a
# dragon-only retrained model (see NOTES.md): until then, lamp
# detections are ignored, never published, never shown, and never
# counted. Motion fallback ("motion") is untouched.
IGNORED_CLASSES = ("heating_lamp",)


def _tracked_classes(names):
    """Model class names minus the ignored lamp class, in order."""
    return [c for c in (names or ()) if c not in IGNORED_CLASSES]

# Startup wait for the MQTT broker: resolution + connect are retried
# on this cadence for this long before startup gives up (see
# connect_mqtt_publisher). Module-level so tests can shrink them
# instead of waiting ten real minutes.
MQTT_WAIT_SECONDS = 600.0
MQTT_RETRY_SECONDS = 30.0

# Config keys whose values are credentials. The sidebar panel lists
# settings for the owner, but these are shown as "set" / "not set"
# only — the values never reach the panel (panel_settings below).
PANEL_SECRET_KEYS = ("mqtt_password", "live_stream_url",
                     "learn_kaggle_api_key")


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
            fh.write(f"Bearded Dragon Detector crash at {stamp}\n\n{body}")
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
                "Bearded Dragon Detector crashed",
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


# Worker default for ha_stream (v1.12.0): omitted means "build
# the shared HA stream for the configured entity" (the
# production path — main() omits it); an explicitly passed
# None means "no stream — snapshots only". The two must stay
# distinct: a caller that wants the snapshot path must be
# able to say so without the Worker building a real stream
# whose opener fails and blocks the first cycle as stale.
_AUTO_HA_STREAM = object()


class Worker:
    """One poll cycle, factored for testability (run_once)."""

    def __init__(self, config: dict, ha, detector, publisher, collector,
                 tracker=None, panel=None, rtsp_source=None,
                 cpu_logger=None,
                 ha_stream=_AUTO_HA_STREAM, correlator=None,
                 http_jpeg_source=None,
                 rtsp_audio_source=None,
                 internet_detector=None, internet_error=None,
                 secondary_detector=None):
        self.config = config
        # Check-now (v1.12.47): serialises scan cycles so
        # an on-demand check-now cycle can never run
        # concurrently with the timed cycle in
        # run_forever \u2014 same run_once, same publishing,
        # same tracker, never two cycles at once.
        self._cycle_lock = threading.Lock()
        self._camera_capture_gates = {name: threading.Lock() for name in ('primary','secondary')}
        self._staggered_primary = None
        self._staggered_capture = None
        # v1.12.25: clear a cycle wedged by a restart before
        # anything else can refuse "already running" on it.
        # Helper is a no-op when no state file exists, and it
        # never raises out of construction.
        try:
            if learn.clear_stale_cycle(learn.DEFAULT_STATE_PATH):
                log.info("learn cycle interrupted by restart — "
                         "marked failed, lock released")
        except Exception:
            log.exception("learn stale-cycle clear failed")
        self.ha = ha
        self.detector = detector
        self.secondary_detector = (
            detector if secondary_detector is None else secondary_detector)
        # Dual-model (v1.12.76): the INTERNET slot's detector
        # (None when its switch is off, its file is not
        # installed, or it could not be loaded \u2014 main()
        # builds it and logs why). It only ever ADDS dragon
        # finds to the home pipeline's union; the home
        # detector above keeps every behaviour it has today.
        self.internet_detector = internet_detector
        self.internet_error = internet_error
        self.publisher = publisher
        self.collector = collector
        self.tracker = tracker
        self.panel = panel
        # CPU logger (v1.12.43): stdlib /proc process sampler,
        # throttled to 60 s + spikes; never raises, never acts.
        self.cpu_logger = cpu_logger if cpu_logger is not None else CpuLogger()
        # Inference source (v1.12.0, explicit choice): exactly
        # ONE source runs, chosen by source_mode — never both,
        # never a silent fallback. "direct_rtsp" (the default)
        # uses the shared RTSP source (one ffmpeg session on
        # live_stream_url, delivering frames, the panel live
        # view, and the audio); the HA chain is never built.
        # "home_assistant_camera" uses the held-open HA MJPEG
        # stream + camera_proxy snapshots (self.ha_stream);
        # no RTSP source is ever built or started. Tests inject
        # a fake source/stream here.
        self.source_mode = str(config.get(
            "source_mode", "direct_rtsp") or "direct_rtsp")
        self.rtsp_source = None
        self.ha_stream = None
        self.http_jpeg_source = None
        self.audio_source = None  # audio-only RTSP listener, http_jpeg mode only
        if self.source_mode == "home_assistant_auto":
            # Stale auto config (v1.12.3 removed auto-detect):
            # WAIT, never silently pick or switch. No source
            # is built; _fetch_frame raises the plain removal
            # message and the panel says so (camera_status).
            pass
        elif self.source_mode == "home_assistant_camera":
            if ha_stream is _AUTO_HA_STREAM:
                # Production uses a fresh Home Assistant camera snapshot
                # for every scan. Do not hold an MJPEG/RTSP session here:
                # the camera may already be serving Home Assistant and the
                # detector must not consume another permanent stream slot.
                # Explicitly injected streams remain supported for focused
                # tests only.
                self.ha_stream = None
            elif ha_stream is not None:
                self.ha_stream = ha_stream
        elif self.source_mode == "http_jpeg":
            # HTTP-JPEG source: ONE bounded poll per scan cycle to
            # snapshot_url (go2rtc frame.jpeg for the pet). No RTSP
            # source is built or started, no HA chain runs, and
            # there is never a silent fallback to either — a
            # failed poll is a camera failure, not a switch.
            self.http_jpeg_source = None
            if http_jpeg_source is not None:
                self.http_jpeg_source = http_jpeg_source
            elif str(config.get("snapshot_url", "")).strip():
                self.http_jpeg_source = HttpJpegSource(
                    str(config["snapshot_url"]).strip(),
                    timeout=float(config.get(
                        "http_jpeg_timeout_seconds", 5)))
            # HTTP-JPEG + audio (AI hears): video stays on
            # HTTP-JPEG; audio comes from a separate
            # audio-only RTSP listener on live_stream_url,
            # started only when audio_enabled is on. It feeds
            # the same LoudnessMeter / handling logic as
            # direct_rtsp audio, and its failure never breaks
            # video/detection — audio is the bonus.
            if bool(config.get("audio_enabled", False)):
                if rtsp_audio_source is not None:
                    self.audio_source = rtsp_audio_source
                elif str(config.get("live_stream_url", "")).strip():
                    self.audio_source = RtspAudioSource(
                        str(config.get("live_stream_url")).strip(),
                        threshold=float(config.get("audio_threshold", 0.08)),
                        audio_enabled=True)
                    self.audio_source.start()
        else:
            self.source_mode = "direct_rtsp"
            if rtsp_source is not None:
                self.rtsp_source = rtsp_source
            elif str(config.get("live_stream_url", "")).strip():
                # VA-API toggle (v1.12.4, use_vaapi, default
                # OFF): OFF passes vaapi=False — CPU decode
                # only, the probe is skipped entirely, no
                # device is ever created. ON passes vaapi=None
                # — the probe runs once, VA-API first with the
                # CPU fallback on failure (the old behaviour).
                self.rtsp_source = RtspSource(
                    str(config["live_stream_url"]).strip(),
                    threshold=float(config.get("audio_threshold", 0.08)),
                    audio_enabled=bool(config.get("audio_enabled", False)),
                    vaapi=None if config.get("use_vaapi") else False)
                self.rtsp_source.start()
        # Detection's hold on the shared HA stream: True while
        # detection has acquired it. The panel's live view
        # holds its own acquires on the same object.
        self._detection_stream_held = False
        # Audio / handling (v1.11.0): loudness spikes from the
        # RTSP source's audio track, correlated with the pet's
        # presence changes (app/handling.py). Tests inject a
        # correlator with a zero stable window.
        self._correlator = correlator if correlator is not None \
            else HandlingCorrelator()
        # Last noise / handling state for the panel (plain
        # data, never audio).
        self._last_handling: dict | None = None
        self._last_noise_at: str | None = None
        # Camera integrations can provide motion/noise as HA binary sensors.
        # Keep them separate from visual animal presence. The shared file is
        # the live configuration used by this installation; explicit app
        # options still win if they are supplied.
        try:
            with open("/share/animal_detector/camera_signal_options.json",
                      encoding="utf-8") as _signal_file:
                _signal_options = json.load(_signal_file)
        except (OSError, ValueError, TypeError):
            _signal_options = {}
        self._camera_signal_config = (
            ("Tapo motion", str(config.get("tapo_motion_entity")
                                or _signal_options.get("tapo_motion_entity")
                                or "")),
            ("Tapo noise", str(config.get("tapo_noise_entity")
                               or _signal_options.get("tapo_noise_entity")
                               or "")),
            ("Blink motion", str(config.get("blink_motion_entity")
                                or _signal_options.get("blink_motion_entity")
                                or "")),
        )
        self._camera_signal_state: dict[str, dict] = {}
        self._sensor_noise_spikes: list[datetime] = []
        self._sensor_noise_samples: list[datetime] = []
        self._sensor_noise_qualified = False
        # A rising motion/noise signal asks the normal worker loop for an
        # immediate scan. The signal itself never means Spike is present;
        # it merely avoids waiting for the next scheduled snapshot cycle.
        self._activity_scan_requested = False
        self._last_activity_scan_request_mono = 0.0
        self._activity_scan_min_seconds = max(
            1, int(config.get("activity_scan_min_seconds", 5)))
        # Which path the last good frame actually came from:
        # "rtsp" or None before the first good frame.
        # Diagnostics and the panel report this, never a guess.
        self._last_frame_source: str | None = None
        # Camera health: whether a frame ever arrived, and
        # when the last good frame arrived. The panel status
        # and the full report are built from these — never
        # from a guess.
        self._had_frame = False
        self._last_frame_at: str | None = None
        self._panel_conf: dict = {}
        self._activity_published: dict[str, tuple] = {}
        self.threshold = float(config.get("confidence_threshold", 0.45))
        self.low = float(config.get("uncertainty_low", 0.20))
        self.entity = config["camera_entity"]
        # Camera-signal choices are stored in the shared app file so they
        # can be updated without waiting for a Supervisor schema change.
        # The second angle has its own optional source field.  A configured
        # value wins; when it is absent, preserve the existing shared-file
        # setup.  An explicitly blank saved field disables the second angle
        # without touching the primary camera's HTTP-JPEG source.
        _secondary_entity = config.get("secondary_blink_camera_entity")
        if _secondary_entity is None:
            _secondary_entity = (config.get("fallback_camera_entity")
                                 or _signal_options.get(
                                     "fallback_camera_entity"))
        self.fallback_camera_entity = str(_secondary_entity or "").strip()
        self.fallback_source_mode = (
            "http_jpeg" if self.fallback_camera_entity.startswith(("http://", "https://"))
            else "direct_rtsp" if self.fallback_camera_entity.startswith("rtsp://")
            else "home_assistant_camera")
        self.fallback_http_jpeg_source = (
            HttpJpegSource(self.fallback_camera_entity,
                           timeout=float(config.get("http_jpeg_timeout_seconds", 5)))
            if self.fallback_source_mode == "http_jpeg" and self.fallback_camera_entity
            else None)
        self.fallback_rtsp_source = None
        if self.fallback_source_mode == "direct_rtsp" and self.fallback_camera_entity:
            self.fallback_rtsp_source = RtspSource(
                self.fallback_camera_entity, audio_enabled=False, vaapi=False)
            self.fallback_rtsp_source.start()
        _secondary_interval = config.get("secondary_blink_scan_interval")
        if _secondary_interval is None:
            _secondary_interval = (config.get("fallback_scan_interval")
                                   or _signal_options.get(
                                       "fallback_scan_interval")
                                   or 15)
        self.fallback_scan_interval = max(5, int(_secondary_interval or 15))
        # A confirmed return/removal signal deserves short, focused
        # two-camera scrutiny.  It is bounded and only armed while the
        # dragon is currently absent, so normal cage movement does not keep
        # waking Blink.  Blink captures are intentionally 10 s apart: its
        # per-camera capture lock can take several seconds to complete.
        self.activity_burst_seconds = max(10, int(
            _signal_options.get("activity_burst_seconds", 30)))
        self.activity_burst_blink_seconds = max(5, int(
            _signal_options.get("activity_burst_blink_seconds", 10)))
        self._activity_burst_until_mono = 0.0
        self._activity_burst_force_blink = False
        self._last_fallback_attempt_mono = 0.0
        # The primary camera is always scanned, but the Live card should
        # remain on Blink after Blink becomes the better view of Spike.  A
        # fresh TAPO result must beat the retained Blink score before it can
        # take the displayed view back.  This is display arbitration only;
        # the presence decision still uses the normal two-camera evidence.
        from live_miss_rotation import LiveMissRotation
        self._live_miss_rotation = LiveMissRotation()
        self._live_fallback_jpeg: bytes | None = None
        self._live_fallback_dets: list[Detection] = []
        self._live_fallback_score = 0.0
        self._live_fallback_at: str | None = None
        self._live_fallback_hash: str | None = None
        self._live_fallback_changed_mono = 0.0
        self._live_fallback_stale = False
        # A second-camera request can return a cached Blink JPEG.  It is not
        # fresh evidence merely because the HTTP request succeeded.
        self.fallback_snapshot_stale_seconds = max(15, int(
            _signal_options.get("fallback_snapshot_stale_seconds", 30)))
        # A primary-camera miss is not an absence verdict.  First collect a
        # few bounded Blink snapshots; only consecutive Blink misses confirm
        # that the animal is actually away from the enclosure.
        self.absence_blink_confirmations = max(1, int(
            _signal_options.get("absence_blink_confirmations", 3)))
        from absence_confirmation import AbsenceConfirmation
        self._dual_absence = AbsenceConfirmation(checks=3, window=300)
        self._fallback_absence_misses = 0
        self._fallback_absence_frames: list[bytes] = []
        self._fallback_absence_confirmed = False
        # Once absence is confirmed, retain sparse negative examples without
        # making a second continuous camera stream: alternate the primary and
        # Blink snapshots every fifteen minutes.
        self.absence_snapshot_seconds = max(60, int(
            _signal_options.get("absence_snapshot_seconds", 900)))
        self.away_primary_scan_seconds = max(10, int(
            _signal_options.get("away_primary_scan_seconds", 60)))
        self._away_sampling_active = False
        self._away_next_capture_at = 0.0
        self._away_next_source = "fallback"
        self.classes: list[str] = _tracked_classes(
            getattr(detector, "class_names", ()) or ())
        if not self.classes:
            self.classes = ["motion"] if detector.mode == "motion" else ["class_0"]
            if detector.mode == "model":
                log.warning(
                    "model has no class names (no labelmap file, no ONNX "
                    "metadata); publishing as class_0 — set labelmap_path"
                )
        if self.internet_detector is not None:
            # The internet slot is dragon-only; make sure its
            # class is tracked even when the home side fell
            # back (motion/unavailable) without a labelmap.
            for _name in _tracked_classes(
                    getattr(self.internet_detector,
                            "class_names", ()) or ()):
                if _name not in self.classes:
                    self.classes.append(_name)
        self._last_seen: dict[str, str] = {}
        self._last_hit_mono: dict[str, float] = {}
        # A primary-camera miss is not an absence verdict while the second
        # camera is still the confirming view.  Keep the last real
        # above-threshold confidence so an intervening primary-only scan
        # cannot make a confirmed Blink sighting look like 0% presence.
        self._last_confirmed_confidence: dict[str, float] = {}
        self.presence_hold = float(config.get("presence_hold_seconds", 15))
        self._published: dict[str, tuple] = {}
        self._last_publish_at = 0.0
        # Activity has its own cadence.  Presence updates every scan while a
        # dragon is visible, so sharing its timestamp starves the activity
        # MQTT sensors indefinitely when Spike stays in one zone.
        self._last_activity_publish_at: dict[str, float] = {}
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
        try:
            evaluation_dir = os.path.join(os.path.dirname(str(config.get(
                "feedback_root", "/share/animal_detector/feedback"))), "learn")
            os.makedirs(evaluation_dir, exist_ok=True)
            policy_path = os.path.join(evaluation_dir, "evaluation_policy.json")
            with open(policy_path + ".tmp", "w", encoding="utf-8") as policy_file:
                json.dump({"schema": 1, "confidence_threshold": self.threshold}, policy_file)
            os.replace(policy_path + ".tmp", policy_path)
        except OSError:
            log.exception("Could not publish training evaluation policy")

        from teach_admission import TeachAdmission
        self.teach_admission = TeachAdmission(
            self.snapshot_dir, self.collector.directory,
            min_interval=_signal_options.get("teach_min_interval_seconds", 300),
            hourly_limit=_signal_options.get("teach_max_images_per_camera_hour", 6))
        self.collector.admission = self.teach_admission

        # Curated lesson collection is separate from presence detection.
        # It samples both viewpoints at a low rate, sends each saved still
        # through the current model, and leaves the final Yes/No/box decision
        # to Teach.  The state survives restarts so a busy day cannot refill
        # the same initial batch over and over.
        self.lesson_candidate_enabled = bool(
            _signal_options.get("lesson_candidate_enabled", True))
        self.lesson_candidate_target = max(1, int(
            _signal_options.get("lesson_candidate_target_per_source", 30)))
        self.lesson_candidate_intervals = {
            "tapo": max(30, int(_signal_options.get(
                "lesson_candidate_tapo_seconds", 120))),
            "blink": max(60, int(_signal_options.get(
                "lesson_candidate_blink_seconds", 180))),
            # A hard positive is only gathered when Blink has already
            # confirmed Spike and TAPO missed him.  Keep this low-rate and
            # deduplicated so a stationary tail does not flood Teach.
            "tapo_blink_confirmed": max(30, int(_signal_options.get(
                "lesson_candidate_tapo_blink_confirmed_seconds", 120))),
        }
        self.lesson_candidate_similarity = max(0, min(63, int(
            _signal_options.get("lesson_candidate_similarity", 6))))
        self.lesson_candidate_state_path = str(_signal_options.get(
            "lesson_candidate_state_path",
            "/share/animal_detector/lesson_candidate_state.json"))
        self._lesson_candidate_state = self._load_lesson_candidate_state()

        # v1.10.0: cross-frame tracker (one track — the pet), alert
        # dedup, frame-source history, inference reuse, diagnostics.
        # The tracker is one track for the bearded dragon only;
        # the zone tracker below stays the source of zone truth.
        self.pet_tracker = PetTracker(config)
        self._alert_dedup = AlertDedup(cooldown_s=3600.0)
        self._source_history: list[dict] = []
        self._last_source: str | None = None
        self._last_source_reason: str | None = None
        self._last_inference_hash: str | None = None
        self._last_inference: list | None = None
        # The primary-frame inference cache above is deliberately kept
        # separate from the result of the whole two-camera cycle.  Replacing
        # it with Blink detections would corrupt identical-primary reuse, but
        # Check now must report the camera result that actually won.
        self._last_cycle_inference: list | None = None
        self._last_cycle_frame_at: str | None = None
        self._check_now_force_fallback = False
        self._inference_reused: int = 0
        self._inference_runs: int = 0
        self._last_inference_ms: float | None = None
        self._last_home_inference: list | None = None
        self._last_net_inference: list | None = None
        self._last_internet_ms: float | None = None
        self._model_checks: dict | None = None
        self._last_detection_at: str | None = None
    def source_label(self) -> str:
        """The active source, in the panel's words — which feed
        detection reads from, and which camera/URL it is.

        RTSP: host only, NEVER the full URL (it holds
        credentials). HA: the entity id, or "no camera chosen
        yet" while the owner still has to type one. A stale
        auto config names the removal, never a camera.
        """
        if self.source_mode == "home_assistant_auto":
            return "Auto-detect was removed — pick the camera yourself"
        if self.source_mode == "home_assistant_camera":
            if self.entity:
                return f"Home Assistant camera {self.entity}"
            return "Home Assistant camera (no camera chosen yet)"
        if self.source_mode == "http_jpeg":
            # Exact configured URL, redacted ONLY if it actually
            # carries credentials (ordinary URLs pass through
            # unchanged — see redact_url_credentials).
            url = str(self.config.get("snapshot_url", "")).strip()
            if url:
                return f"HTTP-JPEG {redact_url_credentials(url)}"
            return "HTTP-JPEG (no URL set)"
        host = rtsp_host(str(self.config.get("live_stream_url", "")))
        if host:
            return f"RTSP stream (host {host})"
        return "RTSP stream (no URL set)"

    def camera_status(self) -> str:
        """The chosen source's connection status, in the panel's words.

        RTSP: "Connecting to RTSP stream" (no frame yet),
        "Connected — receiving frames", "RTSP stream unavailable
        — retrying". HA: the same three states with "Home
        Assistant camera" in place of the stream. A stale auto
        config reports the removal message itself. Computed
        from the health fields (_had_frame, _consec_failures,
        _last_camera_error), never from a guess.
        """
        if self.source_mode == "home_assistant_auto":
            return AUTO_REMOVED_MESSAGE
        if self.source_mode == "home_assistant_camera" \
                and not self.entity:
            return NO_CAMERA_MESSAGE
        if self.source_mode == "home_assistant_camera":
            connecting = "Connecting to Home Assistant camera"
            unavailable = ("Home Assistant camera unavailable "
                           "— retrying")
        elif self.source_mode == "http_jpeg":
            if self._stale:
                return ("HTTP-JPEG feed frozen — identical image, "
                        "not fresh evidence")
            connecting = "Connecting to HTTP-JPEG source"
            unavailable = ("HTTP-JPEG source unavailable "
                           "— retrying")
        else:
            connecting = "Connecting to RTSP stream"
            unavailable = "RTSP stream unavailable — retrying"
        if not self._had_frame and self._consec_failures == 0 \
                and self._last_camera_error is None:
            return connecting
        if self._had_frame and self._consec_failures == 0:
            return "Connected — receiving frames"
        if self._http_jpeg_transient_failure():
            # Transient go2rtc gap (1-2 failed polls after a good
            # frame): not yet declared unavailable — see run_once.
            return "Connected — receiving frames"
        return unavailable

    def _audio_source_obj(self):
        """The audio source for this run, if any.

        direct_rtsp: the shared RtspSource (video + audio).
        http_jpeg: the separate audio-only RtspAudioSource,
        or None when audio is off / no RTSP URL was set.
        home_assistant_camera: None — HA camera_proxy carries
        video only, so there is no audio track to hear.
        """
        if self.rtsp_source is not None:
            return self.rtsp_source
        return self.audio_source

    def _panel_state(self) -> dict:
        """The camera + audio outcome, for panel.update() calls."""
        audio_status = "off"
        audio_last_rms = None
        audio_last_spike_at = None
        audio_error = None
        audio_windows = 0
        audio_ffmpeg_alive = False
        source = self._audio_source_obj()
        if source is not None:
            audio_status = (
                "listening" if self.config.get("audio_enabled")
                else "off")
            if self.config.get("audio_enabled"):
                audio_status = getattr(
                    source, "audio_status", "no_audio") or "no_audio"
            audio_last_rms = getattr(source, "last_rms", None)
            audio_last_spike_at = getattr(source, "last_spike_at", None)
            audio_error = getattr(source, "last_error", None)
            audio_windows = int(getattr(source, "audio_windows", 0) or 0)
            audio_ffmpeg_alive = bool(getattr(source, "ffmpeg_alive", False))
        return {
            "camera_status": self.camera_status(),
            "capture_schedule": self._staggered_capture.status() if self._staggered_capture else None,
            "model_checks": self._model_checks,
            "last_frame_at": self._last_frame_at,
            "frame_failures": self._consec_failures,
            "last_error": self._last_camera_error,
            # Inference source (v1.12.0): which feed detection
            # reads from, and which camera/URL it is — the
            # panel, the full report and the diagnostics all
            # read these, never a guess.
            "source_mode": self.source_mode,
            "source_label": self.source_label(),
            # HTTP-JPEG facts (exact URL when configured; the
            # label above already redacts only credentials).
            "snapshot_url": str(
                self.config.get("snapshot_url", "")).strip(),
            "http_jpeg_url": str(
                self.config.get("snapshot_url", "")).strip(),
            "http_jpeg_last_success_at": (
                getattr(self.http_jpeg_source,
                        "last_success_at", None)
                if self.http_jpeg_source is not None else None),
            "http_jpeg_frame_age_s": (
                self.http_jpeg_source.frame_age_seconds()
                if self.http_jpeg_source is not None else None),
            "http_jpeg_frozen": bool(
                self.http_jpeg_source is not None
                and self._stale and self.source_mode == "http_jpeg"),
            "http_jpeg_error": (
                getattr(self.http_jpeg_source, "last_error", None)
                if self.http_jpeg_source is not None else None),
            # The second angle is deliberately a Home Assistant snapshot
            # source, not another continuously-open stream.  Expose its
            # actual configured entity/cadence so Settings can describe both
            # camera roles without pretending the old compatibility option is
            # what Blink uses.
            "secondary_camera": {
                "label": "Second camera",
                "entity": self.fallback_camera_entity,
                "scan_interval_seconds": self.fallback_scan_interval,
                "mode": self.fallback_source_mode,
            },
            # Model provenance (v1.12.0): engine, real provider,
            # SHA + verification, label map, classes.
            "model_provenance": (
                getattr(self.detector, "provenance", None)
                or model_provenance(self.detector, self.config)),
            "audio_enabled": bool(self.config.get("audio_enabled")),
            "audio_status": audio_status,
            "audio_last_rms": audio_last_rms,
            "audio_last_spike_at": audio_last_spike_at,
            "audio_last_handling": self._last_handling,
            "audio_error": audio_error,
            "audio_windows": audio_windows,
            "audio_ffmpeg_alive": audio_ffmpeg_alive,
            "camera_activity_signals": {
                name: dict(value)
                for name, value in self._camera_signal_state.items()
            },
            "lesson_collection": self._lesson_candidate_status(),
            # Video decode (v1.11.0, old hardware): which
            # decode the RTSP source is using, and whether
            # the VA-API attempt failed and fell back to CPU.
            "hwaccel": (getattr(source, "hwaccel", "cpu")
                        if source is not None else "cpu"),
            "vaapi_fallback": (bool(getattr(
                source, "vaapi_fallback", False))
                if source is not None else False),
            # Scan timing + decode check (v1.12.34): last
            # inference time in ms (None when the last scan
            # reused an identical frame), and RTSP ffmpeg
            # respawns this run — the panel's live-event
            # ring turns a rising count into one event.
            "last_inference_ms": getattr(
                self, "_last_inference_ms", None),
            "rtsp_reconnects": (
                int(getattr(self.rtsp_source, "reconnects", 0))
                if self.rtsp_source is not None else 0),
            # CPU logger (v1.12.43): latest sampled add-on
            # process CPU percent (host-capacity normalised),
            # or None before the first sample. The panel stores
            # it via PanelState.update(); it is not a new
            # control, only the logged number surfaced.
            "process_cpu_percent": (
                getattr(self.cpu_logger, "last_pct", None)
                if getattr(self, "cpu_logger", None) is not None
                else None),
        }

    def _start_return_investigation(self, reason: str) -> None:
        """Escalate briefly after a credible return/removal signal.

        The sensor does not decide presence.  It merely asks the normal
        model path for an immediate primary check and a fresh Blink second
        view, then keeps that second view frequent for a bounded window.
        """
        current = self._published.get("bearded_dragon")
        if current is not None and current[0]:
            return
        now_mono = time.monotonic()
        self._activity_burst_until_mono = (
            now_mono + self.activity_burst_seconds)
        self._activity_burst_force_blink = True
        log.info(
            "return investigation: %ss with fresh Blink every %ss (%s)",
            self.activity_burst_seconds,
            self.activity_burst_blink_seconds,
            reason,
        )

    def _fetch_second_camera_snapshot(self) -> bytes:
        """Fetch one genuinely fresh still from the second camera slot."""
        self._second_camera_capture_verified = False
        if self.fallback_source_mode == "http_jpeg":
            if self.fallback_http_jpeg_source is None:
                raise HAError("Second camera JPEG URL is not configured")
            return self.fallback_http_jpeg_source.fetch()
        if self.fallback_source_mode == "direct_rtsp":
            if self.fallback_rtsp_source is None:
                raise HAError("Second camera RTSP stream is not configured")
            frame, _seq = self.fallback_rtsp_source.latest()
            if frame is None:
                raise HAError("Second camera RTSP stream has no frame yet")
            return frame
        entity = self.fallback_camera_entity
        # Blink Live's camera_proxy is a cache. Its dedicated service is the
        # authoritative fresh-capture operation: it returns only after the
        # camera command has completed and the cache has been replaced. Do
        # not abort it after two seconds and do not reject an unchanged JPEG:
        # a motionless Spike can produce byte-identical real captures.
        if str(entity or "").startswith("camera.blink_live_"):
            fresh = self.ha.capture_blink_snapshot(entity)
            self._second_camera_capture_verified = True
            now = time.monotonic()
            self._blink_capture_successes = getattr(self, "_blink_capture_successes", 0) + 1
            if now - getattr(self, "_last_blink_capture_log", 0.) >= 60:
                log.info("Blink fresh capture completed: captures=%s jpeg_bytes=%s",
                         self._blink_capture_successes, len(fresh))
                self._last_blink_capture_log = now
            return fresh
        return self.ha.fetch_snapshot(entity)

    def _poll_camera_activity_signals(self, now_dt: datetime) -> None:
        """Read configured camera motion/noise sensors without inferring pet presence."""
        for name, entity in self._camera_signal_config:
            entity = entity.strip()
            if not entity:
                continue
            prior = self._camera_signal_state.get(name, {})
            try:
                state = self.ha.get_state(entity)
                active = bool(state) and str(state.get("state", "")).lower() == "on"
                error = None
            except Exception as exc:
                active = False
                error = str(exc)
            current = {"entity_id": entity, "active": active,
                       "last_seen": prior.get("last_seen"), "error": error}
            if active:
                current["last_seen"] = now_dt.isoformat()
            self._camera_signal_state[name] = current
            if active and not bool(prior.get("active")):
                log.info("camera activity signal: %s (%s)", name, entity)
                if (name != "Tapo noise" and
                        time.monotonic() - self._last_activity_scan_request_mono
                        >= self._activity_scan_min_seconds):
                    self._activity_scan_requested = True
                    self._last_activity_scan_request_mono = time.monotonic()
                    log.info("camera activity requested an immediate scan: %s", name)
                if name != "Tapo noise":
                    self._start_return_investigation(name)
                if self.tracker is not None:
                    try:
                        self.tracker.record_event(
                            now_dt, "bearded_dragon", "camera_activity",
                            detail=f"{name} reported activity ({entity})")
                    except Exception:
                        log.debug("camera activity event record failed", exc_info=True)
                if self.panel is not None:
                    try:
                        self.panel.add_event("camera_activity", "bearded_dragon",
                                             now_dt.isoformat())
                    except Exception:
                        log.debug("camera activity panel event failed", exc_info=True)
            if name == "Tapo noise":
                # The sensor is binary, not a dB meter.  Accumulate its ON
                # samples in a short rolling window; one blip is ignored.
                window = int(self.config.get("tapo_noise_window_seconds", 30))
                sample_every = int(self.config.get(
                    "camera_signal_poll_seconds", 2))
                cutoff = now_dt.timestamp() - window
                self._sensor_noise_samples = [
                    stamp for stamp in self._sensor_noise_samples
                    if stamp.timestamp() >= cutoff]
                if active and (not self._sensor_noise_samples or
                               (now_dt - self._sensor_noise_samples[-1]
                                ).total_seconds() >= sample_every * 0.75):
                    self._sensor_noise_samples.append(now_dt)
                on_seconds = min(
                    window, len(self._sensor_noise_samples) * sample_every)
                qualified = on_seconds >= int(self.config.get(
                    "tapo_noise_min_seconds", 10))
                current["noise_on_seconds_window"] = on_seconds
                current["noise_window_seconds"] = window
                current["noise_qualified"] = qualified
                if qualified and not self._sensor_noise_qualified:
                    self._sensor_noise_spikes.append(now_dt)
                    self._start_return_investigation("Tapo noise cluster")
                    self._activity_scan_requested = True
                    self._last_activity_scan_request_mono = time.monotonic()
                    log.info(
                        "Tapo noise qualified: about %ss ON in %ss",
                        on_seconds, window)
                self._sensor_noise_qualified = qualified

    def _http_jpeg_transient_failure(self) -> bool:
        """True for a transient HTTP-JPEG gap (v1.12.23).

        http_jpeg mode only, after at least one good frame, and
        fewer than offline_threshold (3) consecutive failures.
        During such a gap the source is NOT flipped to
        "no frame", the panel/diagnostics status stays
        "Connected — receiving frames", and _last_fetch_ok stays
        True, so diagnostics do not flip to "offline" either.
        Presence is already untouched by a failed cycle (a
        failed fetch publishes nothing — see run_once), so a
        transient gap can never publish a false absence. Once
        _consec_failures reaches offline_threshold the gap is
        declared: source flips to "no frame", status to
        unavailable, _last_fetch_ok to False, exactly as before.
        Before the first good frame (_had_frame False) there is
        no last frame to keep, so a failure is never transient.
        RTSP / Home Assistant modes never return True here.
        """
        return (self.source_mode == "http_jpeg"
                and self._had_frame
                and 0 < self._consec_failures < self.offline_threshold)

    def _note_source_change(self, status: str,
                            reason: str | None = None) -> None:
        """Record + log every frame-source change, never silently.

        The history tracks the frame source — "stream" /
        "snapshot" / "no frame" — because that is what the
        owner needs to see changing. The first state of a run
        is recorded too (from "none"). This method only dedups
        and records.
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
        log.info("camera source changed: %s -> %s (%s)",
                 entry["from"], status, entry["reason"])
        self._last_source = status

    def test_camera_connection(self) -> dict:
        """Test the chosen inference source (panel button).

        RTSP: no new connection is opened — it reports what the
        shared RTSP source is doing right now. HA: one
        camera_proxy snapshot for the configured entity — does
        it answer, and does it return a JPEG? A 404 is reported
        plainly as "camera not found in Home Assistant". No
        adoption, no source switch — the worker only reports.
        Returns {"ok": bool, "detail": str, "cameras": [...]}.
        """
        if self.source_mode == "home_assistant_camera":
            return self._test_ha_camera_connection()
        if self.source_mode == "http_jpeg":
            return self._test_http_jpeg_connection()
        source = self.rtsp_source
        if source is None:
            return {"ok": False,
                    "detail": "No live stream URL set — paste the "
                              "camera's RTSP URL in Settings (Camera "
                              "& scanning) first.",
                    "cameras": []}
        try:
            source_ok = source.ok()
        except Exception:
            source_ok = False
        if source_ok:
            return {"ok": True,
                    "detail": "RTSP stream is delivering frames.",
                    "cameras": [self.entity]}
        detail = getattr(source, "last_error", None) or "connecting"
        return {"ok": False,
                "detail": "RTSP stream is not delivering frames: "
                          f"{detail}",
                "cameras": [self.entity]}

    def _test_http_jpeg_connection(self) -> dict:
        """One bounded poll of the configured HTTP-JPEG URL.

        Reports the exact URL (credential-redacted only if it
        carries credentials), HTTP status and JPEG validity.
        No fallback to RTSP or HA is ever attempted here.
        """
        url = str(self.config.get("snapshot_url", "")).strip()
        if not url:
            return {"ok": False,
                    "detail": "No snapshot URL set — paste the JPEG "
                              "URL in Settings (Camera & scanning) first.",
                    "cameras": []}
        source = self.http_jpeg_source
        if source is None:
            source = HttpJpegSource(
                url, timeout=float(self.config.get(
                    "http_jpeg_timeout_seconds", 5)))
        try:
            jpeg = source.fetch()
        except HttpJpegError as exc:
            return {"ok": False, "detail": str(exc), "cameras": []}
        except Exception as exc:
            return {"ok": False,
                    "detail": f"HTTP-JPEG source {redact_url_credentials(url)} "
                              f"request failed: {exc}",
                    "cameras": []}
        if len(jpeg) < 100:
            return {"ok": False,
                    "detail": f"HTTP-JPEG source "
                              f"{redact_url_credentials(url)} returned a "
                              "JPEG too small to be a frame.",
                    "cameras": []}
        return {"ok": True,
                "detail": f"HTTP-JPEG source "
                          f"{redact_url_credentials(url)} answered and "
                          "returned a JPEG image.",
                "cameras": []}

    def _test_ha_camera_connection(self) -> dict:
        """One snapshot test for the HA camera (see above)."""
        if not self.entity:
            return {"ok": False,
                    "detail": "No camera entity configured — type "
                              "the camera entity id in Settings "
                              "(Camera & scanning) first.",
                    "cameras": []}
        fetch_snapshot = getattr(self.ha, "fetch_snapshot", None)
        if fetch_snapshot is None:
            return {"ok": False,
                    "detail": "Home Assistant camera fetch is not "
                              "available in this run.",
                    "cameras": [self.entity]}
        try:
            jpeg = fetch_snapshot(self.entity)
        except CameraUnavailable as exc:
            return {"ok": False,
                    "detail": f"camera not found in Home Assistant: "
                              f"{self.entity} — {exc}",
                    "cameras": [self.entity]}
        except Exception as exc:
            return {"ok": False,
                    "detail": f"Home Assistant camera {self.entity} "
                              f"did not return a frame: {exc}",
                    "cameras": [self.entity]}
        if len(jpeg) < 100 or not jpeg.startswith(b"\xff\xd8"):
            return {"ok": False,
                    "detail": f"Home Assistant camera {self.entity} "
                              "did not return a JPEG image.",
                    "cameras": [self.entity]}
        return {"ok": True,
                "detail": f"Home Assistant camera {self.entity} "
                          "answered and returned a JPEG image.",
                "cameras": [self.entity]}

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
                from model_download import EXPECTED_V3_SHA256 as _V3PIN
                sha_matches = digest.hexdigest() in (EXPECTED_SHA256, _V3PIN)
            except Exception:
                sha_matches = None
        return {
            # Which path the last good frame actually came
            # from ("rtsp" / "stream" / "snapshot", None before
            # the first good frame), and the chosen source's
            # plain-words connection status.
            "camera_status": self.camera_status(),
            "frame_source": self._last_frame_source,
            "frame_at": (self._last_frame_at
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
            "motion_enabled": bool(self.config.get("motion_enabled", True)),
            "activity_enabled": bool(self.config.get("activity_enabled")),
            "activity_db_ok": self.tracker is not None,
            # Inference source (v1.12.0): what diagnostics
            # (app/diagnostics.py) names as the active source.
            "source_mode": self.source_mode,
            "source_label": self.source_label(),
            "snapshot_url": str(
                self.config.get("snapshot_url", "")).strip(),
            "http_jpeg_last_success_at": (
                getattr(self.http_jpeg_source,
                        "last_success_at", None)
                if self.http_jpeg_source is not None else None),
            "http_jpeg_frame_age_s": (
                self.http_jpeg_source.frame_age_seconds()
                if self.http_jpeg_source is not None else None),
            "http_jpeg_frozen": bool(
                self.http_jpeg_source is not None
                and self._stale and self.source_mode == "http_jpeg"),
            "http_jpeg_error": (
                getattr(self.http_jpeg_source, "last_error", None)
                if self.http_jpeg_source is not None else None),
            # Model provenance (v1.12.0): engine, real provider,
            # SHA + verification, label map, classes — recorded
            # at load by app/detector.py, never guessed.
            "model_provenance": (
                getattr(self.detector, "provenance", None)
                or model_provenance(self.detector, self.config)),
            # Audio / handling (v1.11.0): what the audio
            # check (app/diagnostics.py) reads.
            "audio_enabled": bool(self.config.get("audio_enabled")),
            "audio_status": (
                getattr(self._audio_source_obj(), "audio_status", "off")
                if self._audio_source_obj() is not None else "off"),
            "audio_error": (
                getattr(self._audio_source_obj(), "last_error", None)
                if self._audio_source_obj() is not None else None),
            # Audio verifiability (v1.12.50): last RMS unrounded,
            # windows measured, and whether the ffmpeg process is
            # alive — so a live bundle can prove deaf vs
            # silent-track vs no-track, not just "listening".
            "audio_last_rms": (
                getattr(self._audio_source_obj(), "last_rms", None)
                if self._audio_source_obj() is not None else None),
            "audio_windows": (
                int(getattr(self._audio_source_obj(), "audio_windows", 0) or 0)
                if self._audio_source_obj() is not None else 0),
            "audio_ffmpeg_alive": (
                bool(getattr(self._audio_source_obj(), "ffmpeg_alive", False))
                if self._audio_source_obj() is not None else False),
            # Audio track (v1.12.62): which of the stream's
            # audio tracks the listener is decoding (0-based),
            # so a bundle can show the track hunt's position.
            "audio_stream_index": (
                int(getattr(self._audio_source_obj(),
                            "audio_stream_index", 0) or 0)
                if self._audio_source_obj() is not None else 0),
            # Video decode (v1.11.0, old hardware): VA-API
            # (GPU) or CPU, and whether VA-API failed and
            # fell back to CPU.
            "hwaccel": (
                getattr(self.rtsp_source, "hwaccel", "cpu")
                if self.rtsp_source is not None else "cpu"),
            "vaapi_fallback": (
                bool(getattr(self.rtsp_source, "vaapi_fallback",
                             False))
                if self.rtsp_source is not None else False),
            # RTSP reconnects (v1.12.0): how many times the
            # shared source respawned ffmpeg this run.
            "rtsp_reconnects": (
                int(getattr(self.rtsp_source, "reconnects", 0))
                if self.rtsp_source is not None else 0),
            # CPU SIMD (v1.12.0): the E7500 test PC has no AVX2,
            # so the legacy-CPU runtime is what runs inference
            # there — reported here so the owner can see it.
            "cpu_avx2": cpu_features()["avx2"],
        }

    def run_diagnostics(self) -> dict:
        """Run all checks; returns {checks, summary, at}."""
        checks = run_checks(self.diagnostics_state())
        from diagnostics import diagnostics_summary
        return {"checks": checks,
                "summary": diagnostics_summary(checks),
                "at": datetime.now().astimezone().isoformat()}

    def _release_detection_stream(self) -> None:
        """Release detection's hold on the shared HA stream.

        Frees the Tapo stream slot the moment the stream
        fails. A no-op when detection holds nothing. The
        panel's live view holds its own acquires on the same
        stream object, so releasing detection's hold never
        stops a viewer. HA mode only.
        """
        if not self._detection_stream_held:
            return
        self._detection_stream_held = False
        if self.ha_stream is None:
            return
        try:
            self.ha_stream.release()
        except Exception:
            log.debug("releasing detection stream hold failed",
                      exc_info=True)

    def _detect_camera(self, slot, detector, jpeg):
        size = getattr(detector, "camera_input_size", None)
        width = size if size is not None else int(self.config.get("analysis_width", 640))
        frame = _frame_array(jpeg, width)
        detections = detector.detect(frame)
        if size is not None:
            logged = getattr(self, "_camera_inference_verified", None)
            if logged is None:
                logged = self._camera_inference_verified = set()
            if slot not in logged:
                log.info("Camera inference verified slot=%s sha256=%s frame=%sx%s tensor=%sx%s",
                         slot, detector.model_sha256, frame.shape[1], frame.shape[0], size, size)
                logged.add(slot)
        return frame, detections

    def _fetch_frame_from_http_jpeg(self) -> bytes:
        """One frame from the HTTP-JPEG source — http_jpeg only.

        Exactly one bounded request to snapshot_url, HTTP 200
        + valid JPEG required. Any failure raises HAError
        (the cycle's camera-failure path): the camera is
        reported unavailable and no false absence is published.
        Never falls back to RTSP or Home Assistant.
        """
        source = self.http_jpeg_source
        if source is None:
            url = str(self.config.get("snapshot_url", "")).strip()
            if not url:
                raise HAError(
                    "no snapshot URL set — paste the JPEG URL in "
                    "Settings (Camera & scanning); detection is waiting")
            source = HttpJpegSource(
                url, timeout=float(self.config.get(
                    "http_jpeg_timeout_seconds", 5)))
            self.http_jpeg_source = source
        try:
            return source.fetch()
        except HttpJpegError as exc:
            raise HAError(str(exc)) from exc

    def _fetch_frame_from_ha(self):
        """One fresh frame from the configured Home Assistant camera.

        Production does one bounded ``camera_proxy`` snapshot per scan;
        it does not keep a duplicate live stream open. An injected stream
        is retained only for isolated tests.
        """
        if not self.entity:
            raise HAError(
                "no camera entity configured — type the camera "
                "entity id in Settings (Camera & scanning); "
                "detection is waiting")
        stream = self.ha_stream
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
        # v1.12.3: only the configured entity is ever tried —
        # the owner typed this one; no other camera is tried
        # on any failure (no discovery, no fallback).
        try:
            jpeg = fetch_snapshot(self.entity)
        except CameraUnavailable as exc:
            raise HAError(
                "camera not found in Home Assistant: "
                f"{self.entity} could not serve a frame: {exc}")
        self._last_frame_source = "snapshot"
        return jpeg, "snapshot", self.entity

    def _fetch_frame(self):
        """One frame from the ONE chosen inference source.

        Dispatches on source_mode (v1.12.0) — there is no
        silent fallback between sources: direct_rtsp reads
        the shared RTSP source only, home_assistant_camera
        reads the HA chain only (_fetch_frame_from_ha). A
        successful fetch records the frame time and marks
        that a frame has arrived. Raises HAError when the
        chosen source cannot serve a frame — the cycle then
        counts as a camera failure and detection publishes
        nothing, instead of pretending a frame was processed.
        Returns (jpeg_bytes, "rtsp"|"stream"|"snapshot", entity_id).
        Single-threaded by construction: run_once is the
        only caller and the worker loop is sequential, so
        frame requests can never overlap.
        """
        if self.source_mode == "home_assistant_auto":
            # Stale auto config: wait with the plain message —
            # never silently pick a camera or switch source.
            raise HAError(AUTO_REMOVED_MESSAGE)
        if self.source_mode == "http_jpeg":
            jpeg = self._fetch_frame_from_http_jpeg()
            self._had_frame = True
            self._last_frame_at = datetime.now().astimezone().isoformat()
            self._last_frame_source = "http_jpeg"
            return jpeg, "http_jpeg", self.entity
        if self.source_mode == "home_assistant_camera":
            jpeg, source, entity = self._fetch_frame_from_ha()
            self._had_frame = True
            self._last_frame_at = datetime.now().astimezone().isoformat()
            return jpeg, source, entity
        source = self.rtsp_source
        if source is None:
            raise HAError(
                "no live stream URL set — paste the camera's RTSP "
                "URL in Settings (Camera & scanning); detection "
                "is waiting")
        try:
            jpeg, _seq = source.latest()
            source_ok = source.ok()
        except Exception as exc:
            raise HAError(
                f"RTSP stream read failed: {exc}") from exc
        if jpeg is None or not source_ok:
            detail = getattr(source, "last_error", None) or (
                "connecting" if getattr(source, "status", "")
                == "connecting" else "no fresh frame")
            raise HAError(
                f"RTSP stream is not delivering frames ({detail})")
        self._had_frame = True
        self._last_frame_at = datetime.now().astimezone().isoformat()
        self._last_frame_source = "rtsp"
        return jpeg, "rtsp", self.entity

    def stop_sources(self) -> None:
        """Stop the active frame source (shutdown): the shared
        RTSP source in RTSP mode, the shared HA stream in HA
        mode. The source that never ran is never touched.
        HTTP-JPEG holds no video session, so there is nothing
        video to stop in http_jpeg mode — but its separate
        audio-only RTSP listener, if running, is stopped here
        too, so no ffmpeg audio process is orphaned."""
        if self._staggered_capture is not None:
            self._staggered_capture.stop()
        source = self.rtsp_source
        if source is not None:
            try:
                source.stop()
            except Exception:
                log.debug("stopping RTSP source failed", exc_info=True)
        stream = self.ha_stream
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                log.debug("stopping HA stream failed", exc_info=True)
        audio = self.audio_source
        if audio is not None:
            try:
                audio.stop()
            except Exception:
                log.debug("stopping RTSP audio listener failed",
                          exc_info=True)

    def cycle_interval(self) -> float:
        """Seconds to wait between scan cycles.

        The base scan_interval while the camera answers; while
        it keeps failing, the wait doubles every 3 consecutive
        failures (10s -> 20s -> 40s), capped at 60s — bounded
        exponential backoff, so an RTSP stream that is refusing
        connections is not hammered every 10 seconds. A good
        frame resets it (via _consec_failures).
        """
        if self.source_mode == "http_jpeg":
            base = int(self.config.get("http_jpeg_scan_interval", 2))
        else:
            base = int(self.config.get("scan_interval", 10))
        if (self._away_sampling_active and
                self._fallback_absence_confirmed):
            # Confirmed away: keep a modest primary check for reappearance,
            # but do not spend a full inference every five seconds.  A motion
            # or sustained-noise edge still breaks the wait immediately.
            base = self.away_primary_scan_seconds
        step = self._consec_failures // 3
        return float(min(60, base * (2 ** step)))

    def _model_check(self, dets, *, active, enabled, ms, reused):
        """One model's panel check entry (v1.12.76 dual-model).

        The model's own verdict on this cycle's still: found
        (best find at/above the working threshold), maybe
        (best find in the unsure band), none, or off /
        unavailable when the model did not run. Carries the
        best box, its confidence, the model's own class
        label, and the model's last inference time in ms
        (None when the result was reused or the model did
        not run) \u2014 the Live overlay draws from this, and
        the owner can see what each model costs per check.
        """
        entry = {"active": bool(active), "enabled": bool(enabled),
                 "state": "off", "box": None, "confidence": None,
                 "label": None, "ms": ms, "reused": bool(reused)}
        if not active:
            entry["state"] = "unavailable" if enabled else "off"
            return entry
        if not dets:
            entry["state"] = "none"
            return entry
        best = max(dets, key=lambda d: d.confidence)
        entry["confidence"] = float(best.confidence)
        entry["label"] = best.label
        if best.confidence >= self.low:
            entry["state"] = ("found" if best.confidence >= self.threshold
                              else "maybe")
            entry["box"] = [float(best.x1), float(best.y1),
                            float(best.x2), float(best.y2)]
        else:
            entry["state"] = "none"
        return entry

    def run_once(self, capture=None) -> dict:
        """One frame -> detect -> publish cycle. Returns a summary dict."""
        summary = {
            "camera_ok": True,
            "present": {},
            "uncertain_saved": None,
            "snapshot_saved": None,
        }
        self._poll_camera_activity_signals(datetime.now().astimezone())
        slot = capture.get('camera') if capture else None
        reused_primary = slot == 'secondary'
        try:
            if reused_primary:
                if self._staggered_primary is None:
                    log.warning('Secondary capture ready; primary camera has not supplied a usable frame yet')
                    return summary
                jpeg,frame_source,frame_entity,captured_at = self._staggered_primary
            else:
                if capture is not None:
                    if capture.get('error'):raise HAError(str(capture['error']))
                    jpeg,frame_source,frame_entity = capture['value']
                    captured_at=datetime.fromtimestamp(capture['wall_finished']).astimezone().isoformat()
                else:
                    with self._camera_capture_gates['primary']:
                        jpeg,frame_source,frame_entity = self._fetch_frame()
                    captured_at=datetime.now().astimezone().isoformat()
                self._staggered_primary=(jpeg,frame_source,frame_entity,captured_at)
        except HAError as exc:
            # Camera down ≠ animal absent: publish nothing this cycle.
            # The failure means the RTSP stream could not serve
            # a frame this cycle (_fetch_frame names what was
            # tried). No frame means no detection this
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
            self._consec_failures += 1
            # HTTP-JPEG transient tolerance (v1.12.23): 1-2
            # failed polls after a good frame (e.g. a single
            # go2rtc HTTP 500) do NOT flip the source to
            # "no frame" and do NOT flip _last_fetch_ok /
            # panel camera_ok to False — the last good frame
            # stays displayed and presence stays as last
            # published. Only at offline_threshold (3)
            # consecutive failures is the gap declared.
            # Other sources keep the old behaviour: first
            # failure flips immediately.
            _transient = self._http_jpeg_transient_failure()
            if _transient:
                log.debug(
                    "HTTP-JPEG transient failure %d/3 — source "
                    "stays http_jpeg, not flipped to no frame: %s",
                    self._consec_failures, _msg)
            else:
                self._last_fetch_ok = False
                # History tracks the frame source: no frame came
                # from anywhere this cycle.
                self._note_source_change("no frame", reason=_msg)
            self._note_failure_today()
            if self._consec_failures >= self.offline_threshold and \
                    not self._offline_bout_open:
                self._offline_bout_open = True
                _who = self.entity or self.source_label()
                _from = ("from the RTSP stream" if self.source_mode
                         == "direct_rtsp" else
                         "from the HTTP-JPEG source" if self.source_mode
                         == "http_jpeg" else "from Home Assistant")
                _until = ("until the stream answers" if self.source_mode
                          == "direct_rtsp"
                          else "until the camera answers")
                self._notify_camera_event(
                    "camera_offline",
                    "Bearded Dragon Detector: camera offline",
                    f"Camera {_who} could not be fetched "
                    f"{_from} "
                    f"{self._consec_failures} times in a row. "
                    f"Detection is paused {_until} "
                    f"again — presence has not changed, a failed "
                    f"camera is not an absent animal.")
            # Audio still listens while the camera is down: a
            # spike is noted so it can still correlate with a
            # presence change once frames return. Presence is
            # unknown (no frame), so nothing is concluded.
            self._handle_audio(datetime.now().astimezone(), None)
            heartbeat_due = (
                time.monotonic() - self._last_publish_at) >= self.heartbeat
            if self.tracker is not None:
                # The tracker counts camera-down time as unknown; it
                # never opens or closes a session because of it.
                now_dt = datetime.now().astimezone()
                for cls in self.classes:
                    if cls == "bearded_dragon":
                        self.pet_tracker.update(now_dt, [])
                    events = self.tracker.observe(
                        now_dt, cls, None, camera_ok=False)
                    self._handle_activity_events(events)
                self._publish_activity(heartbeat_due)
                self.export_activity()
            self._publish_diagnostics(heartbeat_due)
            if self.panel is not None:
                self.panel.update(
                    camera_ok=(True if _transient else False),
                    failures_today=self._failures_today,
                    camera_error=self._last_camera_error,
                    candidate=None,
                    detections=[],
                    source_history=list(self._source_history),
                    inference_reused=self._inference_reused,
                    inference_runs=self._inference_runs,
                    **self._panel_state())
            return summary
        # Camera health: a successful fetch closes any offline bout
        # (one recovery notification), and the frame hash drives
        # frozen-frame (stale image) detection.
        if not reused_primary:
            if self._offline_bout_open:
                self._offline_bout_open = False
                _who = self.entity or self.source_label()
                self._notify_camera_event(
                    "camera_recovered",
                    "Bearded Dragon Detector: camera recovered",
                    f"Camera {_who} is fetching frames again "
                    f"after {self._consec_failures} failed attempt(s).")
            self._consec_failures = 0
            self._last_fetch_ok = True
            self._last_camera_error = None
        self._last_frame_iso = captured_at
        # History tracks the frame source: which path this
        # frame actually came from.
        self._note_source_change(
            frame_source, reason=f"frame from {frame_source}")
        if not reused_primary:
            self._update_frame_streak(jpeg)

        # HTTP-JPEG frozen feed: a reachable endpoint returning
        # the identical image past http_jpeg_frozen_seconds is
        # NOT fresh evidence. Skip inference and publishing
        # for this cycle (presence stays as last published —
        # no false absence, no false presence from a stale
        # picture). Recovery is immediate: a changed image
        # clears _stale in _update_frame_streak above.
        if self.source_mode == "http_jpeg" and self._stale and not reused_primary:
            summary["camera_ok"] = False
            self._last_camera_error = (
                "HTTP-JPEG feed frozen — identical image for "
                f"over {int(float(self.config.get('http_jpeg_frozen_seconds', 60)))} "
                "seconds, not fresh evidence")
            self._note_source_change("frozen", reason=self._last_camera_error)
            if self.panel is not None:
                self.panel.update(
                    camera_ok=False,
                    stale=True,
                    failures_today=self._failures_today,
                    camera_error=self._last_camera_error,
                    candidate=None,
                    detections=[],
                    source_history=list(self._source_history),
                    inference_reused=self._inference_reused,
                    inference_runs=self._inference_runs,
                    **self._panel_state())
            return summary

        # Detector unavailable (v1.12.58): motion is off and the
        # AI model is not running, so this cycle cannot detect
        # anything. Like a camera failure, that is NOT an absent
        # animal: publish nothing, the tracker counts the time as
        # unknown, and the panel shows the unavailable mode with
        # no detections. The camera itself is fine — it fetched
        # the frame this gate sits behind.
        if getattr(self.detector, "mode", "") == "unavailable" \
                and self.internet_detector is None:
            summary["detector_ok"] = False
            now_dt = datetime.now().astimezone()
            # Presence is unknown (no detector at all), so audio
            # concludes nothing — same as the camera-down path.
            self._handle_audio(now_dt, None)
            heartbeat_due = (
                time.monotonic() - self._last_publish_at) >= self.heartbeat
            if self.tracker is not None:
                # The tracker counts detector-down time as
                # unknown; it never opens or closes a session
                # because of it.
                for cls in self.classes:
                    if cls == "bearded_dragon":
                        self.pet_tracker.update(now_dt, [])
                    events = self.tracker.observe(
                        now_dt, cls, None, camera_ok=False)
                    self._handle_activity_events(events)
                self._publish_activity(heartbeat_due)
                self.export_activity()
            self._publish_diagnostics(heartbeat_due)
            if self.panel is not None:
                self.panel.update(
                    camera_ok=True,
                    failures_today=self._failures_today,
                    camera_error=None,
                    candidate=None,
                    detections=[],
                    source_history=list(self._source_history),
                    inference_reused=self._inference_reused,
                    inference_runs=self._inference_runs,
                    **self._panel_state())
            return summary

        # v1.10.0 CPU saving: a byte-identical frame from an
        # expensive model detector (ONNX/NCNN — the flag is only
        # set there) reuses the last inference instead of
        # re-running the model on the same picture. Time-in-zone
        # is still credited every cycle below, and the frozen
        # frame check above is separate: a still animal is NOT
        # a frozen camera — frozen only fires after
        # frozen_frame_seconds of identical frames.
        frame_hash = self._last_frame_hash
        if ((reused_primary or getattr(self.detector, "reuse_on_identical_frame", False))
                and frame_hash is not None
                and frame_hash == self._last_inference_hash
                and self._last_inference is not None):
            detections = list(self._last_inference)
            home_dets = list(self._last_home_inference or [])
            net_dets = list(self._last_net_inference or [])
            self._inference_reused += 1
            # Reused, not re-run: no new timing to report,
            # so the panel says reused instead of showing
            # a stale millisecond figure as if it were new.
            self._last_inference_ms = None
            self._last_internet_ms = None
            model_reused = True
        else:
            _t0 = time.perf_counter()
            frame, detections = self._detect_camera("primary", self.detector, jpeg)
            self._last_inference_ms = (
                time.perf_counter() - _t0) * 1000.0
            home_dets = [d for d in detections
                         if d.label not in IGNORED_CLASSES]
            net_dets = []
            self._last_internet_ms = None
            if self.internet_detector is not None:
                # Dual-model (v1.12.76): the SAME still, checked
                # by the internet model right after the home
                # model \u2014 sequentially, never overlapping, so
                # a dual cycle is simply a longer cycle (the
                # run_forever wait absorbs the extra time; no
                # queue forms and there is no catch-up burst).
                # The internet slot is dragon-only: lamp-class
                # noise is dropped on its own labels first,
                # then its finds are filed under the dragon
                # class for the union below.
                _t1 = time.perf_counter()
                raw_net = self.internet_detector.detect(frame)
                self._last_internet_ms = (
                    time.perf_counter() - _t1) * 1000.0
                net_dets = [
                    Detection(label="bearded_dragon",
                              confidence=d.confidence,
                              x1=d.x1, y1=d.y1, x2=d.x2, y2=d.y2)
                    for d in raw_net
                    if d.label not in IGNORED_CLASSES]
            detections = home_dets + net_dets
            self._last_inference_hash = frame_hash
            self._last_inference = list(detections)
            self._last_home_inference = list(home_dets)
            self._last_net_inference = list(net_dets)
            self._inference_runs += 1
            model_reused = False

        # Keep the primary result before the fallback can temporarily become
        # the active presence view.  Lesson collection needs a genuine TAPO
        # example and must never file a Blink JPEG under a TAPO label.
        primary_lesson_jpeg = jpeg
        primary_lesson_dets = list(home_dets + net_dets)
        primary_live_bundle = dict(jpeg=jpeg, home=list(home_dets), net=list(net_dets),
                                   detections=list(detections), source=frame_source,
                                   entity=frame_entity, at=self._last_frame_iso)

        # Both cameras are equal live candidates. Tapo is scanned on the
        # normal detector cadence and Blink is sampled on its own bounded
        # cadence; neither is a permanent fallback. Each fresh Blink result
        # is compared with the current Tapo result and the better view owns
        # the Live card (including its own frame-paired detections).
        primary_score = max((d.confidence for d in (home_dets + net_dets)
                             if d.label == "bearded_dragon"), default=0.0)
        primary_found = primary_score >= self.threshold
        self._dual_absence.observe(
            "primary", detected=primary_found, fresh=not model_reused,
            token=hashlib.sha256(primary_lesson_jpeg).hexdigest(),
            now=time.monotonic())
        burst_active = time.monotonic() < self._activity_burst_until_mono
        fallback_interval = (
            self.activity_burst_blink_seconds if burst_active
            else self.fallback_scan_interval)
        fallback_due = (
            self.fallback_camera_entity
            and (self._check_now_force_fallback
                 or self._activity_burst_force_blink
                 or time.monotonic() - self._last_fallback_attempt_mono
                 >= fallback_interval))
        if slot is not None:
            fallback_due = slot == 'secondary'
        fallback_jpeg = None
        fallback_dets = []
        fallback_stale = False
        fallback_confirmation_now = False
        fallback_captured_at = None
        display_frame_at = self._last_frame_iso
        if fallback_due:
            self._last_fallback_attempt_mono = time.monotonic()
            self._check_now_force_fallback = False
            self._activity_burst_force_blink = False
            try:
                # A fresh second-angle still, never a second held stream.
                if slot == 'secondary':
                    if capture.get('error'):raise HAError(str(capture['error']))
                    fallback_jpeg=capture['value']['jpeg']
                    self._second_camera_capture_verified=capture['value']['verified']
                    fallback_captured_at=datetime.fromtimestamp(capture['wall_finished']).astimezone().isoformat()
                else:
                    with self._camera_capture_gates['secondary']:
                        fallback_jpeg = self._fetch_second_camera_snapshot()
                    fallback_captured_at = datetime.now().astimezone().isoformat()
                fallback_start = time.perf_counter()
                _, fallback_dets = self._detect_camera(
                    "secondary", self.secondary_detector, fallback_jpeg)
                self._last_inference_ms = (
                    (self._last_inference_ms or 0.0)
                    + (time.perf_counter() - fallback_start) * 1000.0)
                fallback_dets = [d for d in fallback_dets
                                 if d.label not in IGNORED_CLASSES]
                fallback_score = max(
                    (d.confidence for d in fallback_dets
                     if d.label == "bearded_dragon"), default=0.0)
                fallback_hash = hashlib.sha256(fallback_jpeg).hexdigest()
                fallback_changed = fallback_hash != self._live_fallback_hash
                if fallback_changed:
                    self._live_fallback_hash = fallback_hash
                    self._live_fallback_changed_mono = time.monotonic()
                    self._live_fallback_stale = False
                else:
                    fallback_stale = (
                        not self._second_camera_capture_verified and
                        self._live_fallback_changed_mono > 0 and
                        time.monotonic() - self._live_fallback_changed_mono >=
                        self.fallback_snapshot_stale_seconds)
                    if fallback_stale and not self._live_fallback_stale:
                        self._live_fallback_stale = True
                        log.warning(
                            "Blink snapshot unchanged for %ss; returning Live to fresh TAPO frames",
                            self.fallback_snapshot_stale_seconds)
                # Live must prove the second-camera check happened when
                # TAPO missed.  This is intentionally independent from the
                # presence threshold: a fresh Blink frame with a 0% score is
                # still the correct image to show while the detector decides
                # whether Spike is there.
                if (not fallback_stale and not primary_found and
                        fallback_score >= primary_score):
                    self._live_fallback_jpeg = fallback_jpeg
                    self._live_fallback_dets = list(fallback_dets)
                    self._live_fallback_score = fallback_score
                    self._live_fallback_at = fallback_captured_at
                    home_dets = list(fallback_dets)
                    net_dets = []
                    detections = list(fallback_dets)
                    jpeg = fallback_jpeg
                    frame_source = "fallback_snapshot"
                    frame_entity = self.fallback_camera_entity
                    display_frame_at = self._live_fallback_at
                    log.info("Blink selected for Live after TAPO miss: %.0f%% vs TAPO %.0f%%",
                             fallback_score * 100, primary_score * 100)
                self._dual_absence.observe(
                    "secondary",
                    detected=fallback_score >= self.threshold and not fallback_stale,
                    fresh=not fallback_stale and (
                        fallback_changed or self._second_camera_capture_verified),
                    token=(time.monotonic() if self._second_camera_capture_verified
                           else fallback_hash),
                    now=time.monotonic())
                if fallback_score >= self.threshold and not fallback_stale:
                    self._fallback_absence_misses = 0
                    self._fallback_absence_frames = []
                    self._fallback_absence_confirmed = False
                    # Preserve the original timestamp for an unchanged Blink
                    # JPEG. The panel must never call cached bytes a new
                    # picture just because another fetch returned HTTP 200.
                    if fallback_changed or self._live_fallback_jpeg is None:
                        self._live_fallback_jpeg = fallback_jpeg
                        self._live_fallback_dets = list(fallback_dets)
                        self._live_fallback_score = fallback_score
                        self._live_fallback_at = fallback_captured_at
                    # A primary miss must visibly hand Live to the freshly
                    # checked second camera, even when Blink also scores 0.
                    # Otherwise the UI keeps showing TAPO and falsely looks
                    # as though Blink was skipped.  A positive TAPO result
                    # still wins normally; this is only the TAPO-missed
                    # two-camera review/confirmation case.
                    if (fallback_score > primary_score or
                            (not primary_found and
                             fallback_score >= primary_score)):
                        home_dets = list(self._live_fallback_dets)
                        net_dets = []
                        detections = list(self._live_fallback_dets)
                        jpeg = self._live_fallback_jpeg
                        frame_source = "fallback_snapshot"
                        frame_entity = self.fallback_camera_entity
                        display_frame_at = self._live_fallback_at
                        log.info("Blink selected for Live: %.0f%% vs TAPO %.0f%%",
                                 fallback_score * 100, primary_score * 100)
                    else:
                        # A fresh TAPO detection is at least as confident as
                        # Blink, so it is allowed to reclaim the Live card.
                        self._live_fallback_jpeg = None
                        self._live_fallback_dets = []
                        self._live_fallback_score = 0.0
                        self._live_fallback_at = None
                elif not fallback_stale:
                    # A fresh miss invalidates an older positive display score.
                    # Presence remains governed by the separate two-camera hold.
                    self._live_fallback_jpeg = None
                    self._live_fallback_dets = []
                    self._live_fallback_score = 0.0
                    self._live_fallback_at = None
                    # Keep only a tiny in-memory confirmation burst.  These
                    # frames become saved review/training candidates only
                    # after every Blink check in the burst also missed Spike.
                    self._fallback_absence_misses += 1
                    self._fallback_absence_frames.append(fallback_jpeg)
                    self._fallback_absence_frames = \
                        self._fallback_absence_frames[-self.absence_blink_confirmations:]
                    if self._dual_absence.confirmed(time.monotonic()):
                        # The promoted Blink still is no longer current
                        # evidence once Blink itself has completed the
                        # absence confirmation burst.
                        self._live_fallback_jpeg = None
                        self._live_fallback_dets = []
                        self._live_fallback_score = 0.0
                        self._live_fallback_at = None
                else:
                    # A cached second-angle still cannot prove either
                    # presence or absence. Keep the current presence state
                    # held while waiting for a genuinely new Blink picture.
                    self._live_fallback_jpeg = None
                    self._live_fallback_dets = []
                    self._live_fallback_score = 0.0
                    self._live_fallback_at = None
            except Exception as exc:
                # The primary frame remains valid. A failed optional second
                # view must not turn the whole detection cycle into a camera
                # failure or publish a false absence. It also must never
                # leave an older Blink JPEG on the Live card: without a
                # successful fresh capture, immediately return the display
                # to the current TAPO frame.
                self._live_fallback_jpeg = None
                self._live_fallback_dets = []
                self._live_fallback_score = 0.0
                self._live_fallback_at = None
                # The fetch may have returned bytes that are not a decodable
                # image. Never let those raw bytes reach the lesson collector
                # below, where they would otherwise become a broken Teach
                # thumbnail even though inference correctly failed.
                fallback_jpeg = None
                fallback_dets = []
                log.warning("fallback camera snapshot failed: %s", exc)
        elif primary_found:
            self._fallback_absence_misses = 0
            self._fallback_absence_frames = []
            self._fallback_absence_confirmed = False

        # Only three fresh misses from EACH camera within five minutes can
        # release the present hold. Missing/stale requests contribute nothing.
        dual_confirmed = self._dual_absence.confirmed(time.monotonic())
        fallback_confirmation_now = (
            dual_confirmed and not self._fallback_absence_confirmed)
        self._fallback_absence_confirmed = dual_confirmed

        # Between bounded Blink snapshots, keep Blink visibly promoted until
        # TAPO supplies a *better* current result.  This prevents the Live
        # card from flashing TAPO on every primary scan when Blink is the
        # useful angle for Spike's body or tail.
        if (self._live_fallback_jpeg is not None
                and frame_source != "fallback_snapshot"
                and primary_score <= self._live_fallback_score):
            jpeg = self._live_fallback_jpeg
            home_dets = list(self._live_fallback_dets)
            net_dets = []
            detections = list(self._live_fallback_dets)
            frame_source = "fallback_snapshot"
            frame_entity = self.fallback_camera_entity
            display_frame_at = self._live_fallback_at
        elif (self._live_fallback_jpeg is not None
              and primary_score > self._live_fallback_score):
            self._live_fallback_jpeg = None
            self._live_fallback_dets = []
            self._live_fallback_score = 0.0
            self._live_fallback_at = None

        # When neither camera detects Spike, alternate whole fresh frame
        # bundles on successive second-camera samples (normally 15 seconds).
        # This does not alter scan cadence, collection or absence confirmation.
        fresh_secondary = None
        if fallback_jpeg is not None and not fallback_stale:
            fresh_secondary = dict(jpeg=fallback_jpeg, home=list(fallback_dets), net=[],
                detections=list(fallback_dets), source="fallback_snapshot",
                entity=self.fallback_camera_entity,
                at=fallback_captured_at,
                score=max((d.confidence for d in fallback_dets if d.label=="bearded_dragon"),default=0.0))
        if fallback_due and fresh_secondary is None:
            self._live_miss_rotation.reset()
        # A retained positive second-camera result still owns its normal
        # confidence comparison between samples. Only two misses rotate.
        retained_positive = (fresh_secondary is None and self._live_fallback_jpeg is not None
                             and self._live_fallback_score >= self.threshold)
        if self.fallback_camera_entity and not retained_positive:
            if slot is not None:
                no_positive = not primary_found and not (fresh_secondary and fresh_secondary['score'] >= self.threshold)
                chosen = (fresh_secondary if slot == 'secondary' and fresh_secondary else primary_live_bundle) if no_positive else None
            else:
                chosen = self._live_miss_rotation.choose(
                    dict(primary_live_bundle, score=primary_score), fresh_secondary, self.threshold)
            if chosen is not None:
                jpeg=chosen['jpeg'];home_dets=chosen['home'];net_dets=chosen['net']
                detections=chosen['detections'];frame_source=chosen['source']
                frame_entity=chosen['entity'];display_frame_at=chosen['at']

        # Build one deliberately varied lesson batch from both views.  This
        # is independent from presence: TAPO is always sampled on its own
        # cadence; Blink is requested freshly on its own cadence even when
        # TAPO has already found Spike.  No candidate is auto-labelled.
        # A confident Blink result paired with a TAPO miss is especially
        # valuable training material: it teaches the model the small part of
        # Spike (for example, a tail) visible from TAPO.  Do not transfer
        # Blink's rectangle -- it belongs to a different camera angle.
        fallback_score = max(
            (d.confidence for d in fallback_dets
             if d.label == "bearded_dragon"), default=0.0)
        if (fallback_jpeg is not None and fallback_score >= self.threshold
                and not primary_found
                and not self._lesson_candidate_state["sources"].get(
                    "tapo", {}).get("review_requested")):
            self._collect_tapo_blink_confirmed_candidate(
                primary_lesson_jpeg, fallback_score)
        elif not reused_primary:
            self._collect_lesson_candidate(
                "tapo", primary_lesson_jpeg, primary_lesson_dets)
        if fallback_jpeg is not None:
            self._collect_lesson_candidate("blink", fallback_jpeg,
                                           fallback_dets,
                                           # A clear second-camera frame with
                                           # no dragon result is precisely the
                                           # lesson the owner needs to box.
                                           # Keep a newly captured near-match
                                           # instead of silently suppressing
                                           # it as a duplicate.
                                           model_miss=(not primary_found and
                                                       fallback_score < self.low))
        # Never launch a second Blink capture merely for lesson collection.
        # Blink Live serializes captures; a duplicate request can make the
        # normal fresh-camera check fail or time out. The normal fresh
        # second-angle JPEG above is sufficient for the low-rate collector.
        # Per-model checks for the panel (v1.12.76): each
        # model's own verdict on THIS still, so the Live
        # overlay can draw both boxes with their sources.
        # Home counts as active only when the primary
        # detector really is the model \u2014 a motion fallback
        # is not the home model watching.
        self._model_checks = {
            "home": self._model_check(
                home_dets,
                active=getattr(self.detector, "mode", "") == "model",
                enabled=bool(self.config.get("use_home_model", True)),
                ms=self._last_inference_ms, reused=(model_reused and not (slot == "secondary" and frame_source == "fallback_snapshot"))),
            "internet": self._model_check(
                net_dets,
                active=self.internet_detector is not None,
                enabled=bool(self.config.get(
                    "use_internet_model", False)),
                ms=self._last_internet_ms, reused=model_reused),
        }
        # v1.12.27 dragon-only: drop lamp detections here, so the
        # panel overlay, unsure candidate, presence loop, tracker,
        # snapshots and Teach ask all see dragon (or motion) only.
        detections = [d for d in detections
                      if d.label not in IGNORED_CLASSES]
        # Keep the outcome of this complete two-camera decision for Check
        # now.  Do not overwrite _last_inference: that is the primary-frame
        # cache used only to avoid repeating model work on an identical TAPO
        # JPEG.
        self._last_cycle_inference = list(detections)
        self._last_cycle_frame_at = display_frame_at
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
            seen_now = best >= self.threshold
            if cls == "bearded_dragon" and seen_now:
                self._activity_burst_until_mono = 0.0
                self._activity_burst_force_blink = False
            if seen_now:
                self._last_seen[cls] = now_iso
                self._last_hit_mono[cls] = time.monotonic()
                self._last_detection_at = now_iso
                self._last_confirmed_confidence[cls] = best
            prev = self._published.get(cls)
            present = seen_now
            if (cls == "bearded_dragon" and not seen_now
                    and prev is not None and prev[0]
                    and self.fallback_camera_entity
                    and not self._fallback_absence_confirmed):
                # Do not mark Spike out from a primary miss alone.  While the
                # Blink confirmation burst is still underway, preserve the
                # last confirmed-present state rather than publishing a false
                # departure from one camera angle.
                present = True
            if not seen_now and prev is not None and prev[0] \
                    and self.presence_hold > 0:
                # Presence hold: a brief detection miss does not
                # flip the published state. "Absent" waits until
                # the animal has not been seen for
                # presence_hold_seconds; presence itself is never
                # delayed, and last_seen keeps the real sighting.
                last_hit = self._last_hit_mono.get(cls)
                if last_hit is not None and \
                        time.monotonic() - last_hit < self.presence_hold:
                    present = True
            # When a prior second-camera detection is currently holding
            # presence true, publish that confirmed score rather than the
            # empty/weak primary-only result.  It is replaced immediately by
            # any new above-threshold detection, and cleared only after the
            # Blink absence confirmation permits a real OFF state.
            published_best = best
            if present and not seen_now:
                published_best = self._last_confirmed_confidence.get(cls, best)
            elif not present:
                self._last_confirmed_confidence.pop(cls, None)
            self._panel_conf[cls] = published_best if present else (best if confs else None)
            # Presence may stay OFF for a long time while the model's score
            # changes frame-to-frame.  Refresh the existing binary sensor's
            # retained fractional confidence attribute independently of its
            # ON/OFF publication, at most fifteen minutes apart when steady.
            publish_current_confidence = getattr(
                self.publisher, "publish_current_confidence", None)
            if callable(publish_current_confidence):
                publish_current_confidence(
                    cls, published_best if present else (best if confs else 0.0),
                    self._last_seen.get(cls), max_age_seconds=900)
            signature = (present, self._last_seen.get(cls))
            if prev is not None and prev[0] != present:
                changed.append(cls)
            if heartbeat_due or prev != signature:
                self.publisher.publish_presence(
                    cls,
                    present,
                    confidence=published_best if present else (best if confs else None),
                    last_seen_iso=self._last_seen.get(cls),
                )
                self._published[cls] = signature
                published_any = True
            summary["present"][cls] = present
            if self.tracker is not None:
                # Zone/activity attribution (v1.12.76): the
                # HOME model's strong finds feed the tracker
                # when it has any; the internet model's are
                # the fallback. Presence above already
                # consumed the union of both.
                strong = [d for d in home_dets
                          if d.label == cls
                          and d.confidence >= self.threshold]
                if not strong:
                    strong = [d for d in net_dets
                              if d.label == cls
                              and d.confidence >= self.threshold]
                # v1.10.0 cross-frame tracking (the pet only): the
                # tracker dedups the same animal across scans, so
                # a still dragon is one continuing track, not a
                # new event every cycle. The centre fed to the
                # zone tracker is the tracked box's centre.
                track_center = None
                track_conf = None
                if cls == "bearded_dragon":
                    track = self.pet_tracker.update(now_dt, strong)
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
        # Audio / handling (v1.11.0): loudness spikes from the
        # RTSP audio track, correlated with the pet's presence.
        # The bearded-dragon class is the presence that
        # matters; with no such class, the first class stands
        # in; with no classes at all, nothing is concluded.
        if "bearded_dragon" in summary["present"]:
            bd_present = summary["present"]["bearded_dragon"]
        elif summary["present"]:
            bd_present = next(iter(summary["present"].values()))
        else:
            bd_present = None
        self._handle_audio(now_dt, bd_present)
        if published_any:
            self._last_publish_at = time.monotonic()
        if self.tracker is not None:
            self._publish_activity(heartbeat_due)
            self.export_activity()
        self._publish_diagnostics(heartbeat_due)
        if changed and self.snapshot_on_event:
            proposal = (panel_detections[0] if panel_detections
                        else candidate)
            summary["snapshot_saved"] = self._save_snapshot(
                jpeg, changed,
                box=(proposal or {}).get("box"),
                confidence=(proposal or {}).get("confidence", best_overall),
                ai_checked=True)
        now_mono = time.monotonic()
        if fallback_confirmation_now and bd_present is False \
                and self.snapshot_on_event:
            # The changed-event snapshot above is the primary angle.  These
            # three are the confirmation burst from the other angle.  Save
            # them only now, after all three Blink checks missed Spike, so an
            # eventual Blink hit cannot poison negative training data.
            for index, absence_jpeg in enumerate(
                    self._fallback_absence_frames, start=1):
                self._save_snapshot(
                    absence_jpeg,
                    ["absence", "blink", f"confirm{index}"],
                    confidence=0.0, ai_checked=True)
            self._away_sampling_active = True
            self._away_next_capture_at = (
                now_mono + self.absence_snapshot_seconds)
            self._away_next_source = "fallback"
        elif bd_present is True:
            self._away_sampling_active = False
        elif (self.snapshot_on_event and bd_present is False
              and self._fallback_absence_confirmed):
            # A restart can happen while Spike remains away.  Resume a sparse
            # cycle after the next completed confirmation burst instead of
            # flooding the review queue.
            if not self._away_sampling_active:
                self._away_sampling_active = True
                self._away_next_capture_at = (
                    now_mono + self.absence_snapshot_seconds)
                self._away_next_source = "fallback"
            if now_mono >= self._away_next_capture_at:
                if self._away_next_source == "fallback":
                    # This cycle may not be the Blink cadence yet.  Wait for
                    # the bounded fallback snapshot rather than substituting
                    # the primary JPEG under a Blink label.
                    if fallback_jpeg is not None:
                        saved_absence = self._save_snapshot(
                            fallback_jpeg, ["absence", "blink"],
                            confidence=0.0, ai_checked=True)
                        if saved_absence:
                            summary["snapshot_saved"] = saved_absence
                            self._away_next_source = "primary"
                            self._away_next_capture_at = (
                                now_mono + self.absence_snapshot_seconds)
                else:
                    saved_absence = self._save_snapshot(
                        jpeg, ["absence", "primary"],
                        confidence=0.0, ai_checked=True)
                    if saved_absence:
                        summary["snapshot_saved"] = saved_absence
                        self._away_next_source = "fallback"
                        self._away_next_capture_at = (
                            now_mono + self.absence_snapshot_seconds)
        # The unsure-band candidate's box rides along with the saved
        # frame (a sidecar file — the frame itself is never drawn
        # on), so the phone's Teach picture can show what the model
        # was unsure about. `candidate` is that same best unsure
        # detection whenever a save can happen (nothing passed the
        # threshold), and None otherwise — a save without a candidate
        # simply gets no box; one is never invented.
        teach_box = None
        if candidate is not None:
            bx1, by1, bx2, by2 = candidate["box"]
            teach_box = {
                "x": bx1, "y": by1, "w": bx2 - bx1, "h": by2 - by1}
        saved = self.collector.consider(
            jpeg, best_overall, low=self.low, high=self.threshold,
            box=teach_box, source=frame_source
        )
        summary["uncertain_saved"] = saved
        if self.panel is not None:
            for cls in changed:
                event_snapshot = None
                if self.snapshot_on_event:
                    try:
                        from event_images import archive_event_image
                        event_kind = "appeared" if summary["present"][cls] else "disappeared"
                        event_name = now_dt.strftime("%Y%m%d_%H%M%S_%f") + "_" + event_kind + ".jpg"
                        event_snapshot = archive_event_image(self.snapshot_dir, event_name, jpeg)
                    except Exception:
                        log.exception("presence event image archive failed: class=%s at=%s", cls, now_iso)
                # Keep the actual presence transitions in the durable activity
                # ledger.  Camera-sensor edges and zone history are not a
                # substitute for this: the Presence tab needs to say when
                # Spike was confirmed in or out of the cage.
                if self.tracker is not None and cls == "bearded_dragon":
                    try:
                        is_present = bool(summary["present"][cls])
                        self.tracker.record_event(
                            now_dt, cls,
                            "presence_appeared" if is_present
                            else "presence_disappeared",
                            detail=("Confirmed in the cage."
                                    if is_present else
                                    "No longer confirmed in the cage."),
                            confidence=self._panel_conf.get(cls),
                            snapshot=event_snapshot)
                    except Exception:
                        log.debug("presence event record failed", exc_info=True)
                self.panel.add_event(
                    "appeared" if summary["present"][cls] else "disappeared",
                    cls, now_iso,
                    snapshot=event_snapshot)
            self.panel.update(
                frame=jpeg,
                frame_at=display_frame_at,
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
                **self._panel_state())
        return summary

    def _load_lesson_candidate_state(self) -> dict:
        state = {"sources": {}}
        try:
            with open(self.lesson_candidate_state_path, encoding="utf-8") as fh:
                raw = json.load(fh)
            if isinstance(raw, dict) and isinstance(raw.get("sources"), dict):
                state = raw
        except (OSError, ValueError, TypeError):
            pass
        for source in ("tapo", "blink", "tapo_blink_confirmed"):
            item = state["sources"].setdefault(source, {})
            item["accepted"] = max(0, int(item.get("accepted") or 0))
            item["last_attempt_mono"] = 0.0
            hashes = item.get("hashes")
            item["hashes"] = [str(h) for h in hashes[-80:]] \
                if isinstance(hashes, list) else []
        return state

    def _save_lesson_candidate_state(self) -> None:
        try:
            os.makedirs(os.path.dirname(self.lesson_candidate_state_path),
                        exist_ok=True)
            stored = {"sources": {}}
            for source, item in self._lesson_candidate_state["sources"].items():
                stored["sources"][source] = {
                    "accepted": int(item.get("accepted") or 0),
                    "review_requested": int(item.get("review_requested") or 0),
                    "hashes": list(item.get("hashes") or [])[-80:],
                }
            tmp = self.lesson_candidate_state_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(stored, fh, separators=(",", ":"))
            os.replace(tmp, self.lesson_candidate_state_path)
        except OSError as exc:
            log.warning("lesson candidate state save failed: %s", exc)

    @staticmethod
    def _lesson_candidate_hash(jpeg: bytes) -> str | None:
        """Return a compact difference hash for near-duplicate filtering."""
        try:
            from PIL import Image
            image = Image.open(io.BytesIO(jpeg)).convert("L").resize((9, 8))
            pixels = list(image.getdata())
            bits = 0
            for row in range(8):
                start = row * 9
                for col in range(8):
                    bits = (bits << 1) | int(
                        pixels[start + col] > pixels[start + col + 1])
            return f"{bits:016x}"
        except Exception:
            return None

    def _collect_lesson_candidate(self, source: str, jpeg: bytes,
                                  detections, *, model_miss: bool = False) -> str | None:
        """Save one varied, model-checked candidate for the Teach queue.

        This never labels a picture.  The saved image gets the model's box
        proposal (or a checked-negative marker) and waits for the owner.
        """
        if not jpeg or not self._lesson_candidate_due(source):
            return None
        item = self._lesson_candidate_state["sources"].setdefault(source, {
            "accepted": 0, "last_attempt_mono": 0.0, "hashes": []})
        now_mono = time.monotonic()
        item["last_attempt_mono"] = now_mono
        fingerprint = self._lesson_candidate_hash(jpeg)
        # Whole-enclosure perceptual hashes erase the animal's detail.
        # Only _save_snapshot's exact-byte duplicate check may reject a
        # captured candidate; cadence still limits collection.
        dragon = [d for d in (detections or [])
                  if getattr(d, "label", None) == "bearded_dragon"]
        best = max(dragon, key=lambda d: d.confidence) if dragon else None
        box = None
        confidence = 0.0
        if best is not None:
            confidence = float(best.confidence)
            box = [float(best.x1), float(best.y1),
                   float(best.x2), float(best.y2)]
        path = self._save_snapshot(
            jpeg, ["lesson", source], box=box, confidence=confidence,
            ai_checked=True, candidate_source=source,
            candidate_reason="model_miss" if model_miss else None)
        if not path:
            return None
        if fingerprint:
            item.setdefault("hashes", []).append(fingerprint)
            item["hashes"] = item["hashes"][-80:]
        item["accepted"] = int(item.get("accepted") or 0) + 1
        item["review_requested"] = max(0, int(item.get("review_requested") or 0) - 1)
        self._save_lesson_candidate_state()
        log.info("lesson candidate saved: %s (%d/%d)", source,
                 item["accepted"], self.lesson_candidate_target)
        return path

    def _collect_tapo_blink_confirmed_candidate(
            self, jpeg: bytes, blink_confidence: float) -> str | None:
        """Queue a TAPO hard positive when Blink saw Spike but TAPO missed.

        It intentionally has no automatic rectangle.  The owner draws the
        small TAPO-visible part in Teach; Blink's box must never be copied
        across camera angles.
        """
        source = "tapo_blink_confirmed"
        if not jpeg or not self._lesson_candidate_due(source):
            return None
        item = self._lesson_candidate_state["sources"].setdefault(source, {
            "accepted": 0, "last_attempt_mono": 0.0, "hashes": []})
        item["last_attempt_mono"] = time.monotonic()
        fingerprint = self._lesson_candidate_hash(jpeg)
        path = self._save_snapshot(
            jpeg, ["lesson", "tapo", "blink_confirmed"], box=None,
            confidence=0.0, ai_checked=True, candidate_source=source,
            candidate_reason="blink_confirmed_tapo_missed",
            confirmation_confidence=blink_confidence)
        if not path:
            return None
        if fingerprint:
            item.setdefault("hashes", []).append(fingerprint)
            item["hashes"] = item["hashes"][-80:]
        item["accepted"] = int(item.get("accepted") or 0) + 1
        self._save_lesson_candidate_state()
        log.info("lesson hard-positive saved: Blink %.0f%% confirmed, TAPO missed (%d/%d)",
                 blink_confidence * 100, item["accepted"],
                 self.lesson_candidate_target)
        return path

    def _lesson_candidate_due(self, source: str) -> bool:
        from teach_collection import collection_enabled
        if not collection_enabled() or not self.lesson_candidate_enabled:
            return False
        item = self._lesson_candidate_state["sources"].setdefault(source, {
            "accepted": 0, "last_attempt_mono": 0.0, "hashes": []})
        # Accepted is an all-time diagnostic counter, not a permanent stop
        # switch. Keep collecting at the configured per-camera cadence.
        return (time.monotonic() - float(item.get("last_attempt_mono") or 0.0)
                >= self.lesson_candidate_intervals.get(source, 120))

    def _lesson_candidate_status(self) -> dict:
        sources = {}
        for source in ("tapo", "blink", "tapo_blink_confirmed"):
            item = self._lesson_candidate_state["sources"].get(source, {})
            sources[source] = {"accepted": int(item.get("accepted") or 0),
                               "target": self.lesson_candidate_target}
        from teach_collection import collection_enabled
        return {"enabled": collection_enabled(),
                "sources": sources}

    def _snapshot_duplicate(self, jpeg: bytes, digest: str) -> str | None:
        """Return an existing identical snapshot path, if any.

        This is deliberately byte-exact.  Near-identical pictures can still
        contain a moving animal and remain useful lessons; a repeated cached
        Blink JPEG contains no new evidence and must not multiply the Teach
        queue.  New sidecars cache the digest; legacy files are only hashed
        when their byte size matches the candidate.
        """
        try:
            entries = os.scandir(self.snapshot_dir)
        except OSError:
            return None
        try:
            for entry in entries:
                if not entry.is_file() or not entry.name.lower().endswith(".jpg"):
                    continue
                try:
                    if entry.stat().st_size != len(jpeg):
                        continue
                    sidecar = os.path.splitext(entry.path)[0] + ".json"
                    try:
                        with open(sidecar, encoding="utf-8") as fh:
                            known = json.load(fh).get("image_sha256")
                    except (OSError, ValueError, AttributeError):
                        known = None
                    if known == digest:
                        return entry.path
                    with open(entry.path, "rb") as fh:
                        existing = hashlib.file_digest(fh, "sha256").hexdigest()
                    if existing == digest:
                        return entry.path
                except OSError:
                    continue
        finally:
            entries.close()
        return None

    def _save_snapshot(self, jpeg: bytes, changed_classes: list[str], **metadata):
        from teach_collection import collection_guard
        with collection_guard() as enabled:
            if not enabled:
                return None
            source = metadata.get("candidate_source")
            if source:
                return self.teach_admission.collect(jpeg, source, lambda:
                    self._write_snapshot(jpeg, changed_classes, **metadata))
            return self._write_snapshot(jpeg, changed_classes, **metadata)

    def _write_snapshot(self, jpeg: bytes, changed_classes: list[str], *,
                       box=None, confidence: float | None = None,
                       ai_checked: bool = False,
                       candidate_source: str | None = None,
                       candidate_reason: str | None = None,
                       confirmation_confidence: float | None = None):
        """Save the event frame as a snapshot photo; prune to the cap.

        Snapshots land in snapshot_dir (default
        /share/animal_detector/snapshots) named by time and the classes
        whose presence changed, e.g. 20261024_113052_bearded_dragon.jpg.
        Pruning is BOTH age and count (v1.12.0 — the review found
        retention_days_snapshots was displayed but never enforced,
        so old snapshots piled up past the retention window):
        files older than retention_days_snapshots are deleted,
        then the newest max_snapshots are kept. Best-effort: a
        failed save never breaks the scan cycle.
        """
        try:
            # A camera proxy can occasionally return HTML, a partial body, or
            # another non-JPEG response with a 200 status. Validate it before
            # it can enter the review queue; MIME type and filename alone do
            # not make those bytes a usable picture.
            from PIL import Image
            with Image.open(io.BytesIO(jpeg)) as image:
                image.verify()
            os.makedirs(self.snapshot_dir, exist_ok=True)
            digest = hashlib.sha256(jpeg).hexdigest()
            duplicate = self._snapshot_duplicate(jpeg, digest)
            if duplicate:
                log.info("snapshot skipped: identical to %s", duplicate)
                return None
            stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime())
            name = f"{stamp}_{'_'.join(changed_classes)}.jpg"
            path = os.path.join(self.snapshot_dir, name)
            with open(path, "wb") as fh:
                fh.write(jpeg)
            # The JPEG remains clean training material.  Its model result is
            # recorded beside it so Teach can state plainly whether the AI
            # proposed a box or found no Spike; a later panel refresh never
            # has to guess from a missing rectangle.
            meta = {"ai_checked": bool(ai_checked), "image_sha256": digest}
            if candidate_source:
                meta["candidate_source"] = str(candidate_source)
            if candidate_reason:
                meta["candidate_reason"] = str(candidate_reason)
            if confirmation_confidence is not None:
                meta["confirmation_confidence"] = float(confirmation_confidence)
            if confidence is not None:
                meta["confidence"] = float(confidence)
            if isinstance(box, (list, tuple)) and len(box) == 4:
                x1, y1, x2, y2 = [float(v) for v in box]
                if x2 > x1 and y2 > y1:
                    meta["box"] = {"x": x1, "y": y1,
                                   "w": x2 - x1, "h": y2 - y1}
            if ai_checked or "box" in meta:
                with open(os.path.splitext(path)[0] + ".json", "w",
                          encoding="utf-8") as fh:
                    json.dump(meta, fh, separators=(",", ":"))
            self._prune_snapshots()
            log.info("snapshot saved: %s", path)
            return path
        except OSError as exc:
            log.warning("snapshot save failed: %s", exc)
            return None

    def _prune_snapshots(self) -> None:
        """Delete snapshots older than the retention window, then
        keep only the newest max_snapshots. Age is by file
        modification time; a file exactly retention_days old
        is kept, older than that is deleted. Best-effort."""
        try:
            files = [
                os.path.join(self.snapshot_dir, f)
                for f in os.listdir(self.snapshot_dir)
                if f.endswith(".jpg")
            ]
        except OSError:
            return
        # Review candidates are pending work until the owner submits/discards.
        # Protecting all candidate captures also avoids guessing from a partial index.
        protected = set()
        for path in files:
            try:
                with open(os.path.splitext(path)[0]+".json", encoding="utf-8") as fh:
                    metadata = json.load(fh)
                if isinstance(metadata, dict) and metadata.get("candidate_source"):
                    protected.add(path)
            except (OSError, ValueError):
                pass
        files = [path for path in files if path not in protected]
        retention_days = int(
            self.config.get("retention_days_snapshots", 7))
        if retention_days > 0:
            cutoff = time.time() - retention_days * 86400
            for old in files:
                try:
                    if os.path.getmtime(old) < cutoff:
                        os.unlink(old)
                except OSError:
                    pass
            files = [f for f in files if os.path.exists(f)]
        if self.max_snapshots > 0 and len(files) > self.max_snapshots:
            files.sort(key=os.path.getmtime)
            for old in files[: len(files) - self.max_snapshots]:
                try:
                    os.unlink(old)
                except OSError:
                    pass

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
        threshold = float(self.config.get(
            "http_jpeg_frozen_seconds", 60)) \
            if self.source_mode == "http_jpeg" else self.frozen_seconds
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
                (now_mono - self._frame_streak_start) >= threshold:
            self._stale = True
            log.warning(
                "camera frame unchanged for %.0fs — treating the "
                "image as stale", threshold)
            self._notify_camera_event(
                "camera_stale",
                "Bearded Dragon Detector: camera image stale",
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
        as a POSSIBLE event, never as "the pet ate". Quiet hours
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
                title = "Bearded Dragon Detector: hiding a long time"
                message = (
                    f"{cls}: {reason}. This is from camera zone/time "
                    f"tracking only — a look at the enclosure is the "
                    f"way to check."
                )
            elif etype == "feeding_possible":
                title = "Bearded Dragon Detector: possible feeding"
                message = (
                    f"{cls}: {reason} This is a possible feeding "
                    f"event from time in the feed zone — it is not "
                    f"proof " + pet_display_name(self.config) + " ate. "
                    f"Confirm or correct it in the "
                    f"panel's Feeding section."
                )
            else:
                title = "Bearded Dragon Detector: unusual activity pattern"
                message = (
                    f"{reason}. This is an unusual pattern compared "
                    f"with the animal's own recent routine and is "
                    f"worth a look — it is not a health diagnosis."
                )
            try:
                self.ha.notify(service, title, message)
            except Exception:
                log.exception("activity event notification failed")

    # -- audio / handling (v1.11.0) --------------------------------------
    def _handle_audio(self, now_dt, present: bool | None) -> None:
        """Poll loudness spikes and correlate them with presence.

        `present` is the pet's presence this cycle (True/False),
        or None when no frame arrived (camera down) — a spike
        is still noted then, so it can correlate with a
        presence change once frames return, but nothing is
        concluded from sound alone. Best-effort: audio
        problems never break the scan cycle.
        """
        source = self._audio_source_obj()
        spikes = []
        if source is not None:
            try:
                spikes = source.poll_audio() or []
            except Exception:
                log.debug("audio poll failed", exc_info=True)
        events: list = []
        for spike in spikes:
            try:
                events.extend(self._correlator.note_spike(
                    spike["at"], spike["rms"]))
            except Exception:
                log.debug("spike note failed", exc_info=True)
        # The Tapo noise binary sensor replaces microphone listening when
        # audio is off.  Use a fixed marker solely for correlation timing;
        # it is not a measured loudness value and never drives detection.
        sensor_spikes, self._sensor_noise_spikes = (
            self._sensor_noise_spikes, [])
        for spike_at in sensor_spikes:
            try:
                events.extend(self._correlator.note_spike(spike_at, 1.0))
            except Exception:
                log.debug("camera noise signal note failed", exc_info=True)
        if present is not None:
            try:
                events.extend(self._correlator.note_presence(
                    now_dt, present))
            except Exception:
                log.debug("presence note failed", exc_info=True)
        try:
            events.extend(self._correlator.sweep(now_dt))
        except Exception:
            log.debug("handling sweep failed", exc_info=True)
        self._handle_handling_events(events)

    def _handle_handling_events(self, events) -> None:
        """Log + panel + notify on noise/handling events. Best-effort.

        v1.11.0: a loudness spike plus a presence change is a
        POSSIBLE handling, never a certainty — the detail says
        so, and so does the notification. A spike with no
        presence change is "heard a noise", logged only.
        Handling notifies (when opted in via notify_events)
        once per event, subject to quiet hours and the
        hourly dedup.
        """
        if not events:
            return
        service = str(self.config.get("notify_service", "")).strip()
        enabled = self.config.get("notify_events") or []
        for event in events:
            etype = event.get("type")
            if etype not in ("handling_possible", "noise_heard"):
                continue
            direction = event.get("direction")
            detail = event.get("detail", "")
            at = event.get("at")
            if isinstance(at, datetime):
                at_dt, at_iso = at, at.isoformat()
            else:
                at_dt = datetime.now().astimezone()
                at_iso = str(at) if at is not None else at_dt.isoformat()
            log.info("audio event: %s %s", etype, detail)
            if self.tracker is not None:
                try:
                    self.tracker.record_event(
                        at_dt, "bearded_dragon", etype, detail=detail,
                        confidence=event.get("rms"))
                except Exception:
                    log.exception("handling event record failed")
            if self.panel is not None:
                try:
                    self.panel.add_event(etype, "bearded_dragon", at_iso)
                except Exception:
                    log.exception("handling panel event failed")
            if etype == "handling_possible":
                self._last_handling = {
                    "type": etype, "direction": direction,
                    "at": at_iso, "rms": event.get("rms"),
                    "detail": detail}
                if not service or etype not in enabled:
                    continue
                if in_quiet_hours(
                        datetime.now().astimezone(),
                        self.config.get("quiet_hours_start"),
                        self.config.get("quiet_hours_end")):
                    log.info("handling event suppressed by quiet hours")
                    continue
                if not self._alert_dedup.should_send(
                        "handling:bearded_dragon"):
                    log.info("handling event deduped (repeat in the hour)")
                    continue
                if direction == "taken_out":
                    what = "taken out of the cage"
                    seen = "disappeared from view"
                elif direction == "put_in":
                    what = "put back in the cage"
                    seen = "appeared in view"
                else:
                    what = "handled"
                    seen = "changed presence"
                try:
                    self.ha.notify(
                        service,
                        "Bearded Dragon Detector: possible handling",
                        f"{pet_display_name(self.config, cap=True)} was possibly "
                        f"{what} around {at_iso}. "
                        f"A loud noise was heard at about the same "
                        f"time as {pet_display_name(self.config)} {seen}. "
                        f"This is not proof "
                        f"of a handling — any loud noise plus a "
                        f"presence change can look the same.")
                except Exception:
                    log.exception("handling notification failed")
            elif etype == "noise_heard":
                self._last_noise_at = at_iso

    def _publish_activity(self, heartbeat_due: bool) -> None:
        """Publish activity snapshots on change, or on the heartbeat.

        "Change" means zone or basking-visit count changed; the
        minute counters ride along. This bounds activity traffic to
        roughly the presence heartbeat rate instead of every scan.
        """
        publish = getattr(self.publisher, "publish_activity", None)
        if self.tracker is None or publish is None:
            return
        now_mono = time.monotonic()
        for cls in self.classes:
            snapshot = self.tracker.today_snapshot(cls)
            signature = (snapshot.get("current_zone"),
                         snapshot.get("basking_visits"))
            activity_due = (
                now_mono - self._last_activity_publish_at.get(cls, 0.0)
            ) >= self.heartbeat
            if activity_due or self._activity_published.get(cls) != signature:
                publish(cls, snapshot)
                self._activity_published[cls] = signature
                self._last_activity_publish_at[cls] = now_mono

    def _learn_trigger_check(self) -> None:
        """Daily Learn trigger check (v1.12.9): at most one
        check per day, delegated to learn.daily_trigger_check
        (enabled + signed in + thresholds). A firing check
        only records "triggered" in the learn state — nothing
        trains, uploads, or installs from the worker loop.
        Any failure here is logged and never breaks detection.
        """
        try:
            if str(self.config.get("learn_backend", "kaggle")) == "local":
                # Local mode deliberately never contacts Kaggle from the
                # add-on. The owner stages lessons here and runs their
                # separately configured trainer on their own machine.
                return
            learn.daily_trigger_check(
                self.config,
                str(self.config.get(
                    "feedback_root", "/share/animal_detector/feedback")),
                learn.DEFAULT_STATE_PATH)
        except Exception:
            log.exception("learn trigger check failed")

    def start_learn_cycle(self, nightly: bool = False) -> tuple[bool, str]:
        """Start a retrain cycle in a background thread (the
        panel only triggers it — the panel never holds the
        real Kaggle key, so it cannot run the cycle itself).
        Detection keeps running; the cycle's own thread does
        the Kaggle work and records its result in learn state.
        A cycle already running refuses a second start.
        ``nightly`` marks a cycle the nightly runner started:
        its completion writes the dated morning record. A
        manually started cycle never writes that record."""
        state = learn.load_state(learn.DEFAULT_STATE_PATH)
        if state.get("cycle_running"):
            return False, "A retrain cycle is already running."
        if str(self.config.get("learn_backend", "kaggle")) == "local":
            return False, ("Local trainer mode does not run a remote job. "
                           "Use Prepare package, run the configured local "
                           "trainer, then stage its model bundle for review.")
        if (not bool(self.config.get("learn_enabled"))
                or not str(self.config.get("learn_kaggle_username") or "").strip()
                or not str(self.config.get("learn_kaggle_api_key") or "").strip()):
            return False, ("Learning is off or Kaggle is not signed in — "
                           "sign in to Kaggle, then turn Learning on in "
                           "the Learn section first.")
        import threading
        thread = threading.Thread(target=self._run_learn_cycle,
                                  kwargs={"nightly": nightly},
                                  daemon=True)
        thread.start()
        if bool(self.config.get("learn_auto_promote")):
            return True, ("Retrain cycle started — it trains on "
                          "Kaggle's GPU. A model that cleanly passes "
                          "the gate installs itself (Auto-promote is "
                          "on); one that fails or needs review stays "
                          "uninstalled for the morning. Detection "
                          "keeps running meanwhile.")
        return True, ("Retrain cycle started — it trains on "
                      "Kaggle's GPU and asks for your approval "
                      "before installing anything. Detection "
                      "keeps running meanwhile.")

    def _run_learn_cycle(self, nightly: bool = False) -> None:
        # v1.12.25 diagnosability: the cycle result used to be
        # discarded, so a normal failure was silent in the log
        # and only visible (generically) in the panel. Log the
        # terminal result — it carries no key, only status and
        # the safe CycleError reason.
        #
        # v1.12.53 auto-promote + morning record: when a cycle
        # ends awaiting approval with a clean PASS gate and
        # Auto-promote is on, the candidate installs itself
        # through the panel's existing approve path (same
        # checks, new versioned file, old model kept, deferred
        # restart to apply). FAIL or NEEDS_HUMAN_REVIEW never
        # installs — the running model stays. A nightly cycle
        # also writes its dated morning record here, whatever
        # the outcome; a manual cycle never writes that record
        # (but still auto-promotes when the switch is on).
        # Any failure in this hook is logged and never breaks
        # detection — the cycle already recorded its own result.
        try:
            result = kaggle_cycle.run_train_cycle(
                self.config,
                str(self.config.get(
                    "feedback_root", "/share/animal_detector/feedback")),
                learn.DEFAULT_STATE_PATH)
            log.info("learn cycle finished: ok=%s status=%s reason=%s",
                     result.get("ok"), result.get("status"),
                     result.get("reason"))
        except Exception:
            log.exception("learn cycle failed")
            if nightly:
                self._record_nightly_failure("cycle failed unexpectedly")
            return
        if nightly:
            self._finish_nightly_cycle(result)
        elif bool(self.config.get("learn_auto_promote")):
            self._maybe_auto_promote(result)

    def _maybe_auto_promote(self, result: dict) -> tuple[bool, str]:
        """Install a clean-PASS candidate when Auto-promote is
        on, through the panel's existing approve path. Returns
        (ok, message). FAIL / NEEDS_HUMAN_REVIEW / a missing
        panel / a missing candidate never installs — the
        running model stays and the message says why. Raises
        nothing: every failure is a returned message."""
        try:
            gate = (result.get("gate") or {}) if isinstance(result, dict) else {}
            if not isinstance(result, dict) or result.get("status") != "awaiting_approval":
                return False, "no candidate awaiting approval"
            if gate.get("outcome") != "PASS":
                return False, ("gate did not cleanly pass "
                               f"({gate.get('outcome') or 'unknown'}) "
                               "— nothing installed")
            if not bool(self.config.get("learn_auto_promote")):
                return False, "Auto-promote is off — nothing installed"
            panel = getattr(self, "panel", None)
            if panel is None or not hasattr(panel, "learn_approve"):
                return False, ("panel unavailable — Auto-promote "
                               "needs the panel; candidate left "
                               "awaiting approval")
            return panel.learn_approve()
        except Exception as exc:  # noqa: BLE001 - never break detection
            log.exception("auto-promote failed")
            return False, f"auto-promote failed: {exc}"

    def _finish_nightly_cycle(self, result: dict) -> None:
        """Write the dated morning record for a nightly cycle
        that just finished, and clear the pending flag. The
        record is written even when auto-promote refuses or
        fails — the morning shows what happened, not a
        silence. Raises nothing."""
        try:
            state = learn.load_state(learn.DEFAULT_STATE_PATH)
            day = str(state.get("last_nightly_date")
                      or date.today().isoformat())
            gate = (result.get("gate") or {}) if isinstance(result, dict) else {}
            outcome = gate.get("outcome") if isinstance(gate, dict) else None
            status = result.get("status") if isinstance(result, dict) else None
            # Bootstrap (v1.12.54): if this run created or
            # migrated the training dataset, the morning record
            # names it — the owner should not have to guess
            # that the old PC steps happened in the app.
            boot = (str(result.get("bootstrap") or "")
                    if isinstance(result, dict) else "")

            def _with_boot(text):
                return (text + " " + boot) if boot else text
            if status == "awaiting_approval" and outcome == "PASS":
                if not bool(self.config.get("learn_auto_promote")):
                    # The owner flipped Auto-promote off mid-cycle:
                    # nothing failed, the candidate simply waits
                    # for manual approval like before.
                    state = learn.record_nightly(
                        state, "held",
                        _with_boot("Auto-promote is off — candidate "
                                   "awaits approval"),
                        day)
                else:
                    ok, message = self._maybe_auto_promote(result)
                    if ok:
                        state = learn.load_state(learn.DEFAULT_STATE_PATH)
                        promoted = (state.get("promoted_model") or {})
                        version = str(promoted.get("model_version") or "")
                        detail = version or "new model"
                        state = learn.record_nightly(
                            state, "installed", _with_boot(detail), day)
                    else:
                        state = learn.record_nightly(
                            state, "failed", _with_boot(message), day)
            elif status == "awaiting_approval":
                # NEEDS_HUMAN_REVIEW (or an unknown outcome):
                # held for the owner, candidate stays put.
                reasons = "; ".join(
                    str(r) for r in (gate.get("reasons") or []))
                detail = reasons or "needs a human review"
                state = learn.record_nightly(
                    state, "held", _with_boot(detail), day)
            elif isinstance(gate, dict) and outcome == "REFUSE":
                reasons = "; ".join(
                    str(r) for r in (gate.get("reasons") or []))
                state = learn.record_nightly(
                    state, "refused",
                    _with_boot(reasons or "gate refused"), day)
            else:
                reason = (result.get("reason") if isinstance(result, dict)
                          else None) or str(
                              state.get("last_error") or "unknown reason")
                state = learn.record_nightly(
                    state, "failed", _with_boot(reason), day)
            learn.save_state(learn.DEFAULT_STATE_PATH, state)
            log.info("learn nightly record: %s", state["nightly"]["text"])
        except Exception:
            log.exception("learn nightly record failed")
        finally:
            # The night is over whatever happened above: never
            # leave a stale pending flag for a later restart to
            # misread as an interrupted nightly cycle.
            try:
                state = learn.load_state(learn.DEFAULT_STATE_PATH)
                if state.get("nightly_pending"):
                    state["nightly_pending"] = False
                    learn.save_state(learn.DEFAULT_STATE_PATH, state)
            except Exception:
                pass

    def _record_nightly_failure(self, reason: str) -> None:
        """Morning record for a nightly cycle that died outside
        run_train_cycle itself (an unexpected exception in the
        runner). Never raises."""
        try:
            state = learn.load_state(learn.DEFAULT_STATE_PATH)
            day = str(state.get("last_nightly_date")
                      or date.today().isoformat())
            state = learn.record_nightly(state, "failed", reason, day)
            learn.save_state(learn.DEFAULT_STATE_PATH, state)
        except Exception:
            log.exception("learn nightly failure record failed")
        finally:
            try:
                state = learn.load_state(learn.DEFAULT_STATE_PATH)
                if state.get("nightly_pending"):
                    state["nightly_pending"] = False
                    learn.save_state(learn.DEFAULT_STATE_PATH, state)
            except Exception:
                pass

    def _learn_nightly_check(self, today: date | None = None) -> None:
        """Nightly Learn runner (v1.12.53): at most one
        attempt per calendar day, only when learning is on,
        signed in, AND Auto-promote is on. A night with no
        new lessons skips quietly (no GPU run) and records
        "skipped" for the morning. A night whose trigger
        fired starts one cycle through start_learn_cycle
        (which itself refuses a second concurrent cycle).
        Any failure here is logged and never breaks detection.
        """
        try:
            today = today or date.today()
            day = today.isoformat()
            config = self.config
            if not bool(config.get("learn_enabled")):
                return
            if not bool(config.get("learn_auto_promote")):
                return
            if not (str(config.get("learn_kaggle_username") or "").strip()
                    and str(config.get("learn_kaggle_api_key") or "").strip()):
                return
            state = learn.load_state(learn.DEFAULT_STATE_PATH)
            if state.get("last_nightly_date") == day:
                return
            if state.get("cycle_running"):
                return
            check = learn.daily_trigger_check(
                config,
                str(config.get(
                    "feedback_root", "/share/animal_detector/feedback")),
                learn.DEFAULT_STATE_PATH, today=today)
            state = learn.load_state(learn.DEFAULT_STATE_PATH)
            status = state.get("status")
            # Start when the check fired just now, OR when the
            # state already says triggered/prepared: the daily
            # trigger check runs once per day and is usually
            # consumed by _learn_trigger_check earlier in this
            # same loop pass, so "already checked today" + a
            # triggered/prepared status means it fired today.
            fired = bool(check.get("checked") and check.get("fire"))
            ready = status in ("triggered", "prepared")
            if fired or ready:
                state["last_nightly_date"] = day
                state["nightly_pending"] = True
                learn.save_state(learn.DEFAULT_STATE_PATH, state)
                ok, message = self.start_learn_cycle(nightly=True)
                if not ok:
                    # Start refused after our checks (a race with
                    # a manual start): the night was attempted,
                    # but no cycle is outstanding — clear the
                    # pending flag so a later restart does not
                    # misread it as an interrupted nightly cycle.
                    state = learn.load_state(learn.DEFAULT_STATE_PATH)
                    state["nightly_pending"] = False
                    learn.save_state(learn.DEFAULT_STATE_PATH, state)
                    log.info("learn nightly start refused: %s", message)
                return
            state["last_nightly_date"] = day
            state = learn.record_nightly(
                state, "skipped",
                "no new lessons reached the retrain threshold yet", day)
            learn.save_state(learn.DEFAULT_STATE_PATH, state)
        except Exception:
            log.exception("learn nightly check failed")

    def check_now(self) -> dict:
        """One immediate scan on the current live frame.

        This is check + report only: it runs the normal
        run_once() cycle (fresh frame fetch, detector,
        presence publish, tracker, panel update, snapshot
        on a presence change, uncertain collection), so a
        a found pet is registered exactly like a timed scan
        found it. It never files a lesson, never starts a
        Learn cycle, and never changes the model.

        Reasons are only the ones this method can actually
        tell: model_not_loaded (detector is motion-only, or
        unavailable with motion off, so
        it cannot identify the pet at all \u2014 no scan is run),
        no_fresh_frame (camera fetch failed / frozen feed),
        below_threshold (the model ran; best dragon score
        was below the presence threshold, or nothing was
        reported), scan_busy (a timed cycle is already
        running and did not finish within 60 s), scan_failed
        (the cycle raised). Occlusion and light change are
        NOT claimed: this method cannot distinguish them
        from a below-threshold score, so they are never
        reported as the reason.
        """
        if getattr(self.detector, "mode", "") != "model" \
                and self.internet_detector is None:
            if getattr(self.detector, "mode", "") == "unavailable":
                _why = ("the AI model is not loaded and motion "
                        "is off, so detection is unavailable")
            else:
                _why = ("the AI model is not loaded (detection "
                        "is in motion-only mode, which cannot "
                        "identify "
                        + pet_display_name(self.config) + ")")
            result = {"ok": False, "found": False,
                      "reason": "model_not_loaded",
                      "message": "Did not find " + pet_display_name(self.config)
                                 + " \u2014 " + _why
                                 + ". Nothing was registered.",
                      "box": None, "confidence": None,
                      "frame_at": None, "present": False}
            log.info("check-now: %s", result["message"])
            return result
        acquired = self._cycle_lock.acquire(timeout=60)
        if not acquired:
            result = {"ok": False, "found": False,
                      "reason": "scan_busy",
                      "message": "A timed scan is already running \u2014 "
                                 "nothing was registered by this check. "
                                 "Try again in a few seconds.",
                      "box": None, "confidence": None,
                      "frame_at": None, "present": False}
            log.info("check-now: %s", result["message"])
            return result
        try:
            # A manual check is not a request to wait for the normal Blink
            # cadence.  It always evaluates TAPO first and, on a TAPO miss,
            # immediately requests and evaluates the second camera in this
            # same serial cycle.
            self._check_now_force_fallback = True
            summary = self.run_once()
        except Exception as exc:
            log.exception("check-now cycle failed")
            return {"ok": False, "found": False,
                    "reason": "scan_failed",
                    "message": "The immediate scan failed \u2014 "
                               "nothing was registered. Try again. "
                               "(reason: scan_failed, detail: "
                               f"{type(exc).__name__})",
                    "box": None, "confidence": None,
                    "frame_at": None, "present": False}
        finally:
            self._cycle_lock.release()
        if not summary.get("camera_ok", True):
            err = getattr(self, "_last_camera_error", None)
            return {"ok": True, "found": False,
                    "reason": "no_fresh_frame",
                    "message": "Did not find " + pet_display_name(self.config)
                                 + " \u2014 no fresh frame "
                               "was available for this check"
                               + (f" ({err})" if err else "")
                               + ". Presence was not changed.",
                    "box": None, "confidence": None,
                    "frame_at": getattr(self, "_last_frame_iso", None),
                    "present": False}
        # run_once already published presence, fed the tracker, and updated
        # the panel.  Read the complete two-camera outcome rather than the
        # primary-frame inference cache, so this answer agrees with the Live
        # card when Blink wins.
        last = list(getattr(self, "_last_cycle_inference", None) or [])
        dragon = [d for d in last
                  if getattr(d, "label", "") == "bearded_dragon"]
        present = bool((summary.get("present") or {}).get(
            "bearded_dragon", False))
        frame_at = (getattr(self, "_last_cycle_frame_at", None)
                    or getattr(self, "_last_frame_iso", None))
        if dragon:
            best = max(dragon, key=lambda d: d.confidence)
            if present or best.confidence >= self.threshold:
                result = {"ok": True, "found": True,
                          "reason": None,
                          "message": "Found " + pet_display_name(self.config)
                                 + " \u2014 confidence "
                                     f"{int(round(best.confidence * 100))}% "
                                     "\u2014 presence registered.",
                          "box": [float(best.x1), float(best.y1),
                                  float(best.x2), float(best.y2)],
                          "confidence": float(best.confidence),
                          "frame_at": frame_at, "present": True}
                log.info("check-now: found %s confidence=%s",
                         pet_display_name(self.config),
                         best.confidence)
                return result
        if not summary.get("camera_ok", True):
            err = getattr(self, "_last_camera_error", None)
            result = {"ok": True, "found": False,
                      "reason": "no_fresh_frame",
                      "message": "Did not find " + pet_display_name(self.config)
                                 + " \u2014 no fresh frame "
                                 "was available for this check"
                                 + (f" ({err})" if err else "")
                                 + ". Presence was not changed.",
                      "box": None, "confidence": None,
                      "frame_at": frame_at, "present": False}
            log.info("check-now: %s", result["message"])
            return result
        if dragon:
            best = max(dragon, key=lambda d: d.confidence)
            result = {"ok": True, "found": False,
                      "reason": "below_threshold",
                      "message": "Did not find " + pet_display_name(self.config)
                                 + " \u2014 the model ran "
                                 "but the best dragon score "
                                 f"({int(round(best.confidence * 100))}%) was "
                                 "below the presence threshold. "
                                 "Presence was not changed.",
                      "box": [float(best.x1), float(best.y1),
                              float(best.x2), float(best.y2)],
                      "confidence": float(best.confidence),
                      "frame_at": frame_at, "present": False}
            log.info("check-now: %s", result["message"])
            return result
        result = {"ok": True, "found": False,
                  "reason": "below_threshold",
                  "message": "Did not find " + pet_display_name(self.config)
                                 + " \u2014 the model ran "
                             "on the current frame and reported no "
                             "dragon above the presence threshold. "
                             "Presence was not changed.",
                  "box": None, "confidence": None,
                  "frame_at": frame_at, "present": False}
        log.info("check-now: %s", result["message"])
        return result

    def _run_staggered_cameras(self) -> None:
        from camera_capture_schedule import StaggeredCapture
        def primary():
            with self._camera_capture_gates['primary']:return self._fetch_frame()
        def secondary():
            with self._camera_capture_gates['secondary']:
                jpeg=self._fetch_second_camera_snapshot()
                return {'jpeg':jpeg,'verified':self._second_camera_capture_verified}
        scheduler=StaggeredCapture(primary,secondary,period=15.)
        self._staggered_capture=scheduler
        log.info('Camera request schedule: primary every 15s; secondary every 15s, offset 7.5s')
        scheduler.start()
        try:
            while not scheduler.stop_event.is_set():
                event=scheduler.next(timeout=2.)
                if event is not None:
                    try:
                        # An explicit Check now may have obtained a newer
                        # primary while this scheduled result was queued.
                        if (event['camera']=='primary' and self._staggered_primary is not None
                                and event['wall_finished'] < datetime.fromisoformat(self._staggered_primary[3]).timestamp()):
                            continue
                        with self._cycle_lock:self.run_once(capture=event)
                    except Exception:log.exception('Scheduled %s camera processing failed',event['camera'])
                try:self._poll_camera_activity_signals(datetime.now().astimezone())
                except Exception:log.debug('Camera signal polling failed',exc_info=True)
                burst_active = time.monotonic() < self._activity_burst_until_mono
                scheduler.set_period("secondary", self.activity_burst_blink_seconds if burst_active else 15.)
                if self._activity_scan_requested:
                    self._activity_scan_requested = False
                    primary_requested = scheduler.request("primary")
                    secondary_requested = False
                    if self._activity_burst_force_blink:
                        secondary_requested = scheduler.request("secondary")
                    log.info("Activity scan joined camera schedule: primary_new=%s secondary_new=%s",
                             primary_requested, secondary_requested)
                self._learn_trigger_check();self._learn_nightly_check()
                try:self.cpu_logger.tick()
                except Exception:pass
        finally:scheduler.stop()

    def run_forever(self) -> None:
        interval = int(self.config.get("scan_interval", 10))
        log.info(
            "worker running: camera=%s classes=%s interval=%ss",
            self.entity,
            self.classes,
            interval,
        )
        try:
            self.cpu_logger.startup()
        except Exception:
            pass
        if self.fallback_camera_entity:
            self._run_staggered_cameras()
            return
        while True:
            started = time.time()
            try:
                with self._cycle_lock:
                    self.run_once()
            except Exception:  # keep the worker alive across surprises
                log.exception("poll cycle failed")
            self._learn_trigger_check()
            # Nightly Learn (v1.12.53): at most one attempt per
            # day, only when learning + sign-in + Auto-promote
            # are all on. Never breaks detection (the check
            # itself catches everything and only logs).
            self._learn_nightly_check()
            # CPU logger (v1.12.43): one cheap /proc read per
            # cycle; the logger itself throttles writes to
            # 60 s + spike crossings, so this never spams.
            try:
                self.cpu_logger.tick()
            except Exception:
                pass
            elapsed = time.time() - started
            # Back off while the RTSP stream keeps failing (v1.9.5):
            # the wait grows with consecutive failures instead
            # of hammering a refusing stream every 10 seconds.
            wait = max(1.0, self.cycle_interval() - elapsed)
            signal_interval = int(self.config.get(
                "camera_signal_poll_seconds", 2))
            while wait > 0:
                step = min(float(signal_interval), wait)
                time.sleep(step)
                wait -= step
                try:
                    self._poll_camera_activity_signals(
                        datetime.now().astimezone())
                except Exception:
                    log.debug("camera activity signal poll failed",
                              exc_info=True)
                if self._activity_scan_requested:
                    # A scan was requested by a fresh motion/noise edge.
                    # Run it through the ordinary worker path next; do not
                    # infer presence from the signal or run a second worker.
                    self._activity_scan_requested = False
                    break


def pet_display_name(config: dict, cap: bool = False) -> str:
    """Display name for the animal in messages (v1.12.56):
    the installer's pet_name option when set, otherwise a
    generic phrase — "your pet", or "Your pet" with
    cap=True. No name ships with the add-on."""
    name = str((config or {}).get("pet_name") or "").strip()
    if name:
        return name
    return "Your pet" if cap else "your pet"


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
            # Broker resolution returns connection values only. Keep the
            # configured pet name because MqttPublisher derives its stable
            # discovery/entity ID from it. Without this, recorder history is
            # requested as animal_present while MQTT exposes spike_present.
            settings["pet_name"] = config.get("pet_name") or ""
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
    # Inference source (v1.12.3): the camera is resolved ONLY
    # in home_assistant_camera mode — and resolving there
    # means taking the typed entity id exactly as given,
    # nothing is looked up. In direct_rtsp mode (the
    # default) no Home Assistant lookup happens at all — the
    # HA entities are gone on the reviewer's box, so asking
    # would wrongly fail startup; the RTSP feed is the source
    # and camera_entity is ignored. A stale
    # home_assistant_auto config is NOT resolved here at all:
    # the Worker waits with the plain removal message (never
    # silently switched), and the panel is how the owner
    # fixes it. A blank entity in camera mode leaves
    # detection WAITING with the panel saying why, instead
    # of exiting.
    if str(config.get("source_mode", "direct_rtsp")) \
            == "home_assistant_camera":
        try:
            config["camera_entity"] = resolve_camera_entity(config, ha)
        except CameraResolveError as exc:
            config["camera_entity"] = ""
            log.error("camera selection: %s", exc)
    # AI model menu (v1.12.3): resolve which model file
    # this run uses BEFORE the detector is built — v3 when it
    # is downloaded and its fingerprint matches, else v1 with
    # the reason recorded on the config (the detector's
    # provenance carries it, and the panel says so).
    from detector import resolve_model_selection
    resolve_model_selection(config, "/share/animal_detector")
    reason = (config.get("_model_fallback_reason") or "").strip()
    if reason:
        log.warning("model selection: %s", reason)
    try:
        report_previous_crashes(config, ha)
        # Dual-model (v1.12.76): "Use my photos model" OFF
        # builds the home detector from a blanked copy of
        # the config \u2014 the exact no-model-installed path
        # (motion fallback, or unavailable when motion is
        # off), so an off home model behaves like an absent
        # one, never like a broken one. Learn and
        # auto-promote keep targeting the real config's home
        # slot only; the copy is used for nothing else.
        home_config = config
        if not bool(config.get("use_home_model", True)):
            home_config = dict(config)
            home_config["model_path"] = ""
            home_config.pop("_model_fallback_reason", None)
            log.info("home model switched off \u2014 behaving "
                     "as no-model-installed")
        detector, mode = make_detector(home_config)
        from camera_models import load_camera_models
        camera_detectors, camera_model_errors = load_camera_models(home_config, detector)
        for slot, error in camera_model_errors.items():
            log.warning("Camera model %s unavailable; using shared model: %s", slot, error)
        for slot, camera_detector in camera_detectors.items():
            fingerprint = getattr(camera_detector, "model_sha256", None)
            if fingerprint:
                log.info("Active camera model %s: %s", slot, fingerprint)
        detector = camera_detectors["primary"]
        if getattr(detector, "mode", None) == "model":
            mode = "model"
        log.info("detector mode: %s", mode)
        # The INTERNET slot (v1.12.76): built only when its
        # switch is on. A missing or unloadable file leaves
        # it off, with the reason logged \u2014 never a
        # fallback, never touching the home pipeline.
        internet_detector = None
        internet_error = None
        if bool(config.get("use_internet_model", False)):
            from detector import make_internet_detector
            internet_detector, internet_error = \
                make_internet_detector(config)
            if internet_detector is not None:
                log.info("internet model running: %s",
                         config.get("internet_model_path"))
            else:
                log.warning("internet model not running: %s",
                            internet_error or "not installed")
        classes = _tracked_classes(
            getattr(detector, "class_names", ()) or ()) or (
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
        # The Live-tab camera-activity timeline is a durable record of
        # camera motion/noise/Blink edges.  It must not disappear merely
        # because the optional Zones/basking feature is disabled.  With
        # activity_enabled false there are no zones configured or published;
        # this store is used only for the supporting-evidence timeline.
        tracker = ActivityTracker(config)
        if config.get("activity_enabled"):
            log.info("activity tracking enabled (db: %s)", tracker.db_path)
        else:
            log.info("camera activity timeline store enabled (db: %s)",
                     tracker.db_path)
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

            def save_settings_guarded(submitted: dict) -> tuple[bool, str]:
                """Reject an unloadable model before persisting options."""
                model_keys = {"model_path", "model_sha256",
                              "labelmap_path", "model_version"}
                if not model_keys.intersection(submitted):
                    return settings_writer.save(submitted)
                proposed = dict(config)
                proposed.update(submitted)
                try:
                    proposed = validate_config(proposed)
                except ConfigError as exc:
                    return False, f"Settings not saved: {exc}"
                from detector import validate_model_candidate
                reason = validate_model_candidate(
                    proposed, "/share/animal_detector")
                if reason:
                    return False, ("Settings not saved: the selected model "
                                   f"cannot be loaded ({reason}).")
                return settings_writer.save(submitted)

            update_checker = UpdateChecker()
            panel = PanelState(
                config["camera_entity"],
                mode,
                str(config.get(
                    "snapshot_dir", "/share/animal_detector/snapshots")),
                str(config.get("uncertain_dir", "/data/uncertain")),
                settings=panel_settings(config),
                settings_fields=settings_fields(),
                on_save=save_settings_guarded,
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
                activity_timeline=(
                    (lambda: tracker.timeline("bearded_dragon", limit=100))
                    if tracker is not None else None),
                presence_summary=(
                    (lambda: [tracker.presence_window_summary(c)
                              for c in classes])
                    if tracker is not None else None),
                # Pet name (v1.12.56): panel copy only — the
                # installer's own name for their animal, or blank.
                pet_name=str(config.get("pet_name", "")),
            )
            panel.set_meta(
                scan_interval_s=float(config.get(
                    "http_jpeg_scan_interval", 2)
                    if config.get("source_mode") == "http_jpeg"
                    else config.get("scan_interval", 10.0)),
                confidence_threshold=float(
                    config.get("confidence_threshold", 0.45)),
                uncertainty_low=float(
                    config.get("uncertainty_low", 0.20)),
            )
            kris_training = KrisTrainingClient.from_file(
                "/data/kris-training.json")
            if kris_training is not None:
                panel.attach_kris_training_runner(kris_training)
        # One shared live source for the panel live view AND
        # detection (v1.11.0 RTSP / v1.12.0 HA): the Worker
        # builds + starts the chosen source, so the camera
        # pays one stream slot, not one per consumer. The
        # panel reads its live view from this same object.
        # RTSP: the shared ffmpeg session; HA: the shared
        # MJPEG stream. A missing source means no live view —
        # the panel says so and detection waits.
        worker = Worker(config, ha, detector, publisher, collector,
                        tracker=tracker, panel=panel,
                        internet_detector=internet_detector,
                        internet_error=internet_error,
                        secondary_detector=camera_detectors["secondary"])
        # getattr, not direct access: main() is also exercised
        # with stand-in workers (mqtt-startup tests) that have
        # no source attributes — a missing source is "no live
        # view", never a crash at startup.
        live_source = getattr(worker, "rtsp_source", None)
        if live_source is None:
            live_source = getattr(worker, "ha_stream", None)
        if panel is not None and live_source is not None:
            panel.attach_live(live_source)
        # Check-now (v1.12.47): the panel button runs one
        # real scan cycle through this worker, never a
        # panel-side fake detection.
        if panel is not None:
            panel.attach_check_now_runner(worker.check_now)
        # v1.10.0: the panel's diagnostics / test-connection /
        # history plumbing — the worker owns the facts, the panel
        # only displays them. Tracker attachment is what makes
        # the Behaviour history and Feeding sections live.
        if panel is not None:
            if tracker is not None:
                panel.attach_tracker(tracker)
            # The MQTT binary presence entity is the durable source of truth
            # for the panel graph. Refreshing this cached history never
            # blocks camera scanning or a browser status request.
            panel.attach_presence_history_provider(
                lambda: ha.presence_history(
                    publisher.presence_entity_id("bearded_dragon"),
                    "bearded_dragon", hours=24))
            panel.set_diagnostics_provider(worker.run_diagnostics)
            panel.set_test_connection(worker.test_camera_connection)
            panel.set_learn_cycle_starter(worker.start_learn_cycle)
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
        if tracker is not None:
            worker.export_activity()

        try:
            worker.run_forever()
        except KeyboardInterrupt:
            pass
        finally:
            # The RTSP source belongs to the worker: stop it
            # here so its ffmpeg session is released on exit.
            worker.stop_sources()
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
                    "Bearded Dragon Detector crashed",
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
