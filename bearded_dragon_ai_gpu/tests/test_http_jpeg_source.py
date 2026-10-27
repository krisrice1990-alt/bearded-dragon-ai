"""HTTP-JPEG camera source: poll go2rtc frame.jpeg, no RTSP reader.

Covers the feature request exactly, on fakes only — no network,
no live camera, no live Home Assistant, no broker:
successful fetch, 2s cadence, timeout, non-200, invalid JPEG,
frozen repeated JPEG, recovery, exact URL display,
credential-safe log output, and no cross-source fallback.
"""
import io
import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import main as worker_main  # noqa: E402
from config import (  # noqa: E402
    DEFAULTS, SOURCE_MODES, ConfigError, load_config, validate_config)
from detector import Detection  # noqa: E402
from http_jpeg_source import (  # noqa: E402
    DEFAULT_SNAPSHOT_URL, HttpJpegError, HttpJpegSource,
    is_http_jpeg_url, is_valid_jpeg, redact_url_credentials)
from mqtt_pub import MqttPublisher  # noqa: E402
from selfconfig import OPTION_KINDS, settings_fields  # noqa: E402
from uncertain import UncertainFrameCollector  # noqa: E402
from webui import PanelState  # noqa: E402

GO2RTC_URL = "http://192.0.2.3:1984/api/frame.jpeg?src=testcam"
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


def make_worker(tmp, fetcher, clock=None, **over):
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
    source = HttpJpegSource(GO2RTC_URL, timeout=5.0,
                            fetcher=fetcher, clock=clock)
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
    cfg.update(over)
    detector = FixedDetector()
    worker = worker_main.Worker(
        cfg, FakeHA(), detector, pub, collector,
        panel=RecordingPanel(), http_jpeg_source=source)
    return worker, detector, client


def load_with(options):
    with tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False) as fh:
        json.dump(options, fh)
        path = fh.name
    try:
        return load_config(path)
    finally:
        os.unlink(path)


class TestHttpJpegSourceUnit(unittest.TestCase):
    def test_default_snapshot_url_is_blank(self):
        # v1.12.55 (owner's public-defaults rule): no camera
        # address ships with the add-on. GO2RTC_URL above stays
        # only as a fake fetcher fixture in this file.
        self.assertEqual(DEFAULT_SNAPSHOT_URL, "")
        self.assertEqual(DEFAULTS["snapshot_url"], "")

    def test_is_http_jpeg_url(self):
        self.assertTrue(is_http_jpeg_url(GO2RTC_URL))
        self.assertTrue(is_http_jpeg_url("https://example.test/x.jpg"))
        self.assertFalse(is_http_jpeg_url("rtsp://192.0.2.3/stream"))
        self.assertFalse(is_http_jpeg_url(""))
        self.assertFalse(is_http_jpeg_url(None))

    def test_valid_jpeg_gate(self):
        self.assertTrue(is_valid_jpeg(JPEG_A))
        self.assertFalse(is_valid_jpeg(b"not a jpeg"))
        self.assertFalse(is_valid_jpeg(b"\xff\xd8\xff truncated"))
        self.assertFalse(is_valid_jpeg(b""))

    def test_successful_fetch_one_request(self):
        calls = []

        def fetcher(url, timeout):
            calls.append((url, timeout))
            return 200, JPEG_A

        src = HttpJpegSource(GO2RTC_URL, fetcher=fetcher)
        self.assertEqual(src.fetch(), JPEG_A)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], GO2RTC_URL)
        self.assertIsNotNone(src.last_success_at)
        self.assertIsNone(src.last_error)

    def test_timeout_raises_and_redacts_nothing_for_ordinary(self):
        def fetcher(url, timeout):
            raise TimeoutError("timed out")

        src = HttpJpegSource(GO2RTC_URL, fetcher=fetcher)
        with self.assertRaises(HttpJpegError) as ctx:
            src.fetch()
        self.assertIn(GO2RTC_URL, str(ctx.exception))
        self.assertIsNotNone(src.last_error)

    def test_non200_and_invalid_jpeg(self):
        src = HttpJpegSource(GO2RTC_URL,
                             fetcher=lambda u, t: (500, b""))
        with self.assertRaises(HttpJpegError) as ctx:
            src.fetch()
        self.assertIn("HTTP 500", str(ctx.exception))
        src = HttpJpegSource(GO2RTC_URL,
                             fetcher=lambda u, t: (200, b"not jpeg"))
        with self.assertRaises(HttpJpegError):
            src.fetch()

    def test_credential_safe_log_output_only_when_credentials(self):
        ordinary = redact_url_credentials(GO2RTC_URL)
        self.assertEqual(ordinary, GO2RTC_URL)
        cred = "http://user:pass123@192.0.2.3:1984/api/frame.jpeg?src=x"
        redacted = redact_url_credentials(cred)
        self.assertNotIn("pass123", redacted)
        self.assertNotIn("user:pass123", redacted)
        self.assertIn("192.0.2.3:1984", redacted)
        self.assertIn("src=x", redacted)

        def fetcher(url, timeout):
            raise TimeoutError("boom")

        src = HttpJpegSource(cred, fetcher=fetcher)
        with self.assertRaises(HttpJpegError) as ctx:
            src.fetch()
        self.assertNotIn("pass123", str(ctx.exception))
        self.assertIn("***@", str(ctx.exception))


class TestHttpJpegWorker(unittest.TestCase):
    def test_success_and_two_second_cadence_not_ten(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, detector, _c = make_worker(
                tmp, lambda u, t: (200, JPEG_A))
            self.assertEqual(worker.cycle_interval(), 2.0)
            summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertEqual(detector.calls, 1)
            self.assertEqual(worker._last_frame_source, "http_jpeg")
            self.assertIsNone(worker.rtsp_source)
            self.assertIsNone(worker.ha_stream)

    def test_timeout_non200_invalid_no_false_absence(self):
        for fetcher in (
                lambda u, t: (_ for _ in ()).throw(TimeoutError("t")),
                lambda u, t: (404, b""),
                lambda u, t: (200, b"garbage")):
            with tempfile.TemporaryDirectory() as tmp:
                worker, detector, client = make_worker(tmp, fetcher)
                summary = worker.run_once()
                self.assertFalse(summary["camera_ok"])
                self.assertEqual(detector.calls, 0)
                self.assertEqual(summary["present"], {})
                self.assertEqual(client.published, [])
                self.assertIsNone(worker.rtsp_source)
                # No cross-source fallback: HA snapshot never called.
                self.assertEqual(worker.ha.snapshot_calls, [])

    def test_frozen_repeated_jpeg_then_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            current = [JPEG_A]

            def fetcher(u, t):
                return 200, current[0]

            worker, detector, _c = make_worker(tmp, fetcher)
            self.assertTrue(worker.run_once()["camera_ok"])
            calls_after_first = detector.calls
            # Second identical frame: still fresh (streak just started).
            self.assertTrue(worker.run_once()["camera_ok"])
            # Age the streak past the 60s http_jpeg threshold.
            worker._frame_streak_start = time.monotonic() - 61
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertTrue(worker._stale)
            self.assertIn("frozen", worker._last_camera_error.lower())
            self.assertEqual(detector.calls, calls_after_first + 1)
            # Recovery: a changed image clears stale at once.
            current[0] = JPEG_B
            summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertFalse(worker._stale)

    def test_exact_url_display_and_no_masking(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, _d, _c = make_worker(
                tmp, lambda u, t: (200, JPEG_A))
            self.assertEqual(
                worker.source_label(), f"HTTP-JPEG {GO2RTC_URL}")
            self.assertEqual(
                PanelState._detection_source_text({
                    "source_mode": "http_jpeg",
                    "snapshot_url": GO2RTC_URL}),
                f"HTTP-JPEG {GO2RTC_URL}")
            lines = PanelState._camera_status_lines({
                "source_mode": "http_jpeg",
                "camera_status": "Connected — receiving frames",
                "detection_source": worker.source_label(),
                "snapshot_url": GO2RTC_URL,
                "http_jpeg_last_success_at": "2026-10-25T22:00:00",
                "http_jpeg_frame_age_s": 1.5,
                "http_jpeg_frozen": False,
                "http_jpeg_error": None,
                "stale": False,
            })
            joined = "\n".join(lines)
            self.assertIn(f"HTTP-JPEG URL: {GO2RTC_URL}", joined)
            self.assertIn("HTTP-JPEG last frame: 2026-10-25T22:00:00", joined)
            self.assertIn("HTTP-JPEG frame age: 1.5s", joined)
            self.assertIn("HTTP-JPEG frozen: no", joined)
            self.assertIn("Stream slots: none", joined)

    def test_no_cross_source_fallback_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, _d, _c = make_worker(
                tmp, lambda u, t: (500, b""))
            worker.run_once()
            self.assertEqual(worker.source_mode, "http_jpeg")
            self.assertIsNone(worker.rtsp_source)
            self.assertIsNone(worker.ha_stream)
            self.assertEqual(worker.ha.snapshot_calls, [])


class TestHttpJpegConfig(unittest.TestCase):
    def test_source_modes_and_fields(self):
        self.assertIn("http_jpeg", SOURCE_MODES)
        self.assertEqual(OPTION_KINDS["snapshot_url"], "str")
        self.assertEqual(OPTION_KINDS["http_jpeg_scan_interval"], "int")
        by_key = {f["key"]: f for f in settings_fields()}
        self.assertEqual(by_key["source_mode"]["choices"],
                         list(SOURCE_MODES))

    def test_config_accepts_http_jpeg_with_explicit_url(self):
        cfg = load_with({"source_mode": "http_jpeg",
                         "snapshot_url": GO2RTC_URL})
        self.assertEqual(cfg["source_mode"], "http_jpeg")
        self.assertEqual(cfg["snapshot_url"], GO2RTC_URL)
        self.assertEqual(cfg["http_jpeg_scan_interval"], 2)

    def test_config_http_jpeg_with_no_url_at_all_is_refused(self):
        # v1.12.55: the shipped default is blank, so selecting
        # http_jpeg without pasting a URL must refuse plainly
        # (ConfigError) — never fall back to another source or
        # to some built-in camera address, and never crash.
        with self.assertRaises(ConfigError):
            load_with({"source_mode": "http_jpeg"})

    def test_config_rejects_bad_or_missing_url(self):
        with self.assertRaises(ConfigError):
            load_with({"source_mode": "http_jpeg",
                       "snapshot_url": "rtsp://192.0.2.3/stream"})
        with self.assertRaises(ConfigError):
            load_with({"source_mode": "http_jpeg", "snapshot_url": ""})
        with self.assertRaises(ConfigError):
            validate_config({
                **dict(DEFAULTS), "source_mode": "http_jpeg",
                "snapshot_url": "ftp://example.test/x.jpg"})


if __name__ == "__main__":
    unittest.main()
