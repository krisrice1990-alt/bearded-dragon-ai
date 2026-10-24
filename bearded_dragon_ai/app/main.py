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
from ha_api import CameraError, HAError, HomeAssistantAPI  # noqa: E402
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
            if self.tracker is not None:
                # The tracker counts camera-down time as unknown; it
                # never opens or closes a session because of it.
                now_dt = datetime.now().astimezone()
                for cls in self.classes:
                    events = self.tracker.observe(
                        now_dt, cls, None, camera_ok=False)
                    self._handle_activity_events(events)
                heartbeat_due = (
                    time.monotonic() - self._last_publish_at) >= self.heartbeat
                self._publish_activity(heartbeat_due)
            return summary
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
                events = self.tracker.observe(
                    now_dt, cls, center, camera_ok=True)
                self._handle_activity_events(events)
        if published_any:
            self._last_publish_at = time.monotonic()
        if self.tracker is not None:
            self._read_env(now_dt)
            self._publish_activity(heartbeat_due)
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
        )
        # Set post-construction: the flag is a plain attribute, and
        # keeping the constructor call unchanged leaves existing
        # publisher stubs/factories working.
        publisher.activity_enabled = bool(
            config.get("activity_enabled", False))
        try:
            publisher.connect()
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
        worker = Worker(config, ha, detector, publisher, collector,
                        tracker=tracker)
        try:
            worker.run_forever()
        except KeyboardInterrupt:
            pass
        finally:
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
