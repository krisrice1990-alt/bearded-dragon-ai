"""Near-live worker publishing: on change + heartbeat, never per-scan spam.

The worker scans every few seconds; these tests pin the rule that MQTT
state is republished only when presence (or last_seen) actually changes,
plus a periodic heartbeat refresh — with stubbed HA, detector and MQTT.
"""
import io
import os
import sys
import tempfile
import time as real_time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import main as worker_main
from detector import Detection
from mqtt_pub import MqttPublisher
from uncertain import UncertainFrameCollector

SETTINGS = {
    "host": "core-mosquitto",
    "port": 1883,
    "username": "addons",
    "password": "secret",
    "use_tls": False,
}

CFG = {
    "camera_entity": "camera.terrarium",
    "confidence_threshold": 0.45,
    "uncertainty_low": 0.20,
    "analysis_width": 640,
    "scan_interval": 3,
    "heartbeat_interval": 60,
}

_JPEG = None


def synthetic_jpeg() -> bytes:
    global _JPEG
    if _JPEG is None:
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (64, 48), (90, 90, 90)).save(buf, format="JPEG")
        _JPEG = buf.getvalue()
    return _JPEG


class FakeHA:
    """Home Assistant stand-in: notify only (RTSP-only)."""

    def notify(self, service, title, message):
        pass


class FakeRtspSource:
    """RtspSource stand-in: always delivers the synthetic JPEG."""

    source_kind = "rtsp"

    def __init__(self):
        self.frame = synthetic_jpeg()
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


class FakeTimeModule:
    """Drop-in for the `time` module with a controllable monotonic()."""

    def __init__(self):
        self.mono = 1_000.0

    def monotonic(self):
        return self.mono

    def __getattr__(self, name):
        return getattr(real_time, name)


class MutableDetector:
    mode = "model"
    class_names = ("bearded_dragon", "heating_lamp")

    def __init__(self):
        self.detections = [Detection("bearded_dragon", 0.90, 0.6, 0.3, 0.85, 0.6)]

    def detect(self, frame):
        return list(self.detections)


def state_publishes(client, cls):
    topic = f"animal_detector/camera_terrarium/{cls}/state"
    return [p for t, p, _ in client.published if t == topic]


class TestPublishOnChange(unittest.TestCase):
    def make_worker(self, tmp):
        client = FakeClient()
        pub = MqttPublisher(
            SETTINGS,
            "camera.terrarium",
            ["bearded_dragon", "heating_lamp"],
            client=client,
        )
        pub.connect()
        pub._on_connect(client, None, None, 0)
        collector = UncertainFrameCollector(os.path.join(tmp, "uncertain"), 10)
        det = MutableDetector()
        cfg = dict(
            CFG,
            snapshot_dir=os.path.join(tmp, "snapshots"),
            live_stream_url="rtsp://testcam:secretpass@192.0.2.42:554/stream2",
            audio_enabled=False,
            audio_threshold=0.08)
        # RTSP only (v1.11.0): frames come from the shared
        # RTSP source (FakeRtspSource).
        worker = worker_main.Worker(
            cfg, FakeHA(), det, pub, collector,
            rtsp_source=FakeRtspSource())
        client.published.clear()  # ignore discovery/availability traffic
        return worker, client, det

    def test_first_cycle_publishes_then_unchanged_cycles_are_quiet(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, client, _ = self.make_worker(tmp)
            worker.run_once()
            self.assertEqual(len(state_publishes(client, "bearded_dragon")), 1)
            self.assertEqual(len(state_publishes(client, "heating_lamp")), 0)  # v1.12.27 dragon-only: lamp never published
            worker.run_once()
            worker.run_once()
            # Nothing changed -> nothing republished.
            self.assertEqual(len(state_publishes(client, "bearded_dragon")), 1)
            self.assertEqual(len(state_publishes(client, "heating_lamp")), 0)  # v1.12.27 dragon-only

    def test_change_is_published_immediately(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, client, det = self.make_worker(tmp)
            fake_time = FakeTimeModule()
            with mock.patch.object(worker_main, "time", fake_time):
                worker.run_once()
                det.detections = []  # dragon leaves the frame
                # The absence counts as a change once it outlasts
                # the presence hold (15 s of missed scans); the
                # change then publishes on that very cycle, not
                # at the next heartbeat.
                fake_time.mono += 16
                worker.run_once()
            pubs = state_publishes(client, "bearded_dragon")
            self.assertEqual(len(pubs), 2)
            self.assertEqual(pubs[-1], "OFF")
            # The unchanged class stayed quiet.
            self.assertEqual(len(state_publishes(client, "heating_lamp")), 0)  # v1.12.27 dragon-only

    def test_snapshot_saved_on_presence_change_only(self):
        import glob

        with tempfile.TemporaryDirectory() as tmp:
            worker, client, det = self.make_worker(tmp)
            snap_dir = worker.snapshot_dir
            fake_time = FakeTimeModule()
            with mock.patch.object(worker_main, "time", fake_time):
                worker.run_once()  # baseline state — not an event
                self.assertEqual(
                    glob.glob(os.path.join(snap_dir, "*.jpg")), [])
                det.detections = []  # dragon leaves -> change event
                # A brief miss is held, not an event; the change
                # (and its snapshot) lands once the absence
                # outlasts the presence hold.
                fake_time.mono += 16
                summary = worker.run_once()
                saved = glob.glob(os.path.join(snap_dir, "*.jpg"))
                self.assertEqual(len(saved), 1)
                self.assertIn("bearded_dragon", os.path.basename(saved[0]))
                self.assertEqual(summary["snapshot_saved"], saved[0])
                worker.run_once()  # no change -> no new snapshot
                self.assertEqual(
                    len(glob.glob(os.path.join(snap_dir, "*.jpg"))), 1)

    def test_snapshot_disabled_by_option(self):
        import glob

        with tempfile.TemporaryDirectory() as tmp:
            worker, client, det = self.make_worker(tmp)
            worker.snapshot_on_event = False
            worker.run_once()
            det.detections = []
            worker.run_once()
            self.assertEqual(
                glob.glob(os.path.join(worker.snapshot_dir, "*.jpg")), []
            )

    def test_heartbeat_republishes_unchanged_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, client, _ = self.make_worker(tmp)
            worker.run_once()
            worker.heartbeat = 0  # heartbeat always due
            worker.run_once()
            self.assertEqual(len(state_publishes(client, "bearded_dragon")), 2)
            self.assertEqual(len(state_publishes(client, "heating_lamp")), 0)  # v1.12.27 dragon-only


if __name__ == "__main__":
    unittest.main()
