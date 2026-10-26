"""HTTP-JPEG transient tolerance (v1.12.23, held — not pushed).

A single go2rtc HTTP 500 (owner logs 2026-10-26: 00:17:31,
00:19:58, 00:27:04, each recovered in 2-4s) used to flip the
camera source http_jpeg -> no frame and back on the next good
poll. Now, in http_jpeg mode only and only after a good frame,
1-2 consecutive failed polls are transient: the source stays
http_jpeg, panel/diagnostics status stays Connected, presence
stays as last published, and no source-change log entry is
written. At 3 consecutive failures (offline_threshold, ~6s at
the default 2s scan interval) the gap is declared: source flips
to no frame, status to unavailable, exactly as before. First
good frame after any gap recovers immediately. Frozen logic,
no-fallback rule, and RTSP/HA behaviour are unchanged.

Fakes only — no network, no live camera, no live HA, no broker.
"""
import io
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import main as worker_main  # noqa: E402
from detector import Detection  # noqa: E402
from http_jpeg_source import HttpJpegSource  # noqa: E402
from mqtt_pub import MqttPublisher  # noqa: E402
from uncertain import UncertainFrameCollector  # noqa: E402

GO2RTC_URL = "http://10.0.0.3:1984/api/frame.jpeg?src=spikecam"
BASK = Detection("bearded_dragon", 0.90, 0.60, 0.10, 0.85, 0.40)


def jpeg_of(rgb):
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (64, 48), rgb).save(buf, format="JPEG")
    return buf.getvalue()


JPEG_A = jpeg_of((90, 90, 90))
JPEG_B = jpeg_of((10, 20, 30))


class FakeClient:
    def __init__(self):
        self.published = []

    def username_pw_set(self, *a, **k):
        pass

    def will_set(self, *a, **k):
        pass

    def tls_set(self, **k):
        pass

    def connect(self, *a, **k):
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
        self.snapshot_calls = []
        self.notifications = []

    def notify(self, service, title, message):
        self.notifications.append((service, title, message))

    def fetch_snapshot(self, entity_id):
        self.snapshot_calls.append(entity_id)
        return JPEG_A


class FixedDetector:
    mode = "model"
    class_names = ("bearded_dragon",)
    reuse_on_identical_frame = False

    def __init__(self):
        self.calls = 0

    def detect(self, frame):
        self.calls += 1
        return [BASK]


class RecordingPanel:
    def __init__(self):
        self.updates = []

    def update(self, **kwargs):
        self.updates.append(dict(kwargs))

    def add_event(self, kind, cls, at, snapshot=None):
        pass


def make_worker(tmp, fetcher):
    client = FakeClient()
    pub = MqttPublisher(
        {"host": "core-mosquitto", "port": 1883, "username": "addons",
         "password": "secret", "use_tls": False},
        "camera.terrarium", ["bearded_dragon"], client=client,
        activity_enabled=False)
    pub.connect()
    pub._on_connect(client, None, None, 0)
    client.published.clear()
    collector = UncertainFrameCollector(os.path.join(tmp, "unc"), 10)
    source = HttpJpegSource(GO2RTC_URL, timeout=5.0, fetcher=fetcher)
    cfg = {
        "camera_entity": "camera.terrarium",
        "source_mode": "http_jpeg",
        "snapshot_url": GO2RTC_URL,
        "http_jpeg_scan_interval": 2,
        "http_jpeg_timeout_seconds": 5,
        "http_jpeg_frozen_seconds": 60,
        "confidence_threshold": 0.45,
        "uncertainty_low": 0.20,
        "analysis_width": 640,
        "scan_interval": 10,
        "heartbeat_interval": 60,
        "snapshot_dir": os.path.join(tmp, "snapshots"),
        "frozen_frame_seconds": 600,
        "live_stream_url": "",
        "audio_enabled": False,
        "audio_threshold": 0.08,
    }
    detector = FixedDetector()
    panel = RecordingPanel()
    worker = worker_main.Worker(
        cfg, FakeHA(), detector, pub, collector,
        panel=panel, http_jpeg_source=source)
    return worker, detector, client, panel


def state_payloads(client):
    return [p for t, p, _r in client.published
            if t.endswith("/bearded_dragon/state")]


class TestHttpJpegTransientTolerance(unittest.TestCase):
    def test_single_500_after_good_frame_does_not_flip(self):
        current = [JPEG_A]

        def fetcher(u, t):
            return current[0] and (200, current[0]) or (500, b"")

        with tempfile.TemporaryDirectory() as tmp:
            worker, detector, client, panel = make_worker(tmp, fetcher)
            self.assertTrue(worker.run_once()["camera_ok"])
            self.assertIn("ON", state_payloads(client))
            calls = detector.calls
            # One go2rtc 500, exactly the owner log pattern.
            current[0] = None
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])  # no frame this cycle
            self.assertEqual(detector.calls, calls)  # no inference
            self.assertEqual(worker._consec_failures, 1)
            self.assertEqual(worker._last_source, "http_jpeg")
            self.assertNotIn("no frame",
                             [e["to"] for e in worker._source_history])
            self.assertEqual(worker.camera_status(),
                             "Connected — receiving frames")
            self.assertTrue(worker._last_fetch_ok)
            self.assertTrue(panel.updates[-1]["camera_ok"])
            self.assertNotIn("OFF", state_payloads(client))
            self.assertEqual(worker.ha.snapshot_calls, [])  # no fallback

    def test_two_500s_still_transient_third_declares_unavailable(self):
        current = [JPEG_A]

        def fetcher(u, t):
            return (200, current[0]) if current[0] else (500, b"")

        with tempfile.TemporaryDirectory() as tmp:
            worker, detector, client, panel = make_worker(tmp, fetcher)
            self.assertTrue(worker.run_once()["camera_ok"])
            current[0] = None
            worker.run_once()  # 1st failure
            worker.run_once()  # 2nd failure: still transient
            self.assertEqual(worker._consec_failures, 2)
            self.assertEqual(worker._last_source, "http_jpeg")
            self.assertEqual(worker.camera_status(),
                             "Connected — receiving frames")
            self.assertTrue(panel.updates[-1]["camera_ok"])
            worker.run_once()  # 3rd failure: declared
            self.assertEqual(worker._consec_failures, 3)
            self.assertEqual(worker._last_source, "no frame")
            self.assertIn("no frame",
                          [e["to"] for e in worker._source_history])
            self.assertEqual(worker.camera_status(),
                             "HTTP-JPEG source unavailable — retrying")
            self.assertFalse(worker._last_fetch_ok)
            self.assertFalse(panel.updates[-1]["camera_ok"])
            self.assertEqual(worker.ha.snapshot_calls, [])  # still no fallback
            self.assertNotIn("OFF", state_payloads(client))

    def test_recovery_on_first_good_frame_after_transient_and_after_declared(self):
        current = [JPEG_A]

        def fetcher(u, t):
            return (200, current[0]) if current[0] else (500, b"")

        with tempfile.TemporaryDirectory() as tmp:
            worker, _d, _c, panel = make_worker(tmp, fetcher)
            self.assertTrue(worker.run_once()["camera_ok"])
            current[0] = None
            worker.run_once()  # transient gap
            current[0] = JPEG_B
            self.assertTrue(worker.run_once()["camera_ok"])
            self.assertEqual(worker._consec_failures, 0)
            self.assertEqual(worker._last_source, "http_jpeg")
            self.assertEqual(worker.camera_status(),
                             "Connected — receiving frames")
            # Now a declared gap, then recovery.
            current[0] = None
            worker.run_once()
            worker.run_once()
            worker.run_once()
            self.assertEqual(worker._last_source, "no frame")
            current[0] = JPEG_A
            self.assertTrue(worker.run_once()["camera_ok"])
            self.assertEqual(worker._last_source, "http_jpeg")
            self.assertEqual(worker._consec_failures, 0)

    def test_first_ever_failure_is_not_transient(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, _d, _c, panel = make_worker(
                tmp, lambda u, t: (500, b""))
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(worker._last_source, "no frame")
            self.assertFalse(panel.updates[-1]["camera_ok"])

    def test_transient_helper_is_http_jpeg_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, _d, _c, _p = make_worker(
                tmp, lambda u, t: (200, JPEG_A))
            worker._had_frame = True
            worker._consec_failures = 1
            self.assertTrue(worker._http_jpeg_transient_failure())
            worker.source_mode = "direct_rtsp"
            self.assertFalse(worker._http_jpeg_transient_failure())
            worker.source_mode = "http_jpeg"
            worker._consec_failures = 3
            self.assertFalse(worker._http_jpeg_transient_failure())
            worker._consec_failures = 1
            worker._had_frame = False
            self.assertFalse(worker._http_jpeg_transient_failure())


if __name__ == "__main__":
    unittest.main()
