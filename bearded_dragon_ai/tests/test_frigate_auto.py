"""Frigate auto-detect (v1.9.9): find Frigate, adopt one camera.

The owner's Tapo C200 allows only 2 concurrent streams, and
every Home Assistant snapshot opens another stream session —
so the camera_proxy 500s once the slots are taken. Frigate
already holds a stream open, so its latest.jpg costs the
camera nothing. v1.9.5 made Frigate the first frame source
when its camera name was typed in; v1.9.9 removes the typing:
the worker probes the known Frigate add-on addresses at
startup (and again, at most every 30 minutes, while nothing
is adopted — so a Frigate installed later is picked up
without a restart) and adopts the camera automatically when
Frigate has exactly one. Several cameras: the list is
recorded and NOT guessed. No Frigate answering: nothing
changes. An explicit frigate_camera always wins and is never
probed. The panel live view then comes from Frigate's
latest.jpg (FrigateLive, polling about every 2 seconds)
instead of the dying Home Assistant stream.

Everything runs against a fake Frigate HTTP server
(stdlib http.server on 127.0.0.1) or injected fakes — no
real Frigate, no real camera, no network beyond localhost.
"""
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import frigate as frigate_mod
import main as worker_main
from config import DEFAULTS, validate_config
from detector import Detection
from frigate import FrigateError, FrigateLive, auto_detect, discover_cameras
from ha_api import HAError
from liveview import LiveView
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


class FakeFrigateHandler(BaseHTTPRequestHandler):
    """Serves /api/config and /api/<cam>/latest.jpg from the
    server's `frigate_cameras` (list of names) and `config_body`
    (raw bytes to answer /api/config with, when set)."""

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
                self._send(200, JPEG_B, "image/jpeg")
                return
            self._send(404, b"no such camera", "text/plain")
            return
        self._send(404, b"not found", "text/plain")


class FakeFrigateServer:
    """A Frigate on 127.0.0.1, serving the given camera names."""

    def __init__(self, cameras, config_body=None):
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), FakeFrigateHandler)
        self.server.daemon_threads = True
        self.server.frigate_cameras = list(cameras)
        self.server.config_body = config_body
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
    """HaCameraStream stand-in: controllable frame + failure."""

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


class TestDiscoverCameras(unittest.TestCase):
    def test_returns_names_in_config_order(self):
        with FakeFrigateServer(["spikesroom"]) as srv:
            self.assertEqual(
                discover_cameras(srv.base_url), ["spikesroom"])
        with FakeFrigateServer(["cam_a", "cam_b"]) as srv:
            self.assertEqual(
                discover_cameras(srv.base_url), ["cam_a", "cam_b"])

    def test_http_error_is_frigate_error(self):
        with FakeFrigateServer(["spikesroom"]) as srv:
            with self.assertRaises(FrigateError):
                discover_cameras(srv.base_url + "/nope", timeout=2)

    def test_non_json_config_is_frigate_error(self):
        with FakeFrigateServer(
                ["spikesroom"], config_body=b"not json") as srv:
            with self.assertRaises(FrigateError):
                discover_cameras(srv.base_url)

    def test_config_without_cameras_is_frigate_error(self):
        with FakeFrigateServer(
                ["spikesroom"],
                config_body=b'{"mqtt": {}}') as srv:
            with self.assertRaises(FrigateError):
                discover_cameras(srv.base_url)

    def test_unreachable_host_is_frigate_error(self):
        with self.assertRaises(FrigateError):
            discover_cameras("http://127.0.0.1:1", timeout=2)


class TestAutoDetect(unittest.TestCase):
    def test_configured_url_tried_first(self):
        with FakeFrigateServer(["spikesroom"]) as srv:
            base, names = auto_detect(
                configured_url=srv.base_url, timeout=2)
            self.assertEqual(base, srv.base_url)
            self.assertEqual(names, ["spikesroom"])

    def test_configured_failure_falls_through_to_candidates(self):
        with FakeFrigateServer(["spikesroom"]) as srv:
            with mock.patch.object(
                    frigate_mod, "CANDIDATE_BASE_URLS",
                    (srv.base_url,)):
                base, names = auto_detect(
                    configured_url="http://127.0.0.1:1", timeout=2)
            self.assertEqual(base, srv.base_url)
            self.assertEqual(names, ["spikesroom"])

    def test_candidates_probed_when_nothing_configured(self):
        with FakeFrigateServer(["spikesroom"]) as srv:
            with mock.patch.object(
                    frigate_mod, "CANDIDATE_BASE_URLS",
                    (srv.base_url,)):
                base, names = auto_detect(timeout=2)
            self.assertEqual(base, srv.base_url)
            self.assertEqual(names, ["spikesroom"])

    def test_nothing_answering_returns_empty(self):
        with mock.patch.object(
                frigate_mod, "CANDIDATE_BASE_URLS",
                ("http://127.0.0.1:1",)):
            self.assertEqual(auto_detect(timeout=1), (None, []))

    def test_candidate_list_includes_the_old_cpu_variant(self):
        self.assertIn(
            "http://ccab4aaf-frigate-oldcpu:5000",
            frigate_mod.CANDIDATE_BASE_URLS)
        self.assertEqual(
            frigate_mod.CANDIDATE_BASE_URLS[0],
            "http://ccab4aaf-frigate:5000")


class TestWorkerAutoDetect(unittest.TestCase):
    def test_single_camera_adopted_at_startup(self):
        with FakeFrigateServer(["spikesroom"]) as srv:
            with tempfile.TemporaryDirectory() as tmp:
                worker, _client, ha = make_worker(
                    tmp, frigate_url=srv.base_url)
                self.assertTrue(worker._frigate_auto)
                self.assertEqual(
                    worker._frigate_camera, "spikesroom")
                self.assertEqual(worker._frigate_url, srv.base_url)
                panel = RecordingPanel()
                worker.panel = panel
                with mock.patch.object(
                        worker_main, "fetch_latest_jpeg",
                        return_value=JPEG_B) as fetch:
                    summary = worker.run_once()
                self.assertTrue(summary["camera_ok"])
                fetch.assert_called_once_with(
                    srv.base_url, "spikesroom")
                # No snapshot opened, no stream touched.
                self.assertEqual(ha.snapshot_calls, [])
                self.assertEqual(
                    panel.updates[-1]["frame_source"], "frigate")
                self.assertTrue(panel.updates[-1]["frigate_auto"])
                self.assertEqual(
                    panel.updates[-1]["frigate_camera"], "spikesroom")

    def test_single_camera_adopted_from_real_latest_jpg(self):
        # End to end against the fake server's real HTTP:
        # _fetch_frame really GETs latest.jpg.
        with FakeFrigateServer(["spikesroom"]) as srv:
            with tempfile.TemporaryDirectory() as tmp:
                worker, _client, ha = make_worker(
                    tmp, frigate_url=srv.base_url)
                panel = RecordingPanel()
                worker.panel = panel
                summary = worker.run_once()
                self.assertTrue(summary["camera_ok"])
                self.assertEqual(
                    panel.updates[-1]["frame_source"], "frigate")
                self.assertEqual(ha.snapshot_calls, [])

    def test_multiple_cameras_not_adopted(self):
        # Frigate-only (v1.9.10): several cameras, no unique
        # match — run_once FAILS (no stream/snapshot
        # fallback) and the status says a pick is required.
        with FakeFrigateServer(["cam_a", "cam_b"]) as srv:
            with tempfile.TemporaryDirectory() as tmp:
                worker, _client, ha = make_worker(
                    tmp, frigate_url=srv.base_url)
                self.assertFalse(worker._frigate_auto)
                self.assertEqual(worker._frigate_camera, "")
                self.assertEqual(
                    worker._frigate_discovered, ["cam_a", "cam_b"])
                self.assertEqual(
                    worker.frigate_status(),
                    "Multiple possible cameras — selection required")
                panel = RecordingPanel()
                worker.panel = panel
                summary = worker.run_once()
                self.assertFalse(summary["camera_ok"])
                self.assertEqual(ha.snapshot_calls, [])
                self.assertFalse(panel.updates[-1]["frigate_auto"])
                self.assertEqual(
                    panel.updates[-1]["frigate_discovered"],
                    ["cam_a", "cam_b"])
                self.assertEqual(
                    panel.updates[-1]["frigate_status"],
                    "Multiple possible cameras — selection required")

    def test_none_answering_changes_nothing(self):
        # Frigate-only (v1.9.10): nothing answering — run_once
        # FAILS (no snapshot fallback) and the worker keeps
        # discovering instead of using another source.
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, ha = make_worker(
                tmp, frigate_auto_detect=no_frigate)
            self.assertFalse(worker._frigate_auto)
            self.assertTrue(worker._frigate_probed)
            self.assertEqual(
                worker.frigate_status(), "Discovering Frigate")
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(ha.snapshot_calls, [])
            self.assertTrue(panel.updates[-1]["frigate_probed"])
            self.assertFalse(panel.updates[-1]["frigate_auto"])
            self.assertEqual(
                panel.updates[-1]["frigate_discovered"], [])
            self.assertEqual(
                panel.updates[-1]["frigate_status"],
                "Discovering Frigate")

    def test_explicit_camera_wins_and_is_never_probed(self):
        def exploding_probe(*args, **kwargs):
            raise AssertionError(
                "explicit frigate_camera must not be probed")

        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, ha = make_worker(
                tmp,
                frigate_url="http://ccab4aaf-frigate:5000",
                frigate_camera="spikesroom",
                frigate_auto_detect=exploding_probe)
            self.assertFalse(worker._frigate_auto)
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
            self.assertFalse(panel.updates[-1]["frigate_auto"])

    def test_lazy_reprobe_adopts_frigate_installed_later(self):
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
                frigate_reprobe_seconds=60.0)
            self.assertEqual(calls["n"], 1)  # startup probe only
            self.assertFalse(worker._frigate_auto)
            # Inside the window: no re-probe, even though a
            # Frigate has now appeared.
            state["cameras"] = ["spikesroom"]
            worker.run_once()
            self.assertEqual(calls["n"], 1)
            self.assertFalse(worker._frigate_auto)
            # Past the window: the next cycle re-probes and
            # adopts — without a restart.
            worker._frigate_last_probe_at = (
                time.monotonic() - 61.0)
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    return_value=JPEG_B):
                panel = RecordingPanel()
                worker.panel = panel
                summary = worker.run_once()
            self.assertEqual(calls["n"], 2)
            self.assertTrue(worker._frigate_auto)
            self.assertEqual(
                worker._frigate_camera, "spikesroom")
            self.assertEqual(
                worker._frigate_url,
                "http://ccab4aaf-frigate-oldcpu:5000")
            self.assertTrue(summary["camera_ok"])
            self.assertEqual(
                panel.updates[-1]["frame_source"], "frigate")

    def test_worker_never_acquires_the_stream(self):
        # Frigate-only (v1.9.10): the worker never acquires
        # the held stream — not before adoption, not after.
        # The stream belongs to the panel's live view only;
        # detection ignores it entirely, even when it holds
        # a fresh frame. (Replaces the old
        # test_adoption_releases_the_held_stream: there is
        # nothing to release, because nothing is acquired.)
        state = {"cameras": []}

        def probe(url=None, timeout=3):
            if state["cameras"]:
                return "http://ccab4aaf-frigate:5000", \
                    list(state["cameras"])
            return None, []

        with tempfile.TemporaryDirectory() as tmp:
            stream = FakeStream(frame=JPEG_A)
            worker, _client, ha = make_worker(
                tmp, stream=stream, frigate_auto_detect=probe,
                frigate_reprobe_seconds=60.0)
            self.assertIs(worker.stream, stream)
            panel = RecordingPanel()
            worker.panel = panel
            # No Frigate yet: the cycle fails, and the stream
            # is still not touched.
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(stream.acquires, 0)
            self.assertEqual(stream.releases, 0)
            self.assertEqual(ha.snapshot_calls, [])
            # Frigate appears; the next cycle past the window
            # adopts it — still without touching the stream.
            state["cameras"] = ["spikesroom"]
            worker._frigate_last_probe_at = time.monotonic() - 61.0
            with mock.patch.object(
                    worker_main, "fetch_latest_jpeg",
                    return_value=JPEG_B):
                summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertEqual(stream.acquires, 0)
            self.assertEqual(stream.releases, 0)
            self.assertEqual(ha.snapshot_calls, [])
            self.assertEqual(
                panel.updates[-1]["frame_source"], "frigate")

    def test_adoption_callback_fires(self):
        adopted = []

        def probe(url=None, timeout=3):
            return "http://ccab4aaf-frigate:5000", ["spikesroom"]

        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, _ha = make_worker(
                tmp, frigate_auto_detect=probe,
                on_frigate_adopted=lambda b, c: adopted.append((b, c)))
            self.assertEqual(
                adopted,
                [("http://ccab4aaf-frigate:5000", "spikesroom")])

    def test_frigate_config_url_without_camera_valid(self):
        cfg = dict(DEFAULTS)
        cfg["frigate_url"] = "http://ccab4aaf-frigate-oldcpu:5000"
        out = validate_config(cfg)
        self.assertEqual(
            out["frigate_url"],
            "http://ccab4aaf-frigate-oldcpu:5000")


class TestFrigateLive(unittest.TestCase):
    def _wait_for(self, predicate, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.02)
        return predicate()

    def test_polls_latest_jpg_while_viewed(self):
        calls = {"n": 0}

        def fetcher(base, camera, timeout=5):
            calls["n"] += 1
            return JPEG_B

        live = FrigateLive(
            "http://ccab4aaf-frigate:5000", "spikesroom",
            poll_seconds=0.05, fetcher=fetcher)
        self.assertEqual(live.source_kind, "frigate")
        self.assertTrue(live.acquire())
        try:
            self.assertTrue(self._wait_for(
                lambda: live.latest()[0] == JPEG_B))
            self.assertTrue(live.ok())
            first_seq = live.latest()[1]
            self.assertGreater(first_seq, 0)
            # Polling keeps going while a viewer watches.
            self.assertTrue(self._wait_for(
                lambda: live.latest()[1] > first_seq))
            self.assertGreater(calls["n"], 1)
        finally:
            live.release()
        stopped_at = calls["n"]
        time.sleep(0.2)
        self.assertEqual(calls["n"], stopped_at)

    def test_failure_marks_failed_then_recovers(self):
        state = {"fail": True}

        def fetcher(base, camera, timeout=5):
            if state["fail"]:
                raise FrigateError("frigate is down")
            return JPEG_B

        live = FrigateLive(
            "http://ccab4aaf-frigate:5000", "spikesroom",
            poll_seconds=0.05, fetcher=fetcher)
        self.assertTrue(live.acquire())
        try:
            self.assertTrue(self._wait_for(lambda: live.failed()))
            self.assertFalse(live.ok())
            state["fail"] = False
            self.assertTrue(self._wait_for(
                lambda: not live.failed() and live.ok()))
            self.assertEqual(live.latest()[0], JPEG_B)
        finally:
            live.release()

    def test_acquire_refuses_inside_failure_cooldown(self):
        def fetcher(base, camera, timeout=5):
            raise FrigateError("frigate is down")

        live = FrigateLive(
            "http://ccab4aaf-frigate:5000", "spikesroom",
            poll_seconds=0.05, retry_after=30.0, fetcher=fetcher)
        self.assertTrue(live.acquire())
        try:
            self.assertTrue(self._wait_for(lambda: live.failed()))
        finally:
            live.release()
        # Still inside the cooldown: a new viewer is refused.
        self.assertFalse(live.acquire())
        self.assertFalse(live.available())

    def test_stop_ends_polling(self):
        calls = {"n": 0}

        def fetcher(base, camera, timeout=5):
            calls["n"] += 1
            return JPEG_B

        live = FrigateLive(
            "http://ccab4aaf-frigate:5000", "spikesroom",
            poll_seconds=0.05, fetcher=fetcher)
        live.acquire()
        self.assertTrue(self._wait_for(lambda: calls["n"] > 0))
        live.stop()
        stopped_at = calls["n"]
        time.sleep(0.2)
        self.assertEqual(calls["n"], stopped_at)
        self.assertEqual(live.viewers(), 0)


class FakeLiveSource:
    """Viewer-gated live source stand-in with counters."""

    def __init__(self, kind):
        self.source_kind = kind
        self.acquires = 0
        self.releases = 0

    def acquire(self):
        self.acquires += 1
        return True

    def release(self):
        self.releases += 1

    def latest(self):
        return JPEG_A, 1

    def ok(self):
        return True

    def failed(self):
        return False

    def available(self):
        return True


class TestPanelFrigate(unittest.TestCase):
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

    def test_status_carries_auto_detect_outcome(self):
        panel = self._panel(
            frigate_auto=True,
            frigate_discovered=["spikesroom"],
            frigate_camera="spikesroom",
            frigate_url="http://ccab4aaf-frigate-oldcpu:5000",
            frigate_probed=True)
        status = panel.status()
        self.assertTrue(status["frigate_auto"])
        self.assertEqual(
            status["frigate_discovered"], ["spikesroom"])
        self.assertEqual(status["frigate_camera"], "spikesroom")
        self.assertEqual(
            status["frigate_url"],
            "http://ccab4aaf-frigate-oldcpu:5000")
        self.assertTrue(status["frigate_probed"])

    def test_report_auto_detected_line(self):
        panel = self._panel(
            frigate_auto=True,
            frigate_discovered=["spikesroom"],
            frigate_camera="spikesroom",
            frigate_url="http://ccab4aaf-frigate-oldcpu:5000",
            frigate_probed=True)
        report = panel.full_report()
        self.assertIn(
            "Frigate: auto-detected camera spikesroom at "
            "http://ccab4aaf-frigate-oldcpu:5000", report)
        self.assertIn("Detection source: Frigate only", report)

    def test_report_multiple_cameras_line_lists_names(self):
        panel = self._panel(
            frigate_auto=False,
            frigate_discovered=["cam_a", "cam_b"],
            frigate_camera="",
            frigate_url="http://ccab4aaf-frigate:5000",
            frigate_probed=True,
            frigate_status="Multiple possible cameras — selection required")
        report = panel.full_report()
        self.assertIn(
            "Frigate: found at http://ccab4aaf-frigate:5000 with "
            "2 cameras (cam_a, cam_b)", report)
        self.assertIn("set frigate_camera to pick one", report)
        self.assertIn(
            "Frigate status: Multiple possible cameras — selection "
            "required", report)

    def test_report_not_found_line(self):
        panel = self._panel(
            frigate_auto=False,
            frigate_discovered=[],
            frigate_camera="",
            frigate_url="",
            frigate_probed=True)
        report = panel.full_report()
        self.assertIn("Frigate: not found", report)
        self.assertIn("Detection source: Frigate only", report)
        self.assertIn("Frigate status: Discovering Frigate", report)

    def test_report_not_checked_yet_before_any_probe(self):
        panel = PanelState(
            "camera.terrarium", "model",
            os.path.join(tempfile.mkdtemp(), "snapshots"))
        report = panel.full_report()
        self.assertIn("Frigate: not checked yet", report)

    def test_report_configured_camera_line(self):
        panel = PanelState(
            "camera.terrarium", "model",
            os.path.join(tempfile.mkdtemp(), "snapshots"),
            settings={"frigate_camera": "spikesroom",
                      "frigate_url": "http://ccab4aaf-frigate:5000"})
        report = panel.full_report()
        self.assertIn(
            "Frigate: using configured camera spikesroom", report)
        self.assertIn("Detection source: Frigate only", report)

    def test_status_live_mode_for_frigate_source(self):
        panel = PanelState(
            "camera.terrarium", "model",
            os.path.join(tempfile.mkdtemp(), "snapshots"))
        source = FakeLiveSource("frigate")
        panel.attach_live(source)
        status = panel.status()
        self.assertEqual(status["live_source"], "frigate")
        self.assertTrue(status["live"])
        self.assertEqual(status["live_mode"], "live")

    def test_acquire_live_source_survives_mid_run_swap(self):
        # A request that acquired source A keeps A even after
        # the panel swaps in source B (Frigate adoption) — and
        # releasing A never touches B. That is what makes the
        # mid-run live-view swap safe: no acquire/release leak
        # across the swap.
        panel = PanelState(
            "camera.terrarium", "model",
            os.path.join(tempfile.mkdtemp(), "snapshots"))
        source_a = FakeLiveSource("ha")
        source_b = FakeLiveSource("frigate")
        panel.attach_live(source_a)
        acquired = panel.acquire_live_source()
        self.assertIs(acquired, source_a)
        self.assertEqual(source_a.acquires, 1)
        panel.attach_live(source_b)
        acquired.release()
        self.assertEqual(source_a.releases, 1)
        self.assertEqual(source_b.releases, 0)
        self.assertEqual(source_b.acquires, 0)
        # New viewers now get the swapped-in source.
        acquired2 = panel.acquire_live_source()
        self.assertIs(acquired2, source_b)
        acquired2.release()
        self.assertEqual(source_b.releases, 1)


class TestMakeLiveSource(unittest.TestCase):
    def test_frigate_source_when_adopted(self):
        source = worker_main.make_live_source(
            {"live_stream_url": ""}, FakeHA(),
            frigate=("http://ccab4aaf-frigate:5000", "spikesroom"))
        self.assertIsInstance(source, FrigateLive)
        self.assertEqual(source.source_kind, "frigate")

    def test_rtsp_override_still_wins_over_frigate(self):
        source = worker_main.make_live_source(
            {"live_stream_url": "rtsp://camera/stream"}, FakeHA(),
            frigate=("http://ccab4aaf-frigate:5000", "spikesroom"))
        self.assertIsInstance(source, LiveView)

    def test_no_frigate_falls_back_to_shared_stream(self):
        stream = FakeStream(frame=JPEG_A)
        source = worker_main.make_live_source(
            {"live_stream_url": ""}, FakeHA(), shared_stream=stream)
        self.assertIs(source, stream)


if __name__ == "__main__":
    unittest.main()
