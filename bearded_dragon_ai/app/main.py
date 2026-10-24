"""Animal Detector add-on worker — headless, outbound-only.

Loop (every ``scan_interval`` seconds):
  1. Pull one JPEG frame for the configured camera via Home Assistant's
     authenticated camera_proxy (Supervisor token — this add-on never
     holds camera credentials).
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

Learning App inbox (docs/LEARNING_CONTRACT.md): the publisher's own
MQTT connection also subscribes to the learning inbox/status topics;
labelled examples land in a SQLite store beside the activity DB and
are summarised by four learning sensors on the same HA device. The
subscription rides the outbound connection this process initiates —
it opens no listener either.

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
from config import ConfigError, load_config  # noqa: E402
from detector import make_detector  # noqa: E402
from ha_api import HAError, HomeAssistantAPI  # noqa: E402
from learning_inbox import LearningStore, parse_event, parse_status  # noqa: E402
from mqtt_pub import MqttError, MqttPublisher, resolve_mqtt_settings  # noqa: E402
from uncertain import UncertainFrameCollector  # noqa: E402

log = logging.getLogger("animal_detector")

# Near-live scanning checks the camera every few seconds; presence is
# republished on CHANGE, plus a heartbeat refresh of the retained state
# at least this often, so fast scanning never floods MQTT or HA history.
HEARTBEAT_SECONDS = 60.0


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


class LearningHandler:
    """Route Learning App MQTT messages to the store + sensors.

    Implements the add-on behaviour in docs/LEARNING_CONTRACT.md:
    an inbox message is validated, stored (duplicates are a counted
    no-op) and the learning sensors are refreshed; a status message is
    remembered and the sensors refreshed. A malformed message is
    logged and dropped — this handler never raises, so a bad message
    can never crash the worker or paho's network thread.
    """

    def __init__(self, store, publisher):
        self.store = store
        self.publisher = publisher
        self.last_status: dict | None = None

    def __call__(self, topic: str, payload: bytes) -> None:
        try:
            if topic == self.publisher.learning_inbox_topic():
                event = parse_event(payload)
                result = self.store.insert_event(event)
                log.info(
                    "learning example %s: %s (%s)",
                    result, event["event_id"], event["confirmed_label"])
                self.publisher.publish_learning_stats(
                    self.store.stats(), self.last_status)
            elif topic == self.publisher.learning_status_topic():
                self.last_status = parse_status(payload)
                log.info(
                    "learning app status: %s examples, %s pending",
                    self.last_status["total_examples"],
                    self.last_status["pending_uploads"])
                self.publisher.publish_learning_stats(
                    self.store.stats(), self.last_status)
            else:
                log.warning("learning message on unexpected topic %s", topic)
        except ValueError as exc:
            log.warning(
                "dropping malformed learning message on %s: %s", topic, exc)
        except Exception:
            log.exception("learning message handling failed on %s", topic)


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
                 tracker=None):
        self.config = config
        self.ha = ha
        self.detector = detector
        self.publisher = publisher
        self.collector = collector
        self.tracker = tracker
        self._activity_published: dict[str, tuple] = {}
        self._last_env_read = 0.0
        self.env_interval = float(config.get("env_read_interval", 60.0))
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
        self._diag_signature: tuple | None = None
        # Activity CSV export + db backup triggers (tracker only).
        self._export_started = False
        self._export_marker: str | None = None
        self.snapshot_on_event = bool(config.get("snapshot_on_event", True))
        self.snapshot_dir = str(
            config.get("snapshot_dir", "/share/animal_detector/snapshots")
        )
        self.max_snapshots = int(config.get("max_snapshots", 200))

    def run_once(self) -> dict:
        """One frame -> detect -> publish cycle. Returns a summary dict."""
        summary = {
            "camera_ok": True,
            "present": {},
            "uncertain_saved": None,
            "snapshot_saved": None,
        }
        try:
            jpeg = self.ha.fetch_snapshot(self.entity)
        except HAError as exc:
            # Camera down ≠ animal absent: publish nothing this cycle.
            log.warning("camera fetch failed: %s", exc)
            summary["camera_ok"] = False
            self._last_fetch_ok = False
            self._consec_failures += 1
            self._note_failure_today()
            if self._consec_failures >= self.offline_threshold and \
                    not self._offline_bout_open:
                self._offline_bout_open = True
                self._notify_camera_event(
                    "camera_offline",
                    "Animal Detector: camera offline",
                    f"Camera {self.entity} could not be fetched "
                    f"{self._consec_failures} times in a row. Presence "
                    f"has not changed — a failed camera is not an "
                    f"absent animal.")
            heartbeat_due = (
                time.monotonic() - self._last_publish_at) >= self.heartbeat
            if self.tracker is not None:
                # The tracker counts camera-down time as unknown; it
                # never opens or closes a session because of it.
                now_dt = datetime.now().astimezone()
                for cls in self.classes:
                    events = self.tracker.observe(
                        now_dt, cls, None, camera_ok=False)
                    self._handle_activity_events(events)
                self._publish_activity(heartbeat_due)
                self.export_activity()
            self._publish_diagnostics(heartbeat_due)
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
        self._last_frame_iso = datetime.now().astimezone().isoformat()
        self._update_frame_streak(jpeg)

        frame = _frame_array(jpeg, int(self.config.get("analysis_width", 640)))
        detections = self.detector.detect(frame)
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
            if self.tracker is not None:
                strong = [d for d in cls_dets
                          if d.confidence >= self.threshold]
                center = (
                    max(strong, key=lambda d: d.confidence).center
                    if strong else None
                )
                # While the frame is stale (frozen image), the
                # tracker is fed as if the camera were down: the
                # time counts unknown and no session opens or closes
                # on a picture that is not changing. Presence above
                # still uses the frozen frame's detections as before.
                events = self.tracker.observe(
                    now_dt, cls, center, camera_ok=not self._stale)
                self._handle_activity_events(events)
        if published_any:
            self._last_publish_at = time.monotonic()
        if self.tracker is not None:
            self._read_env(now_dt)
            self._publish_activity(heartbeat_due)
            self.export_activity()
        self._publish_diagnostics(heartbeat_due)
        if changed and self.snapshot_on_event:
            summary["snapshot_saved"] = self._save_snapshot(jpeg, changed)
        saved = self.collector.consider(
            jpeg, best_overall, low=self.low, high=self.threshold
        )
        summary["uncertain_saved"] = saved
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
        """Send a camera-health notification if opted in. Best-effort."""
        log.info("camera event: %s (%s)", event, self.entity)
        service = str(self.config.get("notify_service", "")).strip()
        enabled = self.config.get("notify_events") or []
        if not service or event not in enabled:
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
        """Notify on tracker events the user opted into. Best-effort."""
        if not events:
            return
        service = str(self.config.get("notify_service", "")).strip()
        enabled = self.config.get("notify_events") or []
        for event in events:
            etype = event.get("type")
            if etype not in ("hiding_long", "activity_unusual"):
                continue
            cls = event.get("class", "animal")
            reason = event.get("reason", "")
            log.info("activity event: %s %s (%s)", etype, cls, reason)
            if not service or etype not in enabled:
                continue
            if etype == "hiding_long":
                title = "Animal Detector: hiding a long time"
                message = (
                    f"{cls}: {reason}. This is from camera zone/time "
                    f"tracking only — a look at the enclosure is the "
                    f"way to check."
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

    def _read_env(self, now_dt) -> None:
        """Sample configured temperature/humidity entities (read-only).

        At most once per env_interval seconds; unparseable or missing
        states become None and never break the scan cycle.
        """
        temp_entity = str(self.config.get("temperature_entity", "")).strip()
        hum_entity = str(self.config.get("humidity_entity", "")).strip()
        if not temp_entity and not hum_entity:
            return
        now_mono = time.monotonic()
        if now_mono - self._last_env_read < self.env_interval:
            return
        self._last_env_read = now_mono

        def read(entity):
            if not entity:
                return None
            try:
                state = self.ha.get_state(entity)
            except Exception as exc:
                log.debug("env read failed for %s: %s", entity, exc)
                return None
            if not isinstance(state, dict):
                return None
            try:
                return float(state.get("state"))
            except (TypeError, ValueError):
                log.debug(
                    "env state for %s is not numeric: %r",
                    entity, state.get("state"))
                return None

        try:
            self.tracker.observe_env(
                now_dt, read(temp_entity), read(hum_entity))
        except Exception:
            log.exception("observe_env failed")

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
            time.sleep(max(1.0, interval - elapsed))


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
        report_previous_crashes(config, ha)
        detector, mode = make_detector(config)
        log.info("detector mode: %s", mode)
        try:
            settings = resolve_mqtt_settings(config, ha)
        except MqttError as exc:
            log.error("MQTT unavailable: %s", exc)
            return 2
        classes = list(getattr(detector, "class_names", ()) or ()) or (
            ["motion"] if mode.startswith("motion") else ["class_0"]
        )
        publisher = MqttPublisher(
            settings,
            config["camera_entity"],
            classes,
            discovery_prefix=config.get("discovery_prefix", "homeassistant"),
            activity_enabled=bool(config.get("activity_enabled", False)),
        )
        # Learning App inbox: subscribe on the publisher's existing
        # connection (no new port/listener/credentials — see
        # docs/LEARNING_CONTRACT.md). Enabled before connect() so the
        # subscriptions happen in the connect callback.
        learning_store = LearningStore(
            config.get("learning_db_path") or None)
        log.info("learning inbox enabled (db: %s)", learning_store.db_path)
        learning_handler = LearningHandler(learning_store, publisher)
        publisher.enable_learning_inbox(learning_handler)
        try:
            publisher.connect()
        except MqttError as exc:
            log.error("MQTT unavailable: %s", exc)
            learning_store.close()
            return 2
        try:
            publisher.publish_learning_stats(learning_store.stats(), None)
        except MqttError as exc:
            log.warning("initial learning stats publish failed: %s", exc)
        collector = UncertainFrameCollector(
            config.get("uncertain_dir", "/data/uncertain"),
            max_frames=int(config.get("max_uncertain_frames", 200)),
        )
        tracker = None
        if config.get("activity_enabled"):
            tracker = ActivityTracker(config)
            log.info(
                "activity tracking enabled (db: %s)", tracker.db_path)
        worker = Worker(config, ha, detector, publisher, collector,
                        tracker=tracker)
        if tracker is not None:
            worker.export_activity()
        try:
            worker.run_forever()
        except KeyboardInterrupt:
            pass
        finally:
            publisher.disconnect()
            learning_store.close()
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
