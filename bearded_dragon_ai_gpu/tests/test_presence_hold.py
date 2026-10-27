"""Presence hold: a brief detection miss must not flicker the
published presence state (MQTT binary_sensor, panel tiles, events).

Spec: ~/workspace/presence-flicker/SPEC.md (Option B). Presence
publishes ON instantly on a hit; "absent" waits until the animal
has not been seen for presence_hold_seconds (internal tuning,
default 15, 0 = the old immediate behaviour).

Worker-level tests in the fakes style of test_camera_health.py:
stubbed HA/detector/RTSP source, real MqttPublisher on a fake
paho client, real ActivityTracker on a temp database, and a fake
time module so the hold is exercised in simulated seconds.
"""
import io
import json
import os
import sys
import tempfile
import time as real_time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import main as worker_main
from activity import ActivityTracker
from config import ConfigError, load_config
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

DRAGON = Detection("bearded_dragon", 0.90, 0.60, 0.10, 0.85, 0.40)
HEDGEHOG = Detection("hedgehog", 0.88, 0.10, 0.10, 0.30, 0.35)


def jpeg_of(rgb) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (64, 48), rgb).save(buf, format="JPEG")
    return buf.getvalue()


JPEG_A = jpeg_of((90, 90, 90))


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

    def get_state(self, entity_id):
        return {"state": "31.5", "attributes": {}}

    def notify(self, service, title, message):
        self.notifications.append((service, title, message))


class FakeRtspSource:
    source_kind = "rtsp"

    def __init__(self, frame=None):
        self.frame = frame if frame is not None else JPEG_A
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


class ScriptedDetector:
    """detect() returns whatever the test staged in .dets."""

    mode = "model"

    def __init__(self, class_names=("bearded_dragon",)):
        self.class_names = tuple(class_names)
        self.dets = {}

    def detect(self, frame):
        out = []
        for label in self.class_names:
            out.extend(self.dets.get(label, []))
        return out


class FakeTimeModule:
    """Drop-in for the `time` module with a controllable monotonic()."""

    def __init__(self):
        self.mono = 1_000.0

    def monotonic(self):
        return self.mono

    def __getattr__(self, name):
        return getattr(real_time, name)


class RecordingPanel:
    def __init__(self):
        self.updates = []
        self.events = []

    def update(self, **kwargs):
        self.updates.append(dict(kwargs))

    def add_event(self, kind, cls, at, snapshot=None):
        self.events.append((kind, cls, at, snapshot))


def worker_config(tmp, **overrides):
    cfg = {
        "camera_entity": "camera.terrarium",
        "confidence_threshold": 0.45,
        "uncertainty_low": 0.20,
        "analysis_width": 640,
        "scan_interval": 10,
        "heartbeat_interval": 60,
        "snapshot_dir": os.path.join(tmp, "snapshots"),
        "export_dir": os.path.join(tmp, "exports"),
        "backup_dir": os.path.join(tmp, "backups"),
        "basking_zone": [0.55, 0.05, 0.95, 0.45],
        "hide_zone": [0.02, 0.55, 0.30, 0.95],
        "basking_settle_seconds": 0,
        "hide_timeout_minutes": 30,
        "moving_motion_threshold": 0.02,
        "activity_gap_seconds": 300,
        "frozen_frame_seconds": 600,
        "live_stream_url":
            "rtsp://testcam:secretpass@192.0.2.42:554/stream2",
        "audio_enabled": False,
        "audio_threshold": 0.08,
    }
    cfg.update(overrides)
    return cfg


def transitions(client, pub, cls):
    """The class's published state payloads, consecutive
    duplicates collapsed — the sequence HA actually sees."""
    seq = [p for t, p, _ in client.published
           if t == pub.state_topic(cls)]
    out = []
    for p in seq:
        if not out or out[-1] != p:
            out.append(p)
    return out


class PresenceHoldCase(unittest.TestCase):
    def make_worker(self, tmp, classes=("bearded_dragon",), **cfg_over):
        client = FakeClient()
        pub = MqttPublisher(
            SETTINGS, "camera.terrarium", list(classes),
            client=client, activity_enabled=True)
        pub.connect()
        pub._on_connect(client, None, None, 0)
        collector = UncertainFrameCollector(os.path.join(tmp, "unc"), 10)
        tracker = ActivityTracker(
            worker_config(tmp), db_path=os.path.join(tmp, "activity.db"))
        self.addCleanup(tracker.close)
        det = ScriptedDetector(classes)
        worker = worker_main.Worker(
            worker_config(tmp, **cfg_over), FakeHA(), det, pub,
            collector, tracker=tracker, rtsp_source=FakeRtspSource())
        panel = RecordingPanel()
        worker.panel = panel
        client.published.clear()
        return worker, client, pub, det, panel, FakeTimeModule()

    def cycle(self, worker, fake_time, advance=2.0):
        fake_time.mono += advance
        with mock.patch.object(worker_main, "time", fake_time):
            return worker.run_once()

    def event_kinds(self, panel):
        return [(kind, cls) for kind, cls, _at, _snap in panel.events]


class TestPresenceHold(PresenceHoldCase):
    def test_brief_miss_never_publishes_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, client, pub, det, panel, ft = self.make_worker(tmp)
            seen = []
            det.dets = {"bearded_dragon": [DRAGON]}
            seen.append(self.cycle(worker, ft, 0)["present"]["bearded_dragon"])
            det.dets = {}
            seen.append(self.cycle(worker, ft)["present"]["bearded_dragon"])
            det.dets = {"bearded_dragon": [DRAGON]}
            seen.append(self.cycle(worker, ft)["present"]["bearded_dragon"])
            det.dets = {}
            seen.append(self.cycle(worker, ft)["present"]["bearded_dragon"])
            det.dets = {"bearded_dragon": [DRAGON]}
            seen.append(self.cycle(worker, ft)["present"]["bearded_dragon"])
            self.assertEqual(seen, [True] * 5)
            self.assertEqual(
                transitions(client, pub, "bearded_dragon"), ["ON"])
            self.assertEqual(self.event_kinds(panel), [])

    def test_sustained_absence_publishes_off_once_after_hold(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, client, pub, det, panel, ft = self.make_worker(tmp)
            det.dets = {"bearded_dragon": [DRAGON]}
            seen = [self.cycle(worker, ft, 0)["present"]["bearded_dragon"]]
            det.dets = {}
            # Misses at ages 2..14 s: still held, still "present".
            for _ in range(7):
                seen.append(
                    self.cycle(worker, ft)["present"]["bearded_dragon"])
            self.assertEqual(
                transitions(client, pub, "bearded_dragon"), ["ON"])
            # Age 16 s >= the 15 s hold: exactly one OFF.
            seen.append(self.cycle(worker, ft)["present"]["bearded_dragon"])
            # Further misses publish nothing new.
            seen.append(self.cycle(worker, ft)["present"]["bearded_dragon"])
            self.assertEqual(seen, [True] * 8 + [False, False])
            self.assertEqual(
                transitions(client, pub, "bearded_dragon"), ["ON", "OFF"])
            self.assertEqual(self.event_kinds(panel),
                             [("disappeared", "bearded_dragon")])

    def test_hold_zero_restores_immediate_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, client, pub, det, panel, ft = self.make_worker(
                tmp, presence_hold_seconds=0)
            det.dets = {"bearded_dragon": [DRAGON]}
            first = self.cycle(worker, ft, 0)["present"]["bearded_dragon"]
            det.dets = {}
            second = self.cycle(worker, ft)["present"]["bearded_dragon"]
            self.assertEqual([first, second], [True, False])
            self.assertEqual(
                transitions(client, pub, "bearded_dragon"), ["ON", "OFF"])

    def test_cold_start_miss_publishes_initial_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, client, pub, det, panel, ft = self.make_worker(tmp)
            det.dets = {}
            first = self.cycle(worker, ft, 0)["present"]["bearded_dragon"]
            det.dets = {"bearded_dragon": [DRAGON]}
            second = self.cycle(worker, ft)["present"]["bearded_dragon"]
            self.assertEqual([first, second], [False, True])
            self.assertEqual(
                transitions(client, pub, "bearded_dragon"), ["OFF", "ON"])

    def test_camera_failure_mid_hold_publishes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, client, pub, det, panel, ft = self.make_worker(tmp)
            det.dets = {"bearded_dragon": [DRAGON]}
            self.cycle(worker, ft, 0)
            det.dets = {}
            held = self.cycle(worker, ft)["present"]["bearded_dragon"]
            self.assertTrue(held)
            self.assertEqual(
                transitions(client, pub, "bearded_dragon"), ["ON"])
            # Camera dies mid-hold: those cycles publish nothing,
            # whatever the clock does.
            worker.rtsp_source.frame = None
            out = self.cycle(worker, ft)
            self.assertFalse(out["camera_ok"])
            self.cycle(worker, ft, 26.0)
            self.assertEqual(
                transitions(client, pub, "bearded_dragon"), ["ON"])
            self.assertEqual(self.event_kinds(panel), [])
            # Frames return, still no dragon, and the last sighting
            # is far past the hold: exactly one OFF now.
            worker.rtsp_source.frame = JPEG_A
            gone = self.cycle(worker, ft)["present"]["bearded_dragon"]
            self.assertFalse(gone)
            self.assertEqual(
                transitions(client, pub, "bearded_dragon"), ["ON", "OFF"])
            self.assertEqual(self.event_kinds(panel),
                             [("disappeared", "bearded_dragon")])

    def test_heartbeat_during_hold_keeps_original_last_seen(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, client, pub, det, panel, ft = self.make_worker(
                tmp, presence_hold_seconds=120)
            det.dets = {"bearded_dragon": [DRAGON]}
            self.cycle(worker, ft, 0)
            det.dets = {}
            # 30 missed cycles x 2 s: the 60 s heartbeat lands while
            # the 120 s hold is still holding.
            for _ in range(30):
                summary = self.cycle(worker, ft)
            self.assertTrue(summary["present"]["bearded_dragon"])
            self.assertEqual(
                transitions(client, pub, "bearded_dragon"), ["ON"])
            on_publishes = [p for t, p, _ in client.published
                            if t == pub.state_topic("bearded_dragon")
                            and p == "ON"]
            self.assertGreaterEqual(len(on_publishes), 2)
            seen_payloads = {p for t, p, _ in client.published
                             if t == pub.last_seen_topic("bearded_dragon")}
            self.assertEqual(len(seen_payloads), 1)
            self.assertEqual(self.event_kinds(panel), [])

    def test_two_classes_hold_independently(self):
        with tempfile.TemporaryDirectory() as tmp:
            classes = ("bearded_dragon", "hedgehog")
            worker, client, pub, det, panel, ft = self.make_worker(
                tmp, classes=classes)
            det.dets = {"bearded_dragon": [DRAGON]}
            first = self.cycle(worker, ft, 0)["present"]
            self.assertEqual(first,
                             {"bearded_dragon": True, "hedgehog": False})
            det.dets = {"hedgehog": [HEDGEHOG]}
            for _ in range(7):
                mid = self.cycle(worker, ft)["present"]
            # Dragon held through ages 2..14 s; hedgehog present
            # from its first hit, instantly.
            self.assertEqual(mid,
                             {"bearded_dragon": True, "hedgehog": True})
            last = self.cycle(worker, ft)["present"]
            self.assertEqual(last,
                             {"bearded_dragon": False, "hedgehog": True})
            self.assertEqual(
                transitions(client, pub, "bearded_dragon"), ["ON", "OFF"])
            self.assertEqual(
                transitions(client, pub, "hedgehog"), ["OFF", "ON"])


class TestPresenceHoldConfig(unittest.TestCase):
    def load(self, tmp, options):
        path = os.path.join(tmp, "options.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(options, fh)
        return load_config(path)

    def test_default_is_15(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config("/nonexistent/options.json")
            self.assertEqual(cfg["presence_hold_seconds"], 15)

    def test_bounds_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(
                self.load(tmp, {"presence_hold_seconds": 0})
                ["presence_hold_seconds"], 0)
            self.assertEqual(
                self.load(tmp, {"presence_hold_seconds": 120})
                ["presence_hold_seconds"], 120)

    def test_out_of_range_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                self.load(tmp, {"presence_hold_seconds": 121})
            with self.assertRaises(ConfigError):
                self.load(tmp, {"presence_hold_seconds": -1})


if __name__ == "__main__":
    unittest.main()
