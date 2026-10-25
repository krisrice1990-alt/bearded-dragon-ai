"""Camera source option (v1.10.2): Frigate + Home Assistant fallback.

The owner asked for the Tapo/HA camera path back as an OPTION
beside Frigate — not as a silent replacement. New option
``camera_source``:

* "frigate" (default) — today's v1.10.1 behaviour, exactly:
  Frigate is the only detection source; no stream, no
  snapshot, no other camera, ever.
* "frigate_or_ha" — Frigate first, then ONE held-open Home
  Assistant MJPEG stream, then camera_proxy snapshots
  (configured entity first; the other cameras Home
  Assistant knows about only when the configured one is
  missing — a 404 — never on a 5xx, when the camera is
  saturated). v1.10.3: never a snapshot while the stream
  session is held, and no retry into saturation. The Tapo
  C200's 2-stream limit is still real — the HA path was
  flaky before (camera_proxy 500s) and can be flaky again —
  so the panel, the full report and the diagnostics must
  always say which path each frame actually came from, never
  dress a Home Assistant picture up as a Frigate one.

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
from diagnostics import run_checks
from frigate import FrigateError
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
                fail_404_entities=None,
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
        cfg, ha, FixedDetector(), pub, collector, stream=stream,
        frigate_auto_detect=frigate_auto_detect)
    client.published.clear()
    return worker, client, ha


def no_frigate(*args, **kwargs):
    """Injected discovery: nothing answers."""
    return None, []


class TestCameraSourceConfig(unittest.TestCase):
    def test_default_is_frigate(self):
        out = validate_config(dict(DEFAULTS))
        self.assertEqual(out["camera_source"], "frigate")

    def test_blank_means_frigate(self):
        cfg = dict(DEFAULTS)
        cfg["camera_source"] = ""
        out = validate_config(cfg)
        self.assertEqual(out["camera_source"], "frigate")

    def test_frigate_or_ha_accepted(self):
        cfg = dict(DEFAULTS)
        cfg["camera_source"] = "frigate_or_ha"
        out = validate_config(cfg)
        self.assertEqual(out["camera_source"], "frigate_or_ha")

    def test_value_is_lowercased(self):
        cfg = dict(DEFAULTS)
        cfg["camera_source"] = "Frigate_Or_HA"
        out = validate_config(cfg)
        self.assertEqual(out["camera_source"], "frigate_or_ha")

    def test_other_values_rejected(self):
        for bad in ("ha", "both", "tap o", "frigate_or_snapshot"):
            cfg = dict(DEFAULTS)
            cfg["camera_source"] = bad
            with self.assertRaises(ConfigError, msg=bad):
                validate_config(cfg)

    def test_option_is_editable_and_counted(self):
        self.assertIn("camera_source", OPTION_KINDS)
        self.assertEqual(len(OPTION_KINDS), 41)
        fields = {f["key"]: f for f in settings_fields()}
        self.assertEqual(fields["camera_source"]["kind"],
                         "camera_source")
        self.assertEqual(fields["camera_source"]["choices"],
                         ["frigate", "frigate_or_ha"])


class TestWorkerHaFallback(unittest.TestCase):
    def test_default_mode_never_falls_back(self):
        # No camera_source in the config: the default is
        # Frigate-only, exactly as v1.10.1.
        with tempfile.TemporaryDirectory() as tmp:
            stream = FakeStream(frame=JPEG_A)
            worker, _client, ha = make_worker(
                tmp, stream=stream,
                frigate_url="http://ccab4aaf-frigate:5000",
                frigate_camera="spikesroom",
                frigate_auto_detect=no_frigate)
            self.assertEqual(worker._camera_source, "frigate")
            self.assertFalse(worker._ha_fallback)
            panel = RecordingPanel()
            worker.panel = panel
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    side_effect=FrigateError("timed out")):
                summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(ha.snapshot_calls, [])
            self.assertEqual(stream.acquires, 0)

    def test_frigate_down_uses_held_stream(self):
        with tempfile.TemporaryDirectory() as tmp:
            stream = FakeStream(frame=JPEG_A)
            worker, _client, ha = make_worker(
                tmp, stream=stream,
                camera_source="frigate_or_ha",
                frigate_url="http://ccab4aaf-frigate:5000",
                frigate_camera="spikesroom",
                frigate_auto_detect=no_frigate)
            panel = RecordingPanel()
            worker.panel = panel
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    side_effect=FrigateError("timed out")):
                summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            # Detection holds ONE stream reference, not one
            # acquire per cycle.
            self.assertEqual(stream.acquires, 1)
            self.assertEqual(ha.snapshot_calls, [])
            self.assertEqual(panel.updates[-1]["frame_source"], "stream")
            self.assertEqual(
                panel.updates[-1]["frame_entity"], "camera.terrarium")
            # Frigate is still reported as failing — the
            # stream does not hide that.
            self.assertEqual(
                panel.updates[-1]["frigate_status"],
                "Frigate unavailable — retrying")
            self.assertEqual(panel.updates[-1]["frigate_failures"], 1)
            # Second cycle reuses the held stream, no new acquire.
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    side_effect=FrigateError("timed out")):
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
            worker, _client, ha = make_worker(
                tmp, stream=stream,
                camera_source="frigate_or_ha",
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
            # The hold is kept (not released): the stream may
            # still recover, and no second session was opened.
            self.assertEqual(stream.acquires, 1)
            self.assertEqual(stream.releases, 0)
            # The stream recovers on its own: the next cycle
            # uses its frames again, still with no snapshot.
            stream.frame = JPEG_A
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    side_effect=FrigateError("timed out")):
                summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertEqual(panel.updates[-1]["frame_source"], "stream")
            self.assertEqual(ha.snapshot_calls, [])

    def test_failed_stream_releases_hold_and_uses_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            stream = FakeStream(frame=JPEG_A)
            worker, _client, ha = make_worker(
                tmp, stream=stream,
                camera_source="frigate_or_ha",
                frigate_url="http://ccab4aaf-frigate:5000",
                frigate_camera="spikesroom",
                frigate_auto_detect=no_frigate)
            panel = RecordingPanel()
            worker.panel = panel
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    side_effect=FrigateError("timed out")):
                summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertEqual(stream.acquires, 1)
            # The stream dies mid-run: the next cycle releases
            # the hold and falls through to snapshots.
            stream._failed = True
            stream.frame = None
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    side_effect=FrigateError("timed out")):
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
                camera_source="frigate_or_ha",
                frigate_url="http://ccab4aaf-frigate:5000",
                frigate_camera="spikesroom",
                frigate_auto_detect=no_frigate,
                fail_entities={"camera.terrarium"})
            panel = RecordingPanel()
            worker.panel = panel
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    side_effect=FrigateError("timed out")):
                summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertEqual(stream.acquires, 1)
            # The stream dies: the next cycle releases the
            # hold and falls through to the (failing) snapshot.
            stream._failed = True
            stream.frame = None
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    side_effect=FrigateError("timed out")):
                summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(stream.releases, 1)
            self.assertEqual(ha.snapshot_calls, ["camera.terrarium"])
            # Cooldown: acquire() refuses. The worker accepts
            # that — one acquire attempt, no hold, one snapshot
            # attempt (configured entity only), no retry.
            stream.acquire_ok = False
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    side_effect=FrigateError("timed out")):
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
                camera_source="frigate_or_ha",
                frigate_url="http://ccab4aaf-frigate:5000",
                frigate_camera="spikesroom",
                frigate_auto_detect=no_frigate,
                cameras=["camera.terrarium", "camera.other"],
                fail_entities={"camera.terrarium"})
            panel = RecordingPanel()
            worker.panel = panel
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    side_effect=FrigateError("timed out")):
                summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(ha.snapshot_calls, ["camera.terrarium"])

    def test_snapshot_404_tries_other_ha_cameras(self):
        # A 404 is entity-specific (that camera is gone), not
        # saturation — the other camera may genuinely answer.
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, ha = make_worker(
                tmp, stream=None,
                camera_source="frigate_or_ha",
                frigate_url="http://ccab4aaf-frigate:5000",
                frigate_camera="spikesroom",
                frigate_auto_detect=no_frigate,
                cameras=["camera.terrarium", "camera.other"],
                fail_404_entities={"camera.terrarium"})
            panel = RecordingPanel()
            worker.panel = panel
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    side_effect=FrigateError("timed out")):
                summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertEqual(ha.snapshot_calls,
                             ["camera.terrarium", "camera.other"])
            self.assertEqual(panel.updates[-1]["frame_source"], "snapshot")
            self.assertEqual(panel.updates[-1]["frame_entity"],
                             "camera.other")

    def test_everything_down_is_a_failure_not_a_fake_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            stream = FakeStream(frame=None)
            worker, _client, ha = make_worker(
                tmp, stream=stream,
                camera_source="frigate_or_ha",
                frigate_url="http://ccab4aaf-frigate:5000",
                frigate_camera="spikesroom",
                frigate_auto_detect=no_frigate,
                fail_entities={"camera.terrarium"})
            panel = RecordingPanel()
            worker.panel = panel
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    side_effect=FrigateError("timed out")):
                summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(summary["present"], {})
            self.assertIn("Home Assistant",
                          panel.updates[-1]["camera_error"])
            self.assertIn("Frigate",
                          panel.updates[-1]["camera_error"])

    def test_no_frigate_camera_goes_straight_to_ha(self):
        # No Frigate camera selected at all: the HA chain is
        # tried at once, and Frigate is never even fetched.
        with tempfile.TemporaryDirectory() as tmp:
            stream = FakeStream(frame=JPEG_A)
            worker, _client, ha = make_worker(
                tmp, stream=stream,
                camera_source="frigate_or_ha",
                frigate_auto_detect=no_frigate)
            panel = RecordingPanel()
            worker.panel = panel
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    side_effect=AssertionError(
                        "Frigate must not be tried with no camera")):
                summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertEqual(panel.updates[-1]["frame_source"], "stream")

    def test_frigate_recovery_releases_stream_hold(self):
        with tempfile.TemporaryDirectory() as tmp:
            stream = FakeStream(frame=JPEG_A)
            worker, _client, ha = make_worker(
                tmp, stream=stream,
                camera_source="frigate_or_ha",
                frigate_url="http://ccab4aaf-frigate:5000",
                frigate_camera="spikesroom",
                frigate_auto_detect=no_frigate)
            panel = RecordingPanel()
            worker.panel = panel
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    side_effect=FrigateError("timed out")):
                self.assertTrue(worker.run_once()["camera_ok"])
            self.assertEqual(stream.acquires, 1)
            self.assertEqual(stream.releases, 0)
            # Frigate answers again: detection goes back to
            # Frigate and frees the Tapo stream slot.
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    return_value=JPEG_B):
                summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertEqual(panel.updates[-1]["frame_source"], "frigate")
            self.assertEqual(stream.releases, 1)
            self.assertEqual(
                panel.updates[-1]["frigate_status"],
                "Connected — receiving frames")

    def test_offline_notification_names_both_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            stream = FakeStream(frame=None)
            worker, _client, ha = make_worker(
                tmp, stream=stream,
                camera_source="frigate_or_ha",
                frigate_url="http://ccab4aaf-frigate:5000",
                frigate_camera="spikesroom",
                frigate_auto_detect=no_frigate,
                fail_entities={"camera.terrarium"},
                notify_service="notify.mobile_app_pixel",
                notify_events=["camera_offline"])
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    side_effect=FrigateError("timed out")):
                for _ in range(3):
                    worker.run_once()
            self.assertTrue(ha.notifications)
            _service, _title, message = ha.notifications[0]
            self.assertIn("or Home Assistant", message)
            self.assertNotIn("until Frigate answers again", message)


class TestPanelCameraSource(unittest.TestCase):
    def _panel(self, **updates):
        panel = PanelState(
            "camera.terrarium", "model",
            os.path.join(tempfile.mkdtemp(), "snapshots"),
            settings={"camera_source": "frigate_or_ha",
                      "frigate_camera": "", "frigate_url": ""})
        panel.update(
            frame=JPEG_A, frame_at="2026-10-25T00:00:00+00:00",
            present={"bearded_dragon": False},
            confidence={"bearded_dragon": None},
            last_seen={}, camera_ok=True,
            frame_source="snapshot",
            frame_entity="camera.terrarium",
            **updates)
        return panel

    def test_status_defaults_to_frigate(self):
        panel = PanelState(
            "camera.terrarium", "model",
            os.path.join(tempfile.mkdtemp(), "snapshots"))
        self.assertEqual(panel.status()["camera_source"], "frigate")

    def test_status_carries_camera_source(self):
        panel = self._panel(camera_source="frigate_or_ha")
        self.assertEqual(panel.status()["camera_source"],
                         "frigate_or_ha")
        self.assertEqual(
            panel.status()["detection_source"],
            "Frigate first, Home Assistant camera as fallback")

    def test_status_detection_source_is_frigate_only_by_default(self):
        panel = PanelState(
            "camera.terrarium", "model",
            os.path.join(tempfile.mkdtemp(), "snapshots"))
        self.assertEqual(panel.status()["detection_source"],
                         "Frigate only")

    def test_report_names_ha_mode_and_frame_path(self):
        panel = self._panel(
            camera_source="frigate_or_ha",
            frigate_status="Frigate unavailable — retrying",
            frigate_last_error="connection refused",
            frigate_failures=2,
            frigate_probed=True)
        report = panel.full_report()
        self.assertIn(
            "Detection source: Frigate first, Home Assistant "
            "camera as fallback", report)
        self.assertIn(
            "Frame source: snapshot (camera.terrarium)", report)
        self.assertIn("detection is using the Home Assistant camera",
                      report)

    def test_report_still_says_frigate_only_in_default_mode(self):
        panel = PanelState(
            "camera.terrarium", "model",
            os.path.join(tempfile.mkdtemp(), "snapshots"),
            settings={"camera_source": "frigate",
                      "frigate_camera": "spikesroom",
                      "frigate_url":
                          "http://ccab4aaf-frigate-oldcpu:5000"})
        panel.update(
            frame=JPEG_A, frame_at="2026-10-25T00:00:00+00:00",
            present={"bearded_dragon": False},
            confidence={"bearded_dragon": None},
            last_seen={}, camera_ok=True,
            frame_source="frigate",
            frame_entity="camera.terrarium",
            camera_source="frigate",
            frigate_status="Connected — receiving frames",
            frigate_camera="spikesroom",
            frigate_url="http://ccab4aaf-frigate-oldcpu:5000",
            frigate_auto=True,
            frigate_probed=True)
        report = panel.full_report()
        self.assertIn("Detection source: Frigate only", report)

    def test_learning_report_carries_ha_mode(self):
        panel = self._panel(
            camera_source="frigate_or_ha",
            frigate_status="Frigate unavailable — retrying",
            frigate_probed=True)
        report = panel.learning_report()
        self.assertIn(
            "Detection source: Frigate first, Home Assistant "
            "camera as fallback", report)

    def test_page_carries_ha_option(self):
        self.assertIn("frigate_or_ha", _PAGE_HTML)
        self.assertIn("Home Assistant camera", _PAGE_HTML)


class TestDiagnosticsHaMode(unittest.TestCase):
    def _state(self, **over):
        state = {
            "frigate_url": "",
            "frigate_camera": "",
            "frigate_reachable": None,
            "frigate_error": None,
            "camera_source": "frigate_or_ha",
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

    def test_no_frigate_in_ha_mode_is_warn_not_fail(self):
        by_id = self._by_id(run_checks(self._state()))
        self.assertEqual(by_id["frigate"]["status"], "warn")
        self.assertIn("Home Assistant camera",
                      by_id["frigate"]["detail"])
        self.assertNotIn("only detection source",
                         by_id["frigate"]["detail"])

    def test_frigate_unreachable_in_ha_mode_is_warn(self):
        by_id = self._by_id(run_checks(self._state(
            frigate_url="http://ccab4aaf-frigate:5000",
            frigate_camera="spikesroom",
            frigate_reachable=False,
            frigate_error="connection refused")))
        self.assertEqual(by_id["frigate"]["status"], "warn")
        self.assertIn("connection refused",
                      by_id["frigate"]["detail"])
        self.assertIn("Home Assistant camera",
                      by_id["frigate"]["detail"])

    def test_frigate_unreachable_in_frigate_mode_is_fail(self):
        by_id = self._by_id(run_checks(self._state(
            camera_source="frigate",
            frigate_url="http://ccab4aaf-frigate:5000",
            frigate_camera="spikesroom",
            frigate_reachable=False,
            frigate_error="connection refused")))
        self.assertEqual(by_id["frigate"]["status"], "fail")

    def test_frames_from_snapshot_say_snapshot(self):
        by_id = self._by_id(run_checks(self._state(
            frame_source="snapshot",
            frame_at="2026-10-25T00:00:00+00:00",
            camera_ok=True)))
        self.assertEqual(by_id["frames"]["status"], "ok")
        self.assertIn("snapshot", by_id["frames"]["detail"])


if __name__ == "__main__":
    unittest.main()
