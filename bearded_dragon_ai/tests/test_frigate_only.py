"""Frigate-only mode (v1.9.10): Frigate is the ONLY detection source.

The owner's spec, from another AI and adopted verbatim: the
add-on must automatically discover and use Frigate as its
only camera source for AI detection. No Home Assistant
camera_proxy snapshots, no Home Assistant MJPEG streams, no
other camera source as a detection fallback. When Frigate
fails, the add-on reports the problem and retries — it never
switches to another source, never disables detection
silently, and never pretends a frame was processed when none
was received. When Frigate returns, detection recovers
automatically on the selected Frigate camera.

Everything runs against a fake Frigate HTTP server (stdlib
http.server on 127.0.0.1) or injected fakes — no real
Frigate, no real camera, no network beyond localhost.
"""
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import frigate as frigate_mod
import main as worker_main
from config import DEFAULTS, validate_config
from detector import Detection
from frigate import FrigateError, match_camera
from ha_api import HAError
from mqtt_pub import MqttPublisher
from uncertain import UncertainFrameCollector
from webui import _PAGE_HTML, PanelServer, PanelState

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
NOT_A_JPEG = b"this is not a jpeg image" * 10


class FakeFrigateHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # keep test output clean
        pass

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/api/config":
            body = self.server.config_body
            if body is None:
                payload = {
                    "cameras": {name: {} for name in
                                self.server.frigate_cameras},
                }
                body = json.dumps(payload).encode("utf-8")
            self._send(200, body, "application/json")
            return
        if self.path.startswith("/api/") and \
                self.path.endswith("/latest.jpg"):
            name = self.path[len("/api/"):-len("/latest.jpg")]
            if name in self.server.frigate_cameras:
                status = self.server.latest_status
                body = (self.server.latest_body
                        if self.server.latest_body is not None
                        else JPEG_B)
                self._send(status, body, "image/jpeg")
                return
            self._send(404, b"no such camera", "text/plain")
            return
        self._send(404, b"not found", "text/plain")


class FakeFrigateServer:
    """A Frigate on 127.0.0.1, serving the given camera names."""

    def __init__(self, cameras, config_body=None,
                 latest_status=200, latest_body=None):
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), FakeFrigateHandler)
        self.server.daemon_threads = True
        self.server.frigate_cameras = list(cameras)
        self.server.config_body = config_body
        self.server.latest_status = latest_status
        self.server.latest_body = latest_body
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        return False

    @property
    def base_url(self) -> str:
        host, port = self.server.server_address
        return f"http://{host}:{port}"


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

    Detection never touches it in Frigate-only mode — the
    tests below assert it is never acquired, even when it
    holds a fresh frame.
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
                frigate_auto_detect=None, on_frigate_adopted=None,
                frigate_reprobe_seconds=1800.0, **cfg_over):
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
        on_frigate_adopted=on_frigate_adopted,
        frigate_auto_detect=frigate_auto_detect,
        frigate_reprobe_seconds=frigate_reprobe_seconds)
    client.published.clear()
    return worker, client, ha


def no_frigate(*args, **kwargs):
    """Injected discovery: nothing answers."""
    return None, []


class TestMatchCamera(unittest.TestCase):
    # (entity_id, friendly_name) pairs for the enclosure
    # camera, as the worker hands them to match_camera().
    # The slug normalizes to "spikesroomspikecamhdstream".
    ENTITY_LABELS = [("camera.spikesroom_spikecam_hd_stream", None)]

    def test_single_unmatched_camera_is_not_adopted_here(self):
        # match_camera() never adopts a lone unmatched camera
        # — adopting Frigate's only camera is the WORKER's
        # rule (_probe_frigate), not this function's.
        matched, matched_names = match_camera(
            ["cam1"], self.ENTITY_LABELS)
        self.assertIsNone(matched)
        self.assertEqual(matched_names, [])

    def test_strong_match_on_entity_slug(self):
        matched, matched_names = match_camera(
            ["terrarium"], [("camera.terrarium", None)])
        self.assertEqual(matched, "terrarium")
        self.assertEqual(matched_names, ["terrarium"])

    def test_strong_match_on_friendly_name(self):
        matched, matched_names = match_camera(
            ["spike_cam"], [("camera.terrarium", "Spike Cam")])
        self.assertEqual(matched, "spike_cam")
        self.assertEqual(matched_names, ["spike_cam"])

    def test_unique_weak_match_wins(self):
        # "spikecam" is contained in the normalized entity
        # slug; "front_door" matches nothing.
        matched, matched_names = match_camera(
            ["front_door", "spikecam"], self.ENTITY_LABELS)
        self.assertEqual(matched, "spikecam")
        self.assertEqual(matched_names, ["spikecam"])

    def test_two_strong_matches_require_selection(self):
        # Each name matches a different Home Assistant
        # camera — two credible matches, so none is adopted.
        matched, matched_names = match_camera(
            ["spikecam", "garden_cam"],
            [("camera.spikecam", None),
             ("camera.garden_cam", None)])
        self.assertIsNone(matched)
        self.assertEqual(sorted(matched_names),
                         ["garden_cam", "spikecam"])

    def test_no_match_returns_empty(self):
        matched, matched_names = match_camera(
            ["front_door", "back_yard"], self.ENTITY_LABELS)
        self.assertIsNone(matched)
        self.assertEqual(matched_names, [])

    def test_no_cameras_is_no_match(self):
        matched, matched_names = match_camera(
            [], self.ENTITY_LABELS)
        self.assertIsNone(matched)
        self.assertEqual(matched_names, [])

    def test_generic_tokens_do_not_count_as_matches(self):
        # "hd" appears in the entity id but "hd_cam" is not
        # a credible match for the enclosure — only the real
        # name token matches.
        matched, matched_names = match_camera(
            ["hd_cam", "spikecam"], self.ENTITY_LABELS)
        self.assertEqual(matched, "spikecam")
        self.assertEqual(matched_names, ["spikecam"])

    def test_short_containment_below_four_chars_is_no_match(self):
        # A weak match needs the shorter side to be at least
        # 4 characters — "abc" contained in "abcdef" is not
        # enough to guess on.
        matched, matched_names = match_camera(
            ["abcdef"], [("camera.abc", None)])
        self.assertIsNone(matched)
        self.assertEqual(matched_names, [])

    def test_empty_labels_match_nothing(self):
        matched, matched_names = match_camera(["spikecam"], [])
        self.assertIsNone(matched)
        self.assertEqual(matched_names, [])


class TestFrigateErrorKind(unittest.TestCase):
    def test_auth_status_on_401(self):
        with FakeFrigateServer(
                ["spikesroom"], latest_status=401) as srv:
            with self.assertRaises(FrigateError) as ctx:
                frigate_mod.fetch_latest_jpeg(srv.base_url, "spikesroom")
            self.assertEqual(ctx.exception.kind, "auth")

    def test_invalid_frame_kind_on_non_jpeg(self):
        with FakeFrigateServer(
                ["spikesroom"], latest_body=NOT_A_JPEG) as srv:
            with self.assertRaises(FrigateError) as ctx:
                frigate_mod.fetch_latest_jpeg(srv.base_url, "spikesroom")
            self.assertEqual(ctx.exception.kind, "invalid_frame")

    def test_unavailable_kind_when_host_down(self):
        with self.assertRaises(FrigateError) as ctx:
            frigate_mod.fetch_latest_jpeg(
                "http://127.0.0.1:1", "spikesroom", timeout=2)
        self.assertEqual(ctx.exception.kind, "unavailable")


class TestWorkerFrigateOnly(unittest.TestCase):
    def test_detection_uses_frigate_only(self):
        # Frigate configured AND snapshots working AND a
        # fresh stream held: detection still comes from
        # Frigate alone — no snapshot call, stream never
        # acquired (the worker keeps the stream argument
        # only so existing callers keep constructing).
        with tempfile.TemporaryDirectory() as tmp:
            stream = FakeStream(frame=JPEG_A)
            worker, _client, ha = make_worker(
                tmp, stream=stream,
                frigate_url="http://ccab4aaf-frigate:5000",
                frigate_camera="spikesroom",
                frigate_auto_detect=no_frigate)
            self.assertIs(worker.stream, stream)
            panel = RecordingPanel()
            worker.panel = panel
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    return_value=JPEG_B) as fetch:
                summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            fetch.assert_called_once_with(
                "http://ccab4aaf-frigate:5000", "spikesroom")
            self.assertEqual(ha.snapshot_calls, [])
            self.assertEqual(stream.acquires, 0)
            self.assertEqual(panel.updates[-1]["frame_source"], "frigate")
            self.assertEqual(
                panel.updates[-1]["frigate_status"],
                "Connected — receiving frames")

    def test_frigate_timeout_never_falls_back(self):
        # Spec requirement 2: a Frigate timeout never triggers
        # a Home Assistant snapshot or stream fallback.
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

    def test_failed_request_disconnected_then_retries(self):
        # Spec requirement 3: a failed request produces a
        # disconnected status and retries.
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, ha = make_worker(
                tmp,
                frigate_url="http://ccab4aaf-frigate:5000",
                frigate_camera="spikesroom",
                frigate_auto_detect=no_frigate)
            panel = RecordingPanel()
            worker.panel = panel
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    side_effect=FrigateError("connection refused")):
                summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(
                panel.updates[-1]["frigate_status"],
                "Frigate unavailable — retrying")
            self.assertIn("connection refused",
                          panel.updates[-1]["frigate_last_error"])
            # Recovery: the next good fetch reconnects and the
            # failure count resets.
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    return_value=JPEG_B):
                summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertEqual(
                panel.updates[-1]["frigate_status"],
                "Connected — receiving frames")
            self.assertEqual(
                panel.updates[-1]["frigate_failures"], 0)
            self.assertIsNotNone(
                panel.updates[-1]["frigate_last_frame_at"])

    def test_frigate_restart_recovered_automatically(self):
        # Spec requirement 4: Frigate goes away and comes
        # back — detection recovers on its own, no restart.
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, ha = make_worker(
                tmp,
                frigate_url="http://ccab4aaf-frigate:5000",
                frigate_camera="spikesroom",
                frigate_auto_detect=no_frigate)
            panel = RecordingPanel()
            worker.panel = panel
            attempts = {"n": 0}

            def flaky(*args, **kwargs):
                attempts["n"] += 1
                if attempts["n"] <= 2:
                    raise FrigateError("connection refused")
                return JPEG_B

            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    side_effect=flaky):
                self.assertFalse(worker.run_once()["camera_ok"])
                self.assertFalse(worker.run_once()["camera_ok"])
                self.assertTrue(worker.run_once()["camera_ok"])
            self.assertEqual(
                panel.updates[-1]["frigate_status"],
                "Connected — receiving frames")

    def test_invalid_jpeg_rejected(self):
        # Spec requirement 5: an invalid JPEG is rejected —
        # never fed to the detector, status says so.
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, ha = make_worker(
                tmp,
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
            self.assertEqual(
                panel.updates[-1]["frigate_status"],
                "Invalid frame received")
            self.assertEqual(ha.snapshot_calls, [])

    def test_auth_error_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, ha = make_worker(
                tmp,
                frigate_url="http://ccab4aaf-frigate:5000",
                frigate_camera="spikesroom",
                frigate_auto_detect=no_frigate)
            panel = RecordingPanel()
            worker.panel = panel
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    side_effect=FrigateError(
                        "returned HTTP 401", kind="auth")):
                summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(
                panel.updates[-1]["frigate_status"],
                "Authentication or permission error")

    def test_discovery_selects_unique_credible_match(self):
        # Spec requirement 6: several cameras, one credible
        # match for the enclosure — adopted automatically.
        # The enclosure entity is listed by Home Assistant,
        # so its slug is what match_camera compares against.
        with FakeFrigateServer(["front_door", "spikecam"]) as srv:
            with tempfile.TemporaryDirectory() as tmp:
                worker, _client, ha = make_worker(
                    tmp, frigate_url=srv.base_url,
                    cameras=["camera.spikesroom_spikecam_hd_stream"],
                    camera_entity="camera.spikesroom_spikecam_hd_stream")
                self.assertTrue(worker._frigate_auto)
                self.assertEqual(worker._frigate_camera, "spikecam")
                self.assertEqual(
                    worker.frigate_status(), "Connecting to Frigate")
                panel = RecordingPanel()
                worker.panel = panel
                summary = worker.run_once()
                self.assertTrue(summary["camera_ok"])
                self.assertEqual(
                    panel.updates[-1]["frame_source"], "frigate")

    def test_multiple_matches_require_selection(self):
        # Spec requirement 7: several credible matches — do
        # not guess; report and wait for a pick. Each Frigate
        # name matches a different Home Assistant camera, so
        # neither is a unique match for the enclosure.
        with FakeFrigateServer(
                ["spikecam", "garden_cam"]) as srv:
            with tempfile.TemporaryDirectory() as tmp:
                worker, _client, ha = make_worker(
                    tmp, frigate_url=srv.base_url,
                    cameras=["camera.spikecam", "camera.garden_cam"])
                self.assertFalse(worker._frigate_auto)
                self.assertEqual(worker._frigate_camera, "")
                self.assertEqual(
                    worker.frigate_status(),
                    "Multiple possible cameras — selection required")
                self.assertEqual(
                    sorted(worker._frigate_discovered),
                    ["garden_cam", "spikecam"])
                panel = RecordingPanel()
                worker.panel = panel
                summary = worker.run_once()
                self.assertFalse(summary["camera_ok"])
                self.assertEqual(ha.snapshot_calls, [])
                self.assertEqual(
                    panel.updates[-1]["frigate_status"],
                    "Multiple possible cameras — selection required")

    def test_no_frigate_camera_clear_error(self):
        # Spec requirement 8: Frigate answers but lists no
        # camera — a clear error, not a fallback.
        with FakeFrigateServer([]) as srv:
            with tempfile.TemporaryDirectory() as tmp:
                worker, _client, ha = make_worker(
                    tmp, frigate_url=srv.base_url)
                self.assertEqual(
                    worker.frigate_status(), "Camera not found")
                panel = RecordingPanel()
                worker.panel = panel
                summary = worker.run_once()
                self.assertFalse(summary["camera_ok"])
                self.assertEqual(ha.snapshot_calls, [])
                self.assertEqual(
                    panel.updates[-1]["frigate_status"],
                    "Camera not found")

    def test_no_frigate_instance_is_discovering(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, ha = make_worker(
                tmp, frigate_auto_detect=no_frigate)
            self.assertEqual(
                worker.frigate_status(), "Discovering Frigate")
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(ha.snapshot_calls, [])
            self.assertEqual(
                panel.updates[-1]["frigate_status"],
                "Discovering Frigate")

    def test_manual_overrides_work(self):
        # Spec requirement 9: an explicit URL + camera is
        # used as configured, and never probed.
        def exploding_probe(*args, **kwargs):
            raise AssertionError(
                "explicit frigate_camera must not be probed")

        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, ha = make_worker(
                tmp,
                frigate_url="http://ccab4aaf-frigate:5000",
                frigate_camera="spikesroom",
                frigate_auto_detect=exploding_probe)
            self.assertFalse(worker._frigate_probed)
            panel = RecordingPanel()
            worker.panel = panel
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    return_value=JPEG_B):
                summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertEqual(
                panel.updates[-1]["frame_source"], "frigate")

    def test_retry_forces_immediate_reprobe(self):
        # The panel's retry action: a Frigate installed after
        # startup is found at once, not at the next 30-minute
        # window. rediscover_frigate() returns (ok, message).
        calls = {"n": 0}
        state = {"cameras": []}

        def probe(url=None, timeout=3):
            calls["n"] += 1
            if state["cameras"]:
                return "http://ccab4aaf-frigate-oldcpu:5000", \
                    list(state["cameras"])
            return None, []

        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, ha = make_worker(
                tmp, frigate_auto_detect=probe,
                frigate_reprobe_seconds=1800.0)
            self.assertEqual(calls["n"], 1)
            state["cameras"] = ["spikesroom"]
            worker.run_once()  # inside the window: no re-probe
            self.assertEqual(calls["n"], 1)
            ok, message = worker.rediscover_frigate()
            self.assertTrue(ok)
            self.assertIn("spikesroom", message)
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    return_value=JPEG_B):
                panel = RecordingPanel()
                worker.panel = panel
                summary = worker.run_once()
            self.assertEqual(calls["n"], 2)
            self.assertTrue(worker._frigate_auto)
            self.assertTrue(summary["camera_ok"])

    def test_retry_never_switches_adopted_camera(self):
        # A retry must not silently switch to another camera.
        state = {"cameras": ["spikesroom"]}

        def probe(url=None, timeout=3):
            return "http://ccab4aaf-frigate:5000", list(state["cameras"])

        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, ha = make_worker(
                tmp, frigate_auto_detect=probe)
            self.assertEqual(worker._frigate_camera, "spikesroom")
            state["cameras"] = ["othercam"]
            ok, message = worker.rediscover_frigate()
            self.assertTrue(ok)
            self.assertIn("no change", message)
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    return_value=JPEG_B):
                summary = worker.run_once()
            self.assertEqual(worker._frigate_camera, "spikesroom")
            self.assertTrue(summary["camera_ok"])

    def test_exponential_backoff(self):
        # Bounded exponential backoff while failing, reset on
        # recovery: 10s, then 20s, 40s, capped at 60s.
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
                for _ in range(3):
                    worker.run_once()
            self.assertEqual(worker.cycle_interval(), 20)
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    side_effect=FrigateError("down")):
                for _ in range(3):
                    worker.run_once()
            self.assertEqual(worker.cycle_interval(), 40)
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    side_effect=FrigateError("down")):
                for _ in range(9):
                    worker.run_once()
            self.assertEqual(worker.cycle_interval(), 60)
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    return_value=JPEG_B):
                worker.run_once()
            self.assertEqual(worker.cycle_interval(), 10)

    def test_repeated_identical_error_logged_once(self):
        # Identical fetch errors must not flood the log: the
        # first is a warning, repeats are debug.
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, ha = make_worker(
                tmp,
                frigate_url="http://ccab4aaf-frigate:5000",
                frigate_camera="spikesroom",
                frigate_auto_detect=no_frigate)
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    side_effect=FrigateError("connection refused")), \
                    mock.patch.object(worker_main.log, "warning") \
                    as warn, \
                    mock.patch.object(worker_main.log, "debug") \
                    as debug:
                worker.run_once()
                worker.run_once()
                worker.run_once()
            self.assertEqual(warn.call_count, 1)
            self.assertTrue(debug.call_count >= 2)


class TestPanelFrigateOnly(unittest.TestCase):
    def _panel(self, **updates):
        panel = PanelState(
            "camera.terrarium", "model",
            os.path.join(tempfile.mkdtemp(), "snapshots"))
        panel.update(
            frame=JPEG_A, frame_at="2026-10-24T21:30:00+00:00",
            present={"bearded_dragon": False},
            confidence={"bearded_dragon": None},
            last_seen={}, camera_ok=True,
            frame_source="frigate",
            frame_entity="camera.terrarium",
            **updates)
        return panel

    def test_status_carries_frigate_state(self):
        panel = self._panel(
            frigate_status="Connected — receiving frames",
            frigate_last_frame_at="2026-10-24T22:00:00+00:00",
            frigate_last_error=None,
            frigate_failures=0,
            frigate_camera="spikesroom",
            frigate_url="http://ccab4aaf-frigate-oldcpu:5000",
            frigate_auto=True,
            frigate_probed=True)
        status = panel.status()
        self.assertEqual(status["frigate_status"],
                         "Connected — receiving frames")
        self.assertEqual(status["frigate_last_frame_at"],
                         "2026-10-24T22:00:00+00:00")
        self.assertIsNone(status["frigate_last_error"])
        self.assertEqual(status["frigate_failures"], 0)

    def test_report_says_frigate_only_and_status(self):
        panel = self._panel(
            frigate_status="Frigate unavailable — retrying",
            frigate_last_error="connection refused",
            frigate_failures=5,
            frigate_camera="spikesroom",
            frigate_url="http://ccab4aaf-frigate-oldcpu:5000",
            frigate_auto=True,
            frigate_probed=True)
        report = panel.full_report()
        self.assertIn("Detection source: Frigate only", report)
        self.assertIn(
            "Frigate status: Frigate unavailable — retrying", report)
        self.assertIn("connection refused", report)
        self.assertIn("Consecutive failed Frigate frames: 5", report)

    def test_report_multiple_cameras_lists_selection(self):
        panel = self._panel(
            frigate_status="Multiple possible cameras — selection required",
            frigate_discovered=["spikecam", "spikesroom_cam"],
            frigate_camera="",
            frigate_url="http://ccab4aaf-frigate:5000",
            frigate_probed=True)
        report = panel.full_report()
        self.assertIn("Multiple possible cameras", report)
        self.assertIn("spikecam", report)
        self.assertIn("spikesroom_cam", report)
        self.assertIn("set frigate_camera to pick one", report)

    def test_learning_report_carries_frigate_status(self):
        panel = self._panel(
            frigate_status="Connected — receiving frames",
            frigate_camera="spikesroom",
            frigate_url="http://ccab4aaf-frigate-oldcpu:5000",
            frigate_auto=True,
            frigate_probed=True)
        report = panel.learning_report()
        self.assertIn("Detection source: Frigate only", report)
        self.assertIn("Connected — receiving frames", report)

    def test_page_says_frigate_only(self):
        self.assertIn("Camera source: Frigate only", _PAGE_HTML)
        self.assertIn("api/learning-report", _PAGE_HTML)

    def test_rediscover_endpoint_requires_token_and_calls_back(self):
        called = []
        panel = PanelState(
            "camera.terrarium", "model",
            os.path.join(tempfile.mkdtemp(), "snapshots"))

        def rediscover():
            called.append(True)
            return (True,
                    "Found Frigate camera spikesroom — detection "
                    "is using Frigate now.")

        panel.set_frigate_rediscover(rediscover)
        server = PanelServer(panel, 0)
        server.start()
        self.addCleanup(server.stop)
        base = f"http://127.0.0.1:{server.port}"

        def post(token):
            data = f"token={token}".encode("utf-8")
            req = urllib.request.Request(
                base + "/frigate/rediscover", data=data, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return resp.status, resp.read()
            except urllib.error.HTTPError as exc:
                return exc.code, exc.read()

        code, body = post("wrong-token")
        self.assertNotEqual(code, 200)
        self.assertEqual(called, [])
        code, body = post(panel.form_token)
        self.assertEqual(code, 200)
        self.assertIn(b'"ok": true', body)
        self.assertIn(b"Found Frigate camera spikesroom", body)
        self.assertEqual(called, [True])

    def test_rediscover_without_worker_says_unavailable(self):
        panel = PanelState(
            "camera.terrarium", "model",
            os.path.join(tempfile.mkdtemp(), "snapshots"))
        ok, message = panel.rediscover_frigate()
        self.assertFalse(ok)
        self.assertIn("not available", message)


if __name__ == "__main__":
    unittest.main()
