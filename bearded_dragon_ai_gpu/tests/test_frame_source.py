"""Frame sources (v1.11.0): the RTSP stream is the ONLY
detection source.

The owner's Tapo C200 allows only 2 concurrent streams. One
shared ffmpeg session (app/rtsp_source.py) opens the camera's
RTSP stream URL once and demuxes it into detection frames,
the panel live view, and the audio — the camera pays one
stream slot. There is no Home Assistant MJPEG stream, no
camera_proxy snapshot, and no silent fallback: when the RTSP
stream fails, the cycle counts as a camera failure and the
panel says so — it never silently shows another camera's
picture as Spike, and never pretends a frame was processed.

While the stream keeps failing, the cycle backs off with
bounded exponential backoff (10s -> 20s -> 40s, capped at
60s) instead of hammering a stream that is refusing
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
    """Home Assistant stand-in: notify only (RTSP-only)."""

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
    if rtsp_source is None and str(cfg.get("live_stream_url", "")).strip():
        rtsp_source = FakeRtspSource(frame=None)
    worker = worker_main.Worker(
        cfg, ha, FixedDetector(), pub, collector,
        rtsp_source=rtsp_source)
    client.published.clear()
    return worker, client, ha


class TestRtspOnly(unittest.TestCase):
    """One RTSP stream — no other source, ever."""

    def test_rtsp_frame_used(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = FakeRtspSource(frame=JPEG_A)
            worker, _client, _ha = make_worker(
                tmp, rtsp_source=source)
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertEqual(panel.updates[-1]["frame_source"], "rtsp")
            self.assertEqual(
                panel.updates[-1]["camera_status"],
                "Connected — receiving frames")

    def test_dead_source_is_a_failure_not_a_fake_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = FakeRtspSource(frame=None)
            worker, _client, _ha = make_worker(
                tmp, rtsp_source=source)
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(summary["present"], {})
            self.assertIn("RTSP",
                          panel.updates[-1]["camera_error"])
            self.assertNotIn("Frigate",
                             panel.updates[-1]["camera_error"])
            self.assertEqual(
                panel.updates[-1]["camera_status"],
                "RTSP stream unavailable — retrying")

    def test_no_source_is_still_rtsp_only(self):
        # A blank URL means no source at all — detection
        # waits, and there is no Home Assistant path to
        # fall back to (the fake has no snapshot method).
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, ha = make_worker(
                tmp, rtsp_source=None, live_stream_url="")
            self.assertFalse(hasattr(ha, "fetch_snapshot"))
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertIn("no live stream URL",
                          panel.updates[-1]["camera_error"])


class TestBackoff(unittest.TestCase):
    def test_cycle_interval_grows_while_failing_and_resets(self):
        # Bounded exponential backoff: 10s, then doubling
        # every 3 consecutive failures (20s, 40s), capped
        # at 60s. Failures are RTSP fetch failures now.
        with tempfile.TemporaryDirectory() as tmp:
            source = FakeRtspSource(frame=None)
            worker, _client, _ha = make_worker(
                tmp, rtsp_source=source)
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
            source.frame = JPEG_A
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
                frame_source="rtsp",
                frame_entity="camera.terrarium")
            status = panel.status()
            self.assertEqual(status["frame_source"], "rtsp")
            self.assertEqual(status["frame_entity"], "camera.terrarium")
            self.assertEqual(status["detection_source"],
                             "RTSP stream (live stream URL)")
            report = panel.full_report()
            self.assertIn(
                "Frame source: rtsp (camera.terrarium)", report)
            self.assertIn(
                "Detection source: RTSP stream (live stream URL)",
                report)
            self.assertNotIn("Frigate", report)


if __name__ == "__main__":
    unittest.main()
