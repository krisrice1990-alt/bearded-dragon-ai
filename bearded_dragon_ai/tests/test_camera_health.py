"""Camera health: offline/recovered bouts, frozen frames, diagnostics.

Worker-level tests reuse the fakes style of
test_activity_integration.py (stubbed HA/detector, real MqttPublisher
on a fake paho client, real ActivityTracker on a temp database).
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
from detector import Detection
from ha_api import HAError
from mqtt_pub import MqttPublisher
from uncertain import UncertainFrameCollector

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

    def get_state(self, entity_id):
        return {"state": "31.5", "attributes": {}}

    def notify(self, service, title, message):
        self.notifications.append((service, title, message))


class FakeRtspSource:
    """RtspSource stand-in: controllable frame + failure."""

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


class FixedDetector:
    mode = "model"
    class_names = ("bearded_dragon",)

    def detect(self, frame):
        return [BASK_DETECTION]


class FakeTimeModule:
    """Drop-in for the `time` module with a controllable monotonic()."""

    def __init__(self):
        self.mono = 10_000.0

    def monotonic(self):
        return self.mono

    def __getattr__(self, name):
        return getattr(real_time, name)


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
            "rtsp://spikecam:secretpass@192.168.1.42:554/stream2",
        "audio_enabled": False,
        "audio_threshold": 0.08,
    }
    cfg.update(overrides)
    return cfg


def diag_publishes(client, key):
    topic = f"animal_detector/camera_terrarium/diagnostics/{key}"
    return [p for t, p, _ in client.published if t == topic]


class WorkerTestCase(unittest.TestCase):
    def make_worker(self, tmp, activity=True, **cfg_over):
        client = FakeClient()
        pub = MqttPublisher(
            SETTINGS, "camera.terrarium", ["bearded_dragon"],
            client=client, activity_enabled=activity)
        pub.connect()
        pub._on_connect(client, None, None, 0)
        collector = UncertainFrameCollector(os.path.join(tmp, "unc"), 10)
        ha = FakeHA()
        cfg = worker_config(tmp, **cfg_over)
        # RTSP only (v1.11.0): frames come from the shared
        # RTSP source (FakeRtspSource). Failing the source
        # (frame=None) drives the failure tests — the error
        # the panel reports is the RTSP one, not "offline".
        tracker = None
        if activity:
            tracker = ActivityTracker(
                cfg, db_path=os.path.join(tmp, "activity.db"))
            self.addCleanup(tracker.close)
        worker = worker_main.Worker(cfg, ha, FixedDetector(), pub,
                                    collector, tracker=tracker,
                                    rtsp_source=FakeRtspSource())
        client.published.clear()
        return worker, client, ha, tracker


class RecordingPanel:
    """Panel stand-in recording every update() call's kwargs."""

    def __init__(self):
        self.updates = []
        self.events = []

    def update(self, **kwargs):
        self.updates.append(dict(kwargs))

    def add_event(self, kind, cls, at, snapshot=None):
        self.events.append((kind, cls, at, snapshot))


class TestCameraErrorTracking(WorkerTestCase):
    def test_worker_reports_last_camera_error_to_panel(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, client, ha, tracker = self.make_worker(tmp)
            panel = RecordingPanel()
            worker.panel = panel
            worker.rtsp_source.frame = None
            worker.run_once()
            self.assertEqual(panel.updates[-1]["camera_ok"], False)
            self.assertIn("RTSP",
                          panel.updates[-1]["camera_error"])
            worker.rtsp_source.frame = JPEG_A
            worker.run_once()  # recovery clears the error
            self.assertEqual(panel.updates[-1]["camera_ok"], True)
            self.assertIsNone(panel.updates[-1]["camera_error"])


class TestOfflineBout(WorkerTestCase):
    def test_bout_opens_at_three_and_recovers_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, client, ha, tracker = self.make_worker(
                tmp,
                notify_service="notify.mobile_app_phone",
                notify_events=["camera_offline", "camera_recovered"])
            worker.rtsp_source.frame = None
            worker.run_once()
            worker.run_once()
            self.assertEqual(ha.notifications, [])
            self.assertEqual(
                diag_publishes(client, "camera_status")[-1], "offline")
            self.assertEqual(
                diag_publishes(client, "camera_failures_today"),
                ["1", "2"])
            worker.run_once()  # 3rd consecutive failure: bout opens
            self.assertEqual(len(ha.notifications), 1)
            self.assertIn("offline", ha.notifications[0][1].lower())
            worker.run_once()  # still failing: no second notification
            self.assertEqual(len(ha.notifications), 1)

            worker.rtsp_source.frame = JPEG_A
            worker.run_once()  # recovery
            self.assertEqual(len(ha.notifications), 2)
            self.assertIn("recovered", ha.notifications[1][1].lower())
            worker.run_once()  # steady state: nothing more
            self.assertEqual(len(ha.notifications), 2)
            self.assertEqual(
                diag_publishes(client, "camera_status")[-1], "ok")

    def test_short_failures_notify_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, client, ha, tracker = self.make_worker(
                tmp,
                notify_service="notify.mobile_app_phone",
                notify_events=["camera_offline", "camera_recovered"])
            worker.rtsp_source.frame = None
            worker.run_once()
            worker.run_once()
            worker.rtsp_source.frame = JPEG_A
            worker.run_once()
            self.assertEqual(ha.notifications, [])

    def test_events_respect_notify_opt_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, client, ha, tracker = self.make_worker(
                tmp,
                notify_service="notify.mobile_app_phone",
                notify_events=["crash"])  # camera events NOT opted in
            worker.rtsp_source.frame = None
            for _ in range(4):
                worker.run_once()
            worker.rtsp_source.frame = JPEG_A
            worker.run_once()
            self.assertEqual(ha.notifications, [])


class TestFrozenFrame(WorkerTestCase):
    def test_stale_bout_feeds_tracker_as_down_and_notifies_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_time = FakeTimeModule()
            with mock.patch.object(worker_main, "time", fake_time):
                worker, client, ha, tracker = self.make_worker(
                    tmp,
                    notify_service="notify.mobile_app_phone",
                    notify_events=["camera_stale"])
                # First frame: streak starts, not stale.
                worker.run_once()
                self.assertFalse(worker._stale)
                # Same bytes past frozen_frame_seconds: stale opens.
                fake_time.mono += 601
                worker.run_once()
                self.assertTrue(worker._stale)
                self.assertEqual(len(ha.notifications), 1)
                self.assertIn("stale", ha.notifications[0][1].lower())
                self.assertEqual(
                    diag_publishes(client, "camera_status")[-1], "stale")
                # Fed as camera-down: despite basking detections in
                # every frame, no basking session/visit was counted.
                snap = tracker.today_snapshot("bearded_dragon")
                self.assertEqual(snap["current_zone"], "unknown")
                self.assertEqual(snap["basking_visits"], 0)
                # Presence still comes from the frozen frame (ON).
                state_topic = ("animal_detector/camera_terrarium/"
                               "bearded_dragon/state")
                states = [p for t, p, _ in client.published
                          if t == state_topic]
                self.assertIn("ON", states)
                # Still stale next cycle: no second notification.
                fake_time.mono += 10
                worker.run_once()
                self.assertEqual(len(ha.notifications), 1)

                # A different frame ends the bout; detections count
                # again from now on.
                worker.rtsp_source.frame = JPEG_B
                client.published.clear()
                worker.run_once()
                self.assertFalse(worker._stale)
                worker.run_once()
                snap = tracker.today_snapshot("bearded_dragon")
                self.assertEqual(snap["current_zone"], "basking")

                # Freezing again opens a NEW bout: one more notify.
                fake_time.mono += 601
                worker.run_once()
                self.assertTrue(worker._stale)
                self.assertEqual(len(ha.notifications), 2)


class TestDiagnosticsDiscovery(unittest.TestCase):
    def make_pub(self, activity):
        client = FakeClient()
        return MqttPublisher(SETTINGS, "camera.terrarium",
                             ["bearded_dragon"], client=client,
                             activity_enabled=activity)

    def test_diagnostics_discovery_only_when_activity_enabled(self):
        off = self.make_pub(False)
        off_topics = [t for t, _ in off.discovery_messages()]
        self.assertFalse(any("diagnostics" in t or
                             "camera_status" in t for t in off_topics))

        on = self.make_pub(True)
        msgs = dict(on.discovery_messages())
        for key in ("camera_status", "last_frame_at",
                    "camera_failures_today"):
            topic = (f"homeassistant/sensor/camera_terrarium"
                     f"_{key}/config")
            self.assertIn(topic, msgs)
            payload = json.loads(msgs[topic])
            self.assertEqual(
                payload["state_topic"],
                f"animal_detector/camera_terrarium/diagnostics/{key}")
            self.assertEqual(
                payload["unique_id"],
                f"animal_detector_camera_terrarium_{key}")
            self.assertEqual(
                payload["availability_topic"],
                "animal_detector/camera_terrarium/availability")
            self.assertIn("identifiers", payload["device"])
        last_frame = json.loads(msgs[
            "homeassistant/sensor/camera_terrarium"
            "_last_frame_at/config"])
        self.assertEqual(last_frame["device_class"], "timestamp")

    def test_publish_diagnostics_payload_shape(self):
        client = FakeClient()
        pub = self.make_pub(True)
        pub._client = client
        pub.publish_diagnostics("offline", "2026-10-24T08:00:00-03:00", 2)
        by_topic = {t: (p, r) for t, p, r in client.published}
        base = "animal_detector/camera_terrarium/diagnostics"
        self.assertEqual(by_topic[f"{base}/camera_status"],
                         ("offline", True))
        self.assertEqual(by_topic[f"{base}/last_frame_at"],
                         ("2026-10-24T08:00:00-03:00", True))
        self.assertEqual(by_topic[f"{base}/camera_failures_today"],
                         ("2", True))

    def test_publish_diagnostics_skips_missing_last_frame(self):
        client = FakeClient()
        pub = self.make_pub(True)
        pub._client = client
        pub.publish_diagnostics("offline", None, 1)
        topics = [t for t, _p, _r in client.published]
        self.assertFalse(any("last_frame_at" in t for t in topics))
        self.assertEqual(len(topics), 2)


if __name__ == "__main__":
    unittest.main()
