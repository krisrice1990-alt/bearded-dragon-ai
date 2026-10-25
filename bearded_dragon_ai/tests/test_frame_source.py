"""Frame sources (v1.10.4): the Home Assistant camera is the ONLY
detection source.

The owner's Tapo C200 allows only 2 concurrent streams, and every
Home Assistant snapshot opens another stream session — so the
camera_proxy 500s once the slots are taken. Detection therefore
reads from ONE held-open MJPEG stream first, then camera_proxy
snapshots — and nothing else. When the Home Assistant camera
fails, the cycle counts as a camera failure and the panel says
so — it never silently shows another camera's picture as Spike,
and never pretends a frame was processed.

While the camera keeps failing, the cycle backs off with
bounded exponential backoff (10s -> 20s -> 40s, capped at
60s) instead of hammering a camera that is refusing
connections.

Everything runs on fakes — no network, no real camera.
"""
import io
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import main as worker_main
from detector import Detection
from ha_api import HAError
from mqtt_pub import MqttPublisher
from uncertain import UncertainFrameCollector
from webui import PanelState

SETTINGS = {
    "host": "core-mosquitto",
    "port": 1883,
    "username": "addons",
    "password": "secret",
    "use_tls": False,
}

BASK_DETECTION = Detection("bearded_dragon", 0.90, 0.60, 0.10, 0.85, 0.40)


def jpeg_of(rgb) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (64, 48), rgb).save(buf, format="JPEG")
    return buf.getvalue()


JPEG_A = jpeg_of((90, 90, 90))
JPEG_B = jpeg_of((10, 20, 30))


class FakeClient:
    def __init__(self):
        self.published = []

    def username_pw_set(self, username, password):
        pass

    def will_set(self, topic, payload=None, qos=0, retain=False):
        pass

    def tls_set(self, **kwargs):
        pass

    def connect(self, host, port, keepalive=60):
        pass

    def loop_start(self):
        pass

    def loop_stop(self):
        pass

    def disconnect(self):
        pass

    def publish(self, topic, payload, qos=0, retain=False):
        self.published.append((topic, payload, retain))


class FakeHA:
    def __init__(self):
        self.notifications = []
        self.fail_entities = set()
        self.jpeg = JPEG_A
        self.cameras = ["camera.terrarium"]
        self.snapshot_calls = []

    def fetch_snapshot(self, entity_id):
        self.snapshot_calls.append(entity_id)
        if entity_id in self.fail_entities:
            raise HAError("camera offline (fake)")
        return self.jpeg

    def list_camera_entities(self):
        return list(self.cameras)

    def get_state(self, entity_id):
        return {"state": "31.5", "attributes": {}}

    def notify(self, service, title, message):
        self.notifications.append((service, title, message))


class FakeStream:
    """HaCameraStream stand-in: controllable frame + failure.

    Detection holds ONE acquire on it while it delivers
    frames; snapshots are only used when it is not held.
    """

    def __init__(self, frame=None):
        self.frame = frame
        self.acquires = 0
        self.releases = 0
        self._failed = False

    def acquire(self):
        self.acquires += 1
        return True

    def release(self):
        self.releases += 1

    def latest(self):
        return (self.frame, 1 if self.frame is not None else 0)

    def ok(self):
        return self.frame is not None and not self._failed

    def failed(self):
        return self._failed


class FixedDetector:
    mode = "model"
    class_names = ("bearded_dragon",)

    def detect(self, frame):
        return [BASK_DETECTION]


class RecordingPanel:
    """Panel stand-in recording every update() call's kwargs."""

    def __init__(self):
        self.updates = []
        self.events = []

    def update(self, **kwargs):
        self.updates.append(dict(kwargs))

    def add_event(self, kind, cls, at, snapshot=None):
        self.events.append((kind, cls, at, snapshot))


def make_worker(tmp, stream=None, cameras=None, fail_entities=None,
                **cfg_over):
    client = FakeClient()
    pub = MqttPublisher(
        SETTINGS, "camera.terrarium", ["bearded_dragon"],
        client=client, activity_enabled=False)
    pub.connect()
    pub._on_connect(client, None, None, 0)
    collector = UncertainFrameCollector(os.path.join(tmp, "unc"), 10)
    ha = FakeHA()
    if cameras is not None:
        ha.cameras = list(cameras)
    if fail_entities is not None:
        ha.fail_entities = set(fail_entities)
    cfg = {
        "camera_entity": "camera.terrarium",
        "confidence_threshold": 0.45,
        "uncertainty_low": 0.20,
        "analysis_width": 640,
        "scan_interval": 10,
        "heartbeat_interval": 60,
        "snapshot_dir": os.path.join(tmp, "snapshots"),
        "frozen_frame_seconds": 600,
    }
    cfg.update(cfg_over)
    worker = worker_main.Worker(
        cfg, ha, FixedDetector(), pub, collector, stream=stream)
    client.published.clear()
    return worker, client, ha


class TestHaOnly(unittest.TestCase):
    """One stream, then snapshots — no other source, ever."""

    def test_stream_frame_used_first_no_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            stream = FakeStream(frame=JPEG_A)
            worker, _client, ha = make_worker(tmp, stream=stream)
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertEqual(stream.acquires, 1)
            self.assertEqual(ha.snapshot_calls, [])
            self.assertEqual(panel.updates[-1]["frame_source"], "stream")
            self.assertEqual(
                panel.updates[-1]["camera_status"],
                "Connected — receiving frames")

    def test_snapshot_used_when_no_stream(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, ha = make_worker(tmp, stream=None)
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertEqual(ha.snapshot_calls, ["camera.terrarium"])
            self.assertEqual(panel.updates[-1]["frame_source"], "snapshot")
            self.assertEqual(panel.updates[-1]["frame_entity"],
                             "camera.terrarium")

    def test_both_down_is_a_failure_not_a_fake_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            stream = FakeStream(frame=None)
            worker, _client, ha = make_worker(
                tmp, stream=stream,
                fail_entities={"camera.terrarium"})
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(summary["present"], {})
            self.assertIn("Home Assistant",
                          panel.updates[-1]["camera_error"])
            self.assertNotIn("Frigate",
                             panel.updates[-1]["camera_error"])
            self.assertEqual(
                panel.updates[-1]["camera_status"],
                "Home Assistant camera unavailable — retrying")

    def test_no_camera_configured_is_still_ha_only(self):
        # A blank camera_entity still resolves through Home
        # Assistant (camera_resolve) — there is no other
        # source to fall back to, and no discovery of one.
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, ha = make_worker(
                tmp, stream=None,
                fail_entities={"camera.terrarium"})
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(ha.snapshot_calls, ["camera.terrarium"])


class TestBackoff(unittest.TestCase):
    def test_cycle_interval_grows_while_failing_and_resets(self):
        # Bounded exponential backoff: 10s, then doubling
        # every 3 consecutive failures (20s, 40s), capped
        # at 60s. Failures are Home Assistant fetch failures
        # now — a snapshot failing drives the worker.
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, ha = make_worker(
                tmp, stream=None,
                fail_entities={"camera.terrarium"})
            self.assertEqual(worker.cycle_interval(), 10)
            worker.run_once()
            worker.run_once()
            self.assertEqual(worker.cycle_interval(), 10)
            worker.run_once()  # 3rd failure: back off
            self.assertEqual(worker.cycle_interval(), 20)
            for _ in range(3):
                worker.run_once()  # 6 failures
            self.assertEqual(worker.cycle_interval(), 40)
            for _ in range(9):
                worker.run_once()  # 15 failures: capped
            self.assertEqual(worker.cycle_interval(), 60)
            ha.fail_entities = set()
            worker.run_once()  # recovery resets the interval
            self.assertEqual(worker.cycle_interval(), 10)


class TestFrameSourceReporting(unittest.TestCase):
    def test_status_and_report_show_frame_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            panel = PanelState(
                "camera.terrarium", "model",
                os.path.join(tmp, "snapshots"))
            panel.update(
                frame=JPEG_A, frame_at="2026-10-24T21:30:00+00:00",
                present={"bearded_dragon": False},
                confidence={"bearded_dragon": None},
                last_seen={}, camera_ok=True,
                frame_source="stream",
                frame_entity="camera.terrarium")
            status = panel.status()
            self.assertEqual(status["frame_source"], "stream")
            self.assertEqual(status["frame_entity"], "camera.terrarium")
            self.assertEqual(status["detection_source"],
                             "Home Assistant camera")
            report = panel.full_report()
            self.assertIn(
                "Frame source: stream (camera.terrarium)", report)
            self.assertIn(
                "Detection source: Home Assistant camera", report)
            self.assertNotIn("Frigate", report)


if __name__ == "__main__":
    unittest.main()
