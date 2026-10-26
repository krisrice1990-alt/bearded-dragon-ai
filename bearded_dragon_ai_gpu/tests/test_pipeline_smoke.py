"""Frame -> detect -> publish smoke tests with stubbed HA and stubbed MQTT.

The camera side is stubbed at the transport (synthetic JPEG bytes are
generated in-test, so the suite is self-contained and needs no private
photo), and MQTT is a recording fake client. The detector runs for REAL
in the last test (smoke-trained ONNX model, skipped if not present).
"""
import glob
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import main as worker_main
from detector import Detection, make_detector
from ha_api import CameraError
from mqtt_pub import MqttPublisher
from uncertain import UncertainFrameCollector

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
PHOTO = os.path.join(REPO, "dataset", "images", "000001.jpg")
SMOKE_ONNX = os.path.join(
    REPO, "training", "runs", "dragon_smoke", "weights", "best.onnx"
)
LABELMAP = os.path.join(
    REPO, "examples", "profile_01_bearded_dragon", "labelmap.txt"
)

SETTINGS = {
    "host": "core-mosquitto",
    "port": 1883,
    "username": "addons",
    "password": "secret",
    "use_tls": False,
}

CFG = {
    "camera_entity": "camera.terrarium",
    "confidence_threshold": 0.45,
    "uncertainty_low": 0.20,
    "analysis_width": 640,
    "scan_interval": 10,
}


_JPEG = None


def synthetic_jpeg() -> bytes:
    """A small valid JPEG generated in-test (no private photo needed)."""
    global _JPEG
    if _JPEG is None:
        import io

        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (64, 48), (90, 90, 90)).save(buf, format="JPEG")
        _JPEG = buf.getvalue()
    return _JPEG


class FakeHA:
    """Home Assistant stand-in: notify only (RTSP-only)."""

    def notify(self, service, title, message):
        pass


class FakeRtspSource:
    """RtspSource stand-in: always delivers the synthetic JPEG."""

    source_kind = "rtsp"

    def __init__(self, frame="default"):
        self.frame = (synthetic_jpeg() if frame == "default"
                      else frame)
        self.status = "listening"
        self.audio_status = "off"
        self.last_rms = None
        self.last_spike_at = None
        self.last_error = None
        self._seq = 0
        self._failed = False

    def latest(self):
        if self.frame is None:
            return None, self._seq
        self._seq += 1
        return self.frame, self._seq

    def ok(self):
        return self.frame is not None and not self._failed

    def failed(self):
        return self._failed

    def acquire(self):
        return True

    def release(self):
        pass

    def poll_audio(self):
        return []

    def start(self):
        return True

    def stop(self):
        pass


class FailingRtspSource(FakeRtspSource):
    """An RTSP source delivering nothing (camera failure)."""

    def __init__(self):
        super().__init__(frame=None)


class FakeClient:
    def __init__(self):
        self.published = []  # (topic, payload, retain)
        self.creds = None
        self.will = None

    def username_pw_set(self, username, password):
        self.creds = (username, password)

    def will_set(self, topic, payload=None, qos=0, retain=False):
        self.will = (topic, payload, retain)

    def tls_set(self, **kwargs):
        pass

    def connect(self, host, port, keepalive=60):
        self.connected_to = (host, port)

    def loop_start(self):
        pass

    def loop_stop(self):
        pass

    def disconnect(self):
        pass

    def publish(self, topic, payload, qos=0, retain=False):
        self.published.append((topic, payload, retain))


def payload_for(client, topic):
    vals = [p for t, p, _ in client.published if t == topic]
    return vals[-1] if vals else None


class StubDetector:
    mode = "model"

    def __init__(self, detections, class_names=("bearded_dragon", "heating_lamp")):
        self._dets = detections
        self.class_names = class_names

    def detect(self, frame):
        return list(self._dets)


def make_worker(detector, rtsp_source, tmp, **cfg_over):
    client = FakeClient()
    pub = MqttPublisher(
        SETTINGS,
        "camera.terrarium",
        list(detector.class_names) or ["motion"],
        client=client,
    )
    pub.connect()
    pub._on_connect(client, None, None, 0)  # broker accepted
    collector = UncertainFrameCollector(os.path.join(tmp, "uncertain"), 10)
    cfg = dict(
        CFG,
        live_stream_url="rtsp://spikecam:secretpass@192.168.1.42:554/stream2",
        audio_enabled=False,
        audio_threshold=0.08,
        **cfg_over)
    worker = worker_main.Worker(
        cfg, FakeHA(), detector, pub, collector,
        rtsp_source=rtsp_source)
    return worker, client, collector


# RTSP source for the tests that need frames (v1.11.0):
# detection reads the RTSP stream only, so the worker
# gets its frames from FakeRtspSource — no patch point,
# no other source.
class TestPipeline(unittest.TestCase):
    def test_discovery_availability_and_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            det = StubDetector(
                [Detection("bearded_dragon", 0.90, 0.6, 0.3, 0.85, 0.6)]
            )
            worker, client, _ = make_worker(det, FakeRtspSource(), tmp)
            summary = worker.run_once()
            # (summary asserted below, outside the patch scope)
            # v1.12.27 dragon-only: discovery configs published,
            # retained, for bearded_dragon only — no lamp entities
            config_topics = {
                t for t, _, r in client.published if t.endswith("/config") and r
            }
            self.assertIn(
                "homeassistant/binary_sensor/camera_terrarium_bearded_dragon/config",
                config_topics,
            )
            self.assertNotIn(
                "homeassistant/sensor/camera_terrarium_heating_lamp_last_seen/config",
                config_topics,
            )  # v1.12.27 dragon-only
            self.assertEqual(
                payload_for(client, "animal_detector/camera_terrarium/availability"),
                "online",
            )
            self.assertEqual(client.will[1], "offline")  # Last-Will set
            self.assertTrue(client.will[2])  # ... and retained

            self.assertTrue(summary["camera_ok"])
            self.assertTrue(summary["present"]["bearded_dragon"])
            self.assertNotIn("heating_lamp", summary["present"])  # v1.12.27
            self.assertEqual(
                payload_for(
                    client,
                    "animal_detector/camera_terrarium/bearded_dragon/state",
                ),
                "ON",
            )
            self.assertIsNone(
                payload_for(
                    client, "animal_detector/camera_terrarium/heating_lamp/state"
                )
            )  # v1.12.27: lamp never published
            self.assertIsNotNone(
                payload_for(
                    client,
                    "animal_detector/camera_terrarium/bearded_dragon/last_seen",
                )
            )

    def test_uncertain_frame_collected_and_absent(self):
        with tempfile.TemporaryDirectory() as tmp:
            det = StubDetector(
                [Detection("bearded_dragon", 0.30, 0.6, 0.3, 0.85, 0.6)]
            )
            worker, client, collector = make_worker(
                det, FakeRtspSource(), tmp)
            summary = worker.run_once()
            self.assertFalse(summary["present"]["bearded_dragon"])
            self.assertIsNotNone(summary["uncertain_saved"])
            saved = glob.glob(os.path.join(collector.directory, "uncertain_*.jpg"))
            self.assertEqual(len(saved), 1)

    def test_camera_failure_publishes_no_absence(self):
        with tempfile.TemporaryDirectory() as tmp:
            det = StubDetector(
                [Detection("bearded_dragon", 0.90, 0.6, 0.3, 0.85, 0.6)]
            )
            worker, client, _ = make_worker(det, FailingRtspSource(), tmp)
            before = len(client.published)
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            state_pubs = [
                t
                for t, _, _ in client.published[before:]
                if t.endswith("/state")
            ]
            self.assertEqual(state_pubs, [])

    @unittest.skipUnless(os.path.isfile(SMOKE_ONNX), "smoke model not present")
    def test_real_model_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            detector, mode = make_detector(
                {
                    "model_path": SMOKE_ONNX,
                    "model_sha256": "",
                    "labelmap_path": LABELMAP,
                    "confidence_threshold": 0.45,
                    "uncertainty_low": 0.20,
                }
            )
            self.assertEqual(mode, "model")
            self.assertEqual(
                detector.class_names, ("bearded_dragon", "heating_lamp")
            )
            worker, client, _ = make_worker(detector, FakeRtspSource(), tmp)
            summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertIn("bearded_dragon", summary["present"])
            state_topics = {
                t for t, _, _ in client.published if t.endswith("/state")
            }
            self.assertEqual(len(state_topics), 2)


if __name__ == "__main__":
    unittest.main()
