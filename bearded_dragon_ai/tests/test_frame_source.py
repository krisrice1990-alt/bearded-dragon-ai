"""Frame sources (v1.9.10): Frigate is the ONLY detection source.

The owner's Tapo C200 allows only 2 concurrent streams, and every
Home Assistant snapshot opens another stream session — so the
camera_proxy 500s once the slots are taken. Frigate already holds
a stream open, so its latest.jpg costs the camera no new session
at all. Since v1.9.9 detection reads from Frigate ONLY: no held-open
MJPEG stream, no camera_proxy snapshot, no other camera as a
fallback. When Frigate fails, the cycle counts as a camera failure
and the panel says so — it never silently shows another camera's
picture as Spike, and never pretends a frame was processed.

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
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import main as worker_main
from config import DEFAULTS, ConfigError, validate_config
from detector import Detection
from frigate import FrigateError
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

    In Frigate-only mode detection never acquires it — the
    stream belongs to the panel's live view only.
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
                frigate_auto_detect=None, **cfg_over):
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
        cfg, ha, FixedDetector(), pub, collector, stream=stream,
        frigate_auto_detect=frigate_auto_detect)
    client.published.clear()
    return worker, client, ha


def no_frigate(*args, **kwargs):
    """Injected discovery: nothing answers."""
    return None, []


class TestFrigateOnlyNoFallback(unittest.TestCase):
    """No stream, no snapshot, no other camera — ever."""

    def test_frigate_timeout_never_triggers_snapshot_or_stream(self):
        with tempfile.TemporaryDirectory() as tmp:
            stream = FakeStream(frame=JPEG_A)
            worker, _client, ha = make_worker(
                tmp, stream=stream,
                frigate_url="http://ccab4aaf-frigate:5000",
                frigate_camera="spikesroom",
                frigate_auto_detect=no_frigate)
            panel = RecordingPanel()
            worker.panel = panel
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    side_effect=FrigateError("timed out")):
                summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(ha.snapshot_calls, [])
            self.assertEqual(stream.acquires, 0)
            self.assertEqual(
                panel.updates[-1]["frigate_status"],
                "Frigate unavailable — retrying")
            self.assertEqual(
                panel.updates[-1]["frigate_failures"], 1)

    def test_unconfigured_with_no_frigate_is_disconnected(self):
        # No Frigate configured and none answering: the
        # worker is disconnected — it does not fall back to
        # a snapshot of the Home Assistant camera.
        with tempfile.TemporaryDirectory() as tmp:
            stream = FakeStream(frame=JPEG_A)
            worker, _client, ha = make_worker(
                tmp, stream=stream, frigate_auto_detect=no_frigate)
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(ha.snapshot_calls, [])
            self.assertEqual(stream.acquires, 0)
            self.assertEqual(
                panel.updates[-1]["frigate_status"],
                "Discovering Frigate")

    def test_bad_jpeg_counts_as_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            stream = FakeStream(frame=JPEG_A)
            worker, _client, ha = make_worker(
                tmp, stream=stream,
                frigate_url="http://ccab4aaf-frigate:5000",
                frigate_camera="spikesroom",
                frigate_auto_detect=no_frigate)
            panel = RecordingPanel()
            worker.panel = panel
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    side_effect=FrigateError(
                        "did not return a JPEG image",
                        kind="invalid_frame")):
                summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(ha.snapshot_calls, [])
            self.assertEqual(stream.acquires, 0)
            self.assertEqual(
                panel.updates[-1]["frigate_status"],
                "Invalid frame received")
            self.assertEqual(
                panel.updates[-1]["frigate_failures"], 1)


class TestFrigateFirst(unittest.TestCase):
    def test_frigate_frame_used_first_when_configured(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Frigate configured AND a fresh stream available:
            # Frigate still wins — it is the first source, and
            # neither the stream nor a snapshot is touched.
            stream = FakeStream(frame=JPEG_A)
            worker, _client, ha = make_worker(
                tmp,
                stream=stream,
                frigate_url="http://ccab4aaf-frigate:5000",
                frigate_camera="spikesroom",
                frigate_auto_detect=no_frigate)
            ha.fail_entities = {"camera.terrarium"}
            panel = RecordingPanel()
            worker.panel = panel
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    return_value=JPEG_B) as fetch:
                summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            fetch.assert_called_once_with(
                "http://ccab4aaf-frigate:5000", "spikesroom")
            self.assertEqual(stream.acquires, 0)
            self.assertEqual(ha.snapshot_calls, [])
            self.assertEqual(panel.updates[-1]["frame_source"], "frigate")

    def test_no_stream_fallback_when_frigate_fails(self):
        # Frigate configured, a fresh stream held, Frigate
        # down: the cycle fails — the stream is NOT used as
        # a detection source, even though it has a frame.
        with tempfile.TemporaryDirectory() as tmp:
            stream = FakeStream(frame=JPEG_A)
            worker, _client, ha = make_worker(
                tmp,
                stream=stream,
                frigate_url="http://ccab4aaf-frigate:5000",
                frigate_camera="spikesroom",
                frigate_auto_detect=no_frigate)
            panel = RecordingPanel()
            worker.panel = panel
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    side_effect=FrigateError("frigate is down")):
                summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(stream.acquires, 0)
            self.assertEqual(ha.snapshot_calls, [])
            self.assertEqual(
                panel.updates[-1]["frigate_status"],
                "Frigate unavailable — retrying")

    def test_unconfigured_worker_never_calls_frigate_fetch(self):
        # No Frigate configured and none answering: Frigate
        # is not even tried for a frame, and no snapshot
        # fills the gap — the worker waits for Frigate.
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, ha = make_worker(
                tmp, frigate_auto_detect=no_frigate)
            ha.fail_entities = {"camera.terrarium"}
            panel = RecordingPanel()
            worker.panel = panel
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    side_effect=AssertionError(
                        "Frigate must not be tried unconfigured")):
                summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(ha.snapshot_calls, [])
            self.assertEqual(
                panel.updates[-1]["frigate_status"],
                "Discovering Frigate")

    def test_frigate_bad_jpeg_counts_as_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, ha = make_worker(
                tmp,
                frigate_url="http://ccab4aaf-frigate:5000",
                frigate_camera="spikesroom",
                frigate_auto_detect=no_frigate)
            ha.fail_entities = {"camera.terrarium"}
            panel = RecordingPanel()
            worker.panel = panel
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    side_effect=FrigateError(
                        "did not return a JPEG image",
                        kind="invalid_frame")):
                summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(ha.snapshot_calls, [])
            self.assertEqual(
                panel.updates[-1]["frigate_status"],
                "Invalid frame received")


class TestBackoff(unittest.TestCase):
    def test_cycle_interval_grows_while_failing_and_resets(self):
        # Bounded exponential backoff: 10s, then doubling
        # every 3 consecutive failures (20s, 40s), capped
        # at 60s. Failures are Frigate fetch failures now — a
        # snapshot failing can no longer drive the worker.
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, ha = make_worker(
                tmp,
                frigate_url="http://ccab4aaf-frigate:5000",
                frigate_camera="spikesroom",
                frigate_auto_detect=no_frigate)
            self.assertEqual(worker.cycle_interval(), 10)
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    side_effect=FrigateError("down")):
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
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    return_value=JPEG_B):
                worker.run_once()  # recovery resets the interval
            self.assertEqual(worker.cycle_interval(), 10)


class TestFrigateConfig(unittest.TestCase):
    def test_camera_without_url_uses_addon_default(self):
        cfg = dict(DEFAULTS)
        cfg["frigate_camera"] = "spikesroom"
        out = validate_config(cfg)
        self.assertEqual(out["frigate_url"],
                         "http://ccab4aaf-frigate:5000")

    def test_url_without_camera_accepted_for_auto_detect(self):
        # v1.9.9: a URL without a camera is valid — auto-detect
        # probes that URL first and fills the camera in when
        # Frigate has exactly one. The URL is kept as given.
        cfg = dict(DEFAULTS)
        cfg["frigate_url"] = "http://ccab4aaf-frigate-oldcpu:5000"
        out = validate_config(cfg)
        self.assertEqual(out["frigate_url"],
                         "http://ccab4aaf-frigate-oldcpu:5000")
        self.assertEqual(out["frigate_camera"], "")

    def test_url_bad_scheme_rejected(self):
        cfg = dict(DEFAULTS)
        cfg["frigate_url"] = "ftp://frigate:5000"
        cfg["frigate_camera"] = "spikesroom"
        with self.assertRaises(ConfigError):
            validate_config(cfg)

    def test_camera_bad_name_rejected(self):
        cfg = dict(DEFAULTS)
        cfg["frigate_camera"] = "spike/room"
        with self.assertRaises(ConfigError):
            validate_config(cfg)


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
                frame_source="frigate",
                frame_entity="camera.terrarium")
            status = panel.status()
            self.assertEqual(status["frame_source"], "frigate")
            self.assertEqual(status["frame_entity"], "camera.terrarium")
            report = panel.full_report()
            self.assertIn(
                "Frame source: frigate (camera.terrarium)", report)


if __name__ == "__main__":
    unittest.main()
