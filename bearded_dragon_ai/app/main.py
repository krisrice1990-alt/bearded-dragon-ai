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

Run as ``python3 -u /app/main.py`` (see run.sh).
"""
from __future__ import annotations

import io
import logging
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from config import ConfigError, load_config  # noqa: E402
from detector import make_detector  # noqa: E402
from ha_api import CameraError, HAError, HomeAssistantAPI  # noqa: E402
from mqtt_pub import MqttError, MqttPublisher, resolve_mqtt_settings  # noqa: E402
from uncertain import UncertainFrameCollector  # noqa: E402

log = logging.getLogger("animal_detector")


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

    def __init__(self, config: dict, ha, detector, publisher, collector):
        self.config = config
        self.ha = ha
        self.detector = detector
        self.publisher = publisher
        self.collector = collector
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

    def run_once(self) -> dict:
        """One frame -> detect -> publish cycle. Returns a summary dict."""
        summary = {"camera_ok": True, "present": {}, "uncertain_saved": None}
        try:
            jpeg = self.ha.fetch_snapshot(self.entity)
        except HAError as exc:
            # Camera down ≠ animal absent: publish nothing this cycle.
            log.warning("camera fetch failed: %s", exc)
            summary["camera_ok"] = False
            return summary
        frame = _frame_array(jpeg, int(self.config.get("analysis_width", 640)))
        detections = self.detector.detect(frame)
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime())
        best_overall = 0.0
        for cls in self.classes:
            confs = [d.confidence for d in detections if d.label == cls]
            best = max(confs) if confs else 0.0
            best_overall = max(best_overall, best)
            present = best >= self.threshold
            if present:
                self._last_seen[cls] = now_iso
            self.publisher.publish_presence(
                cls,
                present,
                confidence=best if confs else None,
                last_seen_iso=self._last_seen.get(cls),
            )
            summary["present"][cls] = present
        saved = self.collector.consider(
            jpeg, best_overall, low=self.low, high=self.threshold
        )
        summary["uncertain_saved"] = saved
        return summary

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
    publisher.connect()
    collector = UncertainFrameCollector(
        config.get("uncertain_dir", "/data/uncertain"),
        max_frames=int(config.get("max_uncertain_frames", 200)),
    )
    worker = Worker(config, ha, detector, publisher, collector)
    try:
        worker.run_forever()
    except KeyboardInterrupt:
        pass
    finally:
        publisher.disconnect()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
