"""Explicit source choice (v1.12.0): RTSP by default, the Home
Assistant camera chain restored for HA mode only.

The owner's feed works on the camera's RTSP stream URL by
default — one shared ffmpeg session (app/rtsp_source.py)
delivers detection frames, the panel live view, and the audio.
The Home Assistant chain (one held-open MJPEG stream +
camera_proxy snapshots, app/hastream.py + app/ha_api.py) is
back for home_assistant_camera mode only, gated behind
source_mode — never in RTSP mode, never a silent fallback.
An RTSP failure is a camera failure (reported + backoff
retry); a blank URL means no source at all and detection
waits. The removed options (camera_source, frigate_url,
frigate_camera) stay gone from the schema, the defaults and
the settings form (41 options now: 40 + source_mode).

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

RTSP_URL = "rtsp://spikecam:secretpass@192.168.1.42:554/stream2"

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
    """Home Assistant stand-in: notify only.

    RTSP-only (v1.11.0): the worker never fetches a snapshot
    or opens a camera stream through Home Assistant any more,
    so this fake has no fetch_snapshot / open_camera_stream
    at all — a test that needs one would fail loudly here.
    """

    def __init__(self):
        self.notifications = []

    def notify(self, service, title, message):
        self.notifications.append((service, title, message))


class FakeRtspSource:
    """RtspSource stand-in: controllable frame + failure."""

    source_kind = "rtsp"

    def __init__(self, frame=None):
        self.frame = frame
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


def make_worker(tmp, rtsp_source=None, **cfg_over):
    client = FakeClient()
    pub = MqttPublisher(
        SETTINGS, "camera.terrarium", ["bearded_dragon"],
        client=client, activity_enabled=False)
    pub.connect()
    pub._on_connect(client, None, None, 0)
    collector = UncertainFrameCollector(os.path.join(tmp, "unc"), 10)
    ha = FakeHA()
    cfg = {
        "camera_entity": "camera.terrarium",
        "confidence_threshold": 0.45,
        "uncertainty_low": 0.20,
        "analysis_width": 640,
        "scan_interval": 10,
        "heartbeat_interval": 60,
        "snapshot_dir": os.path.join(tmp, "snapshots"),
        "frozen_frame_seconds": 600,
        "live_stream_url": RTSP_URL,
        "audio_enabled": False,
        "audio_threshold": 0.08,
    }
    cfg.update(cfg_over)
    # Default: a fake source delivering nothing, so the
    # Worker never builds a real RtspSource (and never
    # spawns ffmpeg) in these tests. A blank URL is the
    # one case that must stay sourceless.
    if rtsp_source is None and str(cfg.get("live_stream_url", "")).strip():
        rtsp_source = FakeRtspSource(frame=None)
    worker = worker_main.Worker(
        cfg, ha, FixedDetector(), pub, collector,
        rtsp_source=rtsp_source)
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

    def test_worker_has_ha_chain_gated_to_ha_mode(self):
        # v1.12.0: the HA chain is BACK — but only for
        # home_assistant_camera mode. The Worker carries the
        # chain methods and the shared-stream attribute, while
        # this RTSP-mode worker has no HA stream built and
        # its RTSP source is the only frame source. The real
        # client has the snapshot/stream methods again.
        from ha_api import HomeAssistantAPI

        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, ha = make_worker(tmp)
            for method in ("_fetch_frame_from_ha",
                           "_release_detection_stream"):
                self.assertTrue(hasattr(worker, method), method)
            self.assertTrue(hasattr(worker, "ha_stream"))
            self.assertIsNone(worker.ha_stream)
            self.assertIsNotNone(worker.rtsp_source)
            self.assertTrue(hasattr(HomeAssistantAPI, "fetch_snapshot"))
            self.assertTrue(
                hasattr(HomeAssistantAPI, "open_camera_stream"))


class TestCameraConfig(unittest.TestCase):
    def test_frigate_options_are_gone(self):
        for key in ("camera_source", "frigate_url", "frigate_camera"):
            self.assertNotIn(key, DEFAULTS)
            self.assertNotIn(key, OPTION_KINDS)
        self.assertEqual(len(OPTION_KINDS), 55)
        fields = {f["key"]: f for f in settings_fields()}
        self.assertEqual(len(fields), 55)
        self.assertNotIn("camera_source", fields)

    def test_stale_frigate_keys_are_dropped_not_honoured(self):
        cfg = dict(DEFAULTS)
        cfg["camera_source"] = "frigate"
        cfg["frigate_url"] = "http://ccab4aaf-frigate:5000"
        cfg["frigate_camera"] = "spikesroom"
        out = validate_config(cfg)
        for key in ("camera_source", "frigate_url", "frigate_camera"):
            self.assertNotIn(key, out)


class TestWorkerRtspChain(unittest.TestCase):
    def test_rtsp_is_the_only_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = FakeRtspSource(frame=JPEG_A)
            worker, _client, ha = make_worker(
                tmp, rtsp_source=source)
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertEqual(panel.updates[-1]["frame_source"], "rtsp")
            self.assertEqual(
                panel.updates[-1]["frame_entity"], "camera.terrarium")
            self.assertEqual(
                panel.updates[-1]["camera_status"],
                "Connected — receiving frames")
            # Second cycle reuses the same shared source.
            summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertEqual(panel.updates[-1]["frame_source"], "rtsp")
            self.assertEqual(ha.notifications, [])

    def test_stale_source_is_a_failure_then_recovers(self):
        # No fresh frame from the RTSP source: the cycle
        # counts as a camera failure (no snapshot fallback
        # exists any more) and the next cycle recovers on
        # its own when frames return.
        with tempfile.TemporaryDirectory() as tmp:
            source = FakeRtspSource(frame=None)
            worker, _client, _ha = make_worker(
                tmp, rtsp_source=source)
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(
                panel.updates[-1]["camera_status"],
                "RTSP stream unavailable — retrying")
            source.frame = JPEG_A
            summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertEqual(panel.updates[-1]["frame_source"], "rtsp")

    def test_dead_source_is_a_failure_not_a_fallback(self):
        # The RTSP source dies mid-run: the cycle fails and
        # detection publishes nothing — it does NOT fall
        # back to any Home Assistant path.
        with tempfile.TemporaryDirectory() as tmp:
            source = FakeRtspSource(frame=JPEG_A)
            worker, _client, ha = make_worker(
                tmp, rtsp_source=source)
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            source._failed = True
            source.frame = None
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(summary["present"], {})
            self.assertIn("RTSP", panel.updates[-1]["camera_error"])
            self.assertEqual(
                panel.updates[-1]["camera_status"],
                "RTSP stream unavailable — retrying")

    def test_blank_url_is_no_source_detection_waits(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, _ha = make_worker(
                tmp, rtsp_source=None, live_stream_url="")
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(
                worker.camera_status(),
                "RTSP stream unavailable — retrying")
            self.assertIn("no live stream URL",
                          panel.updates[-1]["camera_error"])

    def test_consecutive_failures_open_offline_bout_and_notify_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = FakeRtspSource(frame=None)
            worker, _client, ha = make_worker(
                tmp, rtsp_source=source,
                notify_service="notify.mobile_app_pixel",
                notify_events=["camera_offline"])
            for _ in range(3):
                worker.run_once()
            self.assertEqual(len(ha.notifications), 1)
            _service, _title, message = ha.notifications[0]
            self.assertIn("RTSP", message)
            self.assertNotIn("Frigate", message)
            # A fourth failing cycle does not notify again.
            worker.run_once()
            self.assertEqual(len(ha.notifications), 1)

    def test_camera_status_before_first_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, _ha = make_worker(tmp)
            self.assertEqual(
                worker.camera_status(),
                "Connecting to RTSP stream")

    def test_test_camera_connection_uses_rtsp_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = FakeRtspSource(frame=JPEG_A)
            worker, _client, _ha = make_worker(
                tmp, rtsp_source=source)
            result = worker.test_camera_connection()
            self.assertTrue(result["ok"])
            self.assertIn("RTSP", result["detail"])
            self.assertEqual(result["cameras"], ["camera.terrarium"])
            source._failed = True
            source.frame = None
            result = worker.test_camera_connection()
            self.assertFalse(result["ok"])
            self.assertIn("RTSP", result["detail"])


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
            frame_source="rtsp",
            frame_entity="camera.terrarium",
            **updates)
        return panel

    def test_status_says_rtsp_stream(self):
        panel = PanelState(
            "camera.terrarium", "model",
            os.path.join(tempfile.mkdtemp(), "snapshots"))
        status = panel.status()
        self.assertEqual(status["detection_source"],
                         "RTSP stream (live stream URL)")
        self.assertEqual(status["camera_status"],
                         "Connecting to RTSP stream")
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

    def test_report_names_rtsp_stream_and_frame_path(self):
        panel = self._panel(
            camera_status="RTSP stream unavailable — retrying",
            last_error="RTSP stream error",
            frame_failures=2)
        report = panel.full_report()
        self.assertIn(
            "Detection source: RTSP stream (live stream URL)", report)
        self.assertIn(
            "Frame source: rtsp (camera.terrarium)", report)
        self.assertIn(
            "Camera status: RTSP stream unavailable "
            "— retrying", report)
        self.assertIn("RTSP stream error", report)
        self.assertNotIn("Frigate", report)

    def test_learning_report_names_rtsp_stream(self):
        panel = self._panel()
        report = panel.learning_report()
        self.assertIn(
            "Detection source: RTSP stream (live stream URL)", report)
        self.assertNotIn("Frigate", report)

    def test_page_has_no_frigate_anywhere(self):
        self.assertNotIn("frigate", _PAGE_HTML.lower())
        self.assertNotIn("Frigate", _PAGE_HTML)
        self.assertIn("RTSP stream", _PAGE_HTML)
        # v1.12.0: "Home Assistant camera" is now a named
        # source-mode choice in the panel (the other mode) —
        # Frigate is still gone everywhere.
        self.assertIn("Home Assistant camera", _PAGE_HTML)
        self.assertNotIn("frigaterediscover", _PAGE_HTML)

    def test_diagnostics_report_has_no_frigate(self):
        panel = self._panel()
        report = panel.diagnostics_report()
        self.assertNotIn("Frigate", report)
        self.assertIn("Frame source history", report)


class TestDiagnosticsRtsp(unittest.TestCase):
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
             "activity", "audio"})

    def test_frames_from_rtsp_say_rtsp(self):
        by_id = self._by_id(run_checks(self._state(
            frame_source="rtsp",
            frame_at="2026-10-25T00:00:00+00:00",
            camera_ok=True)))
        self.assertEqual(by_id["frames"]["status"], "ok")
        self.assertIn("rtsp", by_id["frames"]["detail"])

    def test_camera_down_is_a_frames_failure(self):
        by_id = self._by_id(run_checks(self._state(
            camera_ok=False,
            camera_error="RTSP stream error")))
        self.assertEqual(by_id["frames"]["status"], "fail")
        self.assertIn("RTSP stream error", by_id["frames"]["detail"])


if __name__ == "__main__":
    unittest.main()
