"""Home Assistant camera only (v1.10.4): Frigate is gone.

The owner's feed works on the Home Assistant camera, not
Frigate — Frigate never actually ran on his machine (only
Frigate Proxy). So detection reads from the Home Assistant
camera only, and there is no other source anywhere:

* one held-open Home Assistant MJPEG stream, then
  camera_proxy snapshots (configured entity first; the
  other cameras Home Assistant knows about only when the
  configured one is missing — a 404 — never on a 5xx, when
  the camera is saturated). v1.10.3 rules kept: never a
  snapshot while the stream session is held, and no retry
  into saturation. The Tapo C200's 2-stream limit is still
  real — the HA path was flaky before (camera_proxy 500s)
  and can be flaky again — so the panel, the full report
  and the diagnostics always say which path each frame
  actually came from, and never mention Frigate at all.
* the removed options (camera_source, frigate_url,
  frigate_camera) are gone from the schema, the defaults
  and the settings form (41 -> 38 options). A saved
  1.10.3 config carrying them is accepted and the stale
  keys are dropped, never honoured.

Everything runs on fakes — no network, no real camera.
"""
import importlib.util
import io
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import main as worker_main
from config import DEFAULTS, validate_config
from detector import Detection
from diagnostics import run_checks
from ha_api import CameraUnavailable, HAError
from mqtt_pub import MqttPublisher
from selfconfig import OPTION_KINDS, settings_fields
from uncertain import UncertainFrameCollector
from webui import _PAGE_HTML, PanelState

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
        self.fail_404_entities = set()
        self.jpeg = JPEG_A
        self.cameras = ["camera.terrarium"]
        self.snapshot_calls = []

    def fetch_snapshot(self, entity_id):
        self.snapshot_calls.append(entity_id)
        if entity_id in self.fail_404_entities:
            raise CameraUnavailable(
                f"camera {entity_id} not found (HTTP 404).")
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
    """HaCameraStream stand-in: controllable frame + failure."""

    def __init__(self, frame=None):
        self.frame = frame
        self.acquires = 0
        self.releases = 0
        self._failed = False
        # False simulates HaCameraStream refusing an acquire
        # inside its post-failure cooldown (v1.10.3).
        self.acquire_ok = True

    def acquire(self):
        self.acquires += 1
        return self.acquire_ok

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
                fail_404_entities=None, **cfg_over):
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
    if fail_404_entities is not None:
        ha.fail_404_entities = set(fail_404_entities)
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


class TestNoFrigateModule(unittest.TestCase):
    def test_frigate_module_is_gone(self):
        self.assertIsNone(importlib.util.find_spec("frigate"))

    def test_worker_has_no_frigate_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, _ha = make_worker(tmp)
            for attr in ("_frigate_url", "_frigate_camera",
                         "_frigate_auto", "_frigate_discovered",
                         "_frigate_probed", "_frigate_reachable",
                         "_camera_source", "_ha_fallback"):
                self.assertFalse(hasattr(worker, attr), attr)
            for method in ("_probe_frigate", "rediscover_frigate",
                           "_adopt_frigate", "frigate_status",
                           "test_frigate_connection"):
                self.assertFalse(hasattr(worker, method), method)


class TestCameraConfig(unittest.TestCase):
    def test_frigate_options_are_gone(self):
        for key in ("camera_source", "frigate_url", "frigate_camera"):
            self.assertNotIn(key, DEFAULTS)
            self.assertNotIn(key, OPTION_KINDS)
        self.assertEqual(len(OPTION_KINDS), 38)
        fields = {f["key"]: f for f in settings_fields()}
        self.assertEqual(len(fields), 38)
        self.assertNotIn("camera_source", fields)

    def test_stale_frigate_keys_are_dropped_not_honoured(self):
        cfg = dict(DEFAULTS)
        cfg["camera_source"] = "frigate"
        cfg["frigate_url"] = "http://ccab4aaf-frigate:5000"
        cfg["frigate_camera"] = "spikesroom"
        out = validate_config(cfg)
        for key in ("camera_source", "frigate_url", "frigate_camera"):
            self.assertNotIn(key, out)


class TestWorkerHaChain(unittest.TestCase):
    def test_stream_is_first_and_held(self):
        with tempfile.TemporaryDirectory() as tmp:
            stream = FakeStream(frame=JPEG_A)
            worker, _client, ha = make_worker(tmp, stream=stream)
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            # Detection holds ONE stream reference, not one
            # acquire per cycle.
            self.assertEqual(stream.acquires, 1)
            self.assertEqual(ha.snapshot_calls, [])
            self.assertEqual(panel.updates[-1]["frame_source"], "stream")
            self.assertEqual(
                panel.updates[-1]["frame_entity"], "camera.terrarium")
            self.assertEqual(
                panel.updates[-1]["camera_status"],
                "Connected — receiving frames")
            # Second cycle reuses the held stream, no new acquire.
            summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertEqual(stream.acquires, 1)
            self.assertEqual(panel.updates[-1]["frame_source"], "stream")

    def test_stale_stream_takes_no_snapshot(self):
        # v1.10.3: a held stream that is stale (no fresh frame)
        # but NOT failed still holds its Tapo session. Taking
        # a snapshot now would open a second session on the
        # same sub-stream while the stream session is alive —
        # the exact pattern that saturates the camera's
        # 2-stream limit. So this cycle takes no snapshot and
        # counts as a camera failure; the hold is kept so the
        # stream can recover on its own, and the stall
        # detector marks it failed soon enough for snapshots
        # to take over.
        with tempfile.TemporaryDirectory() as tmp:
            stream = FakeStream(frame=None)  # held, but no fresh frame
            worker, _client, ha = make_worker(tmp, stream=stream)
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(ha.snapshot_calls, [])
            # The hold is kept (not released): the stream may
            # still recover, and no second session was opened.
            self.assertEqual(stream.acquires, 1)
            self.assertEqual(stream.releases, 0)
            # The stream recovers on its own: the next cycle
            # uses its frames again, still with no snapshot.
            stream.frame = JPEG_A
            summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertEqual(panel.updates[-1]["frame_source"], "stream")
            self.assertEqual(ha.snapshot_calls, [])

    def test_failed_stream_releases_hold_and_uses_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            stream = FakeStream(frame=JPEG_A)
            worker, _client, ha = make_worker(tmp, stream=stream)
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertEqual(stream.acquires, 1)
            # The stream dies mid-run: the next cycle releases
            # the hold and falls through to snapshots.
            stream._failed = True
            stream.frame = None
            summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertEqual(stream.releases, 1)
            self.assertEqual(panel.updates[-1]["frame_source"], "snapshot")

    def test_stream_reacquire_waits_out_cooldown(self):
        # v1.10.3: after the stream fails and the hold is
        # released, the worker must NOT force a re-acquire
        # while the stream is inside its cooldown — acquire()
        # refusing is accepted (one attempt per cycle, never
        # hammered), and the cycle snapshots once, configured
        # entity only, with no retry into saturation.
        with tempfile.TemporaryDirectory() as tmp:
            stream = FakeStream(frame=JPEG_A)
            worker, _client, ha = make_worker(
                tmp, stream=stream,
                fail_entities={"camera.terrarium"})
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertEqual(stream.acquires, 1)
            # The stream dies: the next cycle releases the
            # hold and falls through to the (failing) snapshot.
            stream._failed = True
            stream.frame = None
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(stream.releases, 1)
            self.assertEqual(ha.snapshot_calls, ["camera.terrarium"])
            # Cooldown: acquire() refuses. The worker accepts
            # that — one acquire attempt, no hold, one snapshot
            # attempt (configured entity only), no retry.
            stream.acquire_ok = False
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(stream.acquires, 2)
            self.assertEqual(stream.releases, 1)
            self.assertEqual(ha.snapshot_calls,
                             ["camera.terrarium", "camera.terrarium"])

    def test_snapshot_5xx_tries_configured_entity_only(self):
        # v1.10.3: a 5xx means the camera is saturated. Trying
        # the other entity would hit the same full camera with
        # another session, so only the configured entity is
        # tried and the cycle fails instead of piling on.
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, ha = make_worker(
                tmp, stream=None,
                cameras=["camera.terrarium", "camera.other"],
                fail_entities={"camera.terrarium"})
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(ha.snapshot_calls, ["camera.terrarium"])

    def test_snapshot_404_tries_other_ha_cameras(self):
        # A 404 is entity-specific (that camera is gone), not
        # saturation — the other camera may genuinely answer.
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, ha = make_worker(
                tmp, stream=None,
                cameras=["camera.terrarium", "camera.other"],
                fail_404_entities={"camera.terrarium"})
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertEqual(ha.snapshot_calls,
                             ["camera.terrarium", "camera.other"])
            self.assertEqual(panel.updates[-1]["frame_source"], "snapshot")
            self.assertEqual(panel.updates[-1]["frame_entity"],
                             "camera.other")

    def test_no_stream_goes_straight_to_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, ha = make_worker(tmp, stream=None)
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertEqual(ha.snapshot_calls, ["camera.terrarium"])
            self.assertEqual(panel.updates[-1]["frame_source"], "snapshot")

    def test_everything_down_is_a_failure_not_a_fake_frame(self):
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
            self.assertEqual(panel.updates[-1]["frame_failures"], 1)

    def test_offline_notification_names_ha_camera_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            stream = FakeStream(frame=None)
            worker, _client, ha = make_worker(
                tmp, stream=stream,
                fail_entities={"camera.terrarium"},
                notify_service="notify.mobile_app_pixel",
                notify_events=["camera_offline"])
            for _ in range(3):
                worker.run_once()
            self.assertTrue(ha.notifications)
            _service, _title, message = ha.notifications[0]
            self.assertIn("Home Assistant", message)
            self.assertNotIn("Frigate", message)

    def test_camera_status_before_first_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, _ha = make_worker(tmp)
            self.assertEqual(
                worker.camera_status(),
                "Connecting to Home Assistant camera")

    def test_test_camera_connection_uses_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, ha = make_worker(tmp, stream=None)
            result = worker.test_camera_connection()
            self.assertTrue(result["ok"])
            self.assertIn("camera.terrarium", result["detail"])
            self.assertEqual(ha.snapshot_calls, ["camera.terrarium"])
            ha.fail_entities = {"camera.terrarium"}
            result = worker.test_camera_connection()
            self.assertFalse(result["ok"])
            self.assertIn("camera.terrarium", result["detail"])


class TestPanelCamera(unittest.TestCase):
    def _panel(self, **updates):
        panel = PanelState(
            "camera.terrarium", "model",
            os.path.join(tempfile.mkdtemp(), "snapshots"),
            settings={"camera_entity": "camera.terrarium"})
        panel.update(
            frame=JPEG_A, frame_at="2026-10-25T00:00:00+00:00",
            present={"bearded_dragon": False},
            confidence={"bearded_dragon": None},
            last_seen={}, camera_ok=True,
            frame_source="snapshot",
            frame_entity="camera.terrarium",
            **updates)
        return panel

    def test_status_says_home_assistant_camera(self):
        panel = PanelState(
            "camera.terrarium", "model",
            os.path.join(tempfile.mkdtemp(), "snapshots"))
        status = panel.status()
        self.assertEqual(status["detection_source"],
                         "Home Assistant camera")
        self.assertEqual(status["camera_status"],
                         "Connecting to Home Assistant camera")
        self.assertNotIn("camera_source", status)
        for key in status:
            self.assertNotIn("frigate", key.lower())

    def test_status_carries_camera_status(self):
        panel = self._panel(
            camera_status="Connected — receiving frames",
            last_frame_at="2026-10-25T00:00:00+00:00",
            frame_failures=0)
        self.assertEqual(panel.status()["camera_status"],
                         "Connected — receiving frames")
        self.assertEqual(panel.status()["frame_failures"], 0)

    def test_report_names_ha_camera_and_frame_path(self):
        panel = self._panel(
            camera_status="Home Assistant camera unavailable — retrying",
            last_error="camera_proxy returned HTTP 500",
            frame_failures=2)
        report = panel.full_report()
        self.assertIn(
            "Detection source: Home Assistant camera", report)
        self.assertIn(
            "Frame source: snapshot (camera.terrarium)", report)
        self.assertIn(
            "Camera status: Home Assistant camera unavailable "
            "— retrying", report)
        self.assertIn("camera_proxy returned HTTP 500", report)
        self.assertNotIn("Frigate", report)

    def test_learning_report_names_ha_camera(self):
        panel = self._panel()
        report = panel.learning_report()
        self.assertIn(
            "Detection source: Home Assistant camera", report)
        self.assertNotIn("Frigate", report)

    def test_page_has_no_frigate_anywhere(self):
        self.assertNotIn("frigate", _PAGE_HTML.lower())
        self.assertNotIn("Frigate", _PAGE_HTML)
        self.assertIn("Home Assistant camera", _PAGE_HTML)
        self.assertNotIn("frigaterediscover", _PAGE_HTML)

    def test_diagnostics_report_has_no_frigate(self):
        panel = self._panel()
        report = panel.diagnostics_report()
        self.assertNotIn("Frigate", report)
        self.assertIn("Frame source history", report)


class TestDiagnosticsHa(unittest.TestCase):
    def _state(self, **over):
        state = {
            "frame_source": None,
            "frame_at": None,
            "stale": False,
            "camera_ok": None,
            "camera_error": None,
            "model_loaded": True,
            "model_path": "/share/animal_detector/bearded_dragon.onnx",
            "model_sha_matches": True,
            "last_detection_at": None,
            "mqtt_connected": None,
            "storage_free_mb": 76000,
            "storage_path": "/share",
            "activity_enabled": False,
            "activity_db_ok": True,
        }
        state.update(over)
        return state

    def _by_id(self, checks):
        return {c["id"]: c for c in checks}

    def test_no_frigate_check_exists(self):
        by_id = self._by_id(run_checks(self._state()))
        self.assertNotIn("frigate", by_id)
        self.assertEqual(
            set(by_id),
            {"frames", "model", "detection", "mqtt", "storage",
             "activity"})

    def test_frames_from_snapshot_say_snapshot(self):
        by_id = self._by_id(run_checks(self._state(
            frame_source="snapshot",
            frame_at="2026-10-25T00:00:00+00:00",
            camera_ok=True)))
        self.assertEqual(by_id["frames"]["status"], "ok")
        self.assertIn("snapshot", by_id["frames"]["detail"])

    def test_camera_down_is_a_frames_failure(self):
        by_id = self._by_id(run_checks(self._state(
            camera_ok=False,
            camera_error="camera_proxy returned HTTP 500")))
        self.assertEqual(by_id["frames"]["status"], "fail")
        self.assertIn("HTTP 500", by_id["frames"]["detail"])


if __name__ == "__main__":
    unittest.main()
