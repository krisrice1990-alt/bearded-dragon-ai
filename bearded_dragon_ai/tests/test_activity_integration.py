"""Activity tracking integration: config, Worker wiring, MQTT shape.

Uses the same fakes style as test_worker_publish.py — stubbed HA and
detector, a real MqttPublisher on a fake paho client, and a real
ActivityTracker on a temp database.
"""
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import main as worker_main
from unittest import mock

from activity import ActivityTracker
from config import ConfigError, load_config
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

_JPEG = None


def synthetic_jpeg() -> bytes:
    global _JPEG
    if _JPEG is None:
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (64, 48), (90, 90, 90)).save(buf, format="JPEG")
        _JPEG = buf.getvalue()
    return _JPEG


def load_with(options):
    with tempfile.NamedTemporaryFile("w", suffix=".json",
                                     delete=False) as fh:
        json.dump(options, fh)
        path = fh.name
    try:
        return load_config(path)
    finally:
        os.unlink(path)


class TestActivityConfig(unittest.TestCase):
    def test_defaults(self):
        cfg = load_config("/nonexistent/options.json")
        self.assertFalse(cfg["activity_enabled"])
        self.assertEqual(cfg["activity_gap_seconds"], 300)
        # Removed in v1.5.3 (amendment #3): the enclosure
        # temperature/humidity sensor options are gone entirely.
        self.assertNotIn("temperature_entity", cfg)
        self.assertNotIn("humidity_entity", cfg)
        self.assertEqual(cfg["activity_db_path"],
                         "/share/animal_detector/activity.db")
        # activity_unusual is known but NOT on by default.
        self.assertNotIn("activity_unusual", cfg["notify_events"])

    def test_gap_range_validated(self):
        self.assertEqual(
            load_with({"activity_gap_seconds": 30})["activity_gap_seconds"],
            30)
        self.assertEqual(
            load_with({"activity_gap_seconds": 3600})["activity_gap_seconds"],
            3600)
        with self.assertRaises(ConfigError):
            load_with({"activity_gap_seconds": 29})
        with self.assertRaises(ConfigError):
            load_with({"activity_gap_seconds": 3601})

    def test_env_options_removed_from_schema_and_kinds(self):
        # The removal pin: neither the add-on's config.yaml
        # (defaults or schema) nor the panel writer's OPTION_KINDS
        # carries the two keys any more.
        import yaml

        from selfconfig import OPTION_KINDS

        config_yaml = os.path.join(
            os.path.dirname(__file__), "..", "config.yaml")
        with open(config_yaml, encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
        for key in ("temperature_entity", "humidity_entity"):
            self.assertNotIn(key, data["options"])
            self.assertNotIn(key, data["schema"])
            self.assertNotIn(key, OPTION_KINDS)
        self.assertEqual(len(data["options"]), 40)
        self.assertEqual(len(OPTION_KINDS), 40)

    def test_old_options_file_with_env_keys_still_loads(self):
        # An options.json saved by 1.5.2 still contains the two
        # keys. Loading must not fail — unknown keys are tolerated
        # (carried inertly in the loaded dict, validated by
        # nothing, read by nothing).
        cfg = load_with({"temperature_entity": "sensor.terrarium_temp",
                         "humidity_entity": "sensor.terrarium_hum"})
        self.assertEqual(cfg["scan_interval"], 10)

    def test_activity_unusual_is_a_known_notify_event(self):
        cfg = load_with({"notify_events": ["activity_unusual"]})
        self.assertIn("activity_unusual", cfg["notify_events"])
        with self.assertRaises(ConfigError):
            load_with({"notify_events": ["no_such_event"]})


# -- worker fakes ---------------------------------------------------------

BASK_DETECTION = Detection("bearded_dragon", 0.90, 0.60, 0.10, 0.85, 0.40)
HIDE_DETECTION = Detection("bearded_dragon", 0.90, 0.05, 0.60, 0.25, 0.90)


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
        self.env_reads = 0

    def get_state(self, entity_id):
        self.env_reads += 1
        return {"state": "31.5", "attributes": {}}

    def notify(self, service, title, message):
        self.notifications.append((service, title, message))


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


class MutableDetector:
    mode = "model"
    class_names = ("bearded_dragon",)

    def __init__(self, detections):
        self.detections = detections

    def detect(self, frame):
        return list(self.detections)


def worker_config(tmp, **overrides):
    cfg = {
        "camera_entity": "camera.terrarium",
        "confidence_threshold": 0.45,
        "uncertainty_low": 0.20,
        "analysis_width": 640,
        "scan_interval": 10,
        "heartbeat_interval": 60,
        "snapshot_dir": os.path.join(tmp, "snapshots"),
        "basking_zone": [0.55, 0.05, 0.95, 0.45],
        "hide_zone": [0.02, 0.55, 0.30, 0.95],
        "basking_settle_seconds": 0,
        "hide_timeout_minutes": 30,
        "moving_motion_threshold": 0.02,
        "activity_gap_seconds": 300,
        "live_stream_url":
            "rtsp://spikecam:secretpass@192.168.1.42:554/stream2",
        "audio_enabled": False,
        "audio_threshold": 0.08,
    }
    cfg.update(overrides)
    return cfg


def activity_publishes(client, sensor_key):
    topic = f"animal_detector/camera_terrarium/bearded_dragon/{sensor_key}"
    return [p for t, p, _ in client.published if t == topic]


class TestDiscoveryShape(unittest.TestCase):
    def test_activity_sensors_only_when_enabled(self):
        off = MqttPublisher(SETTINGS, "camera.terrarium",
                            ["bearded_dragon"], client=FakeClient())
        off_topics = [t for t, _ in off.discovery_messages()]
        self.assertEqual(len(off_topics), 2)
        self.assertFalse(any("current_zone" in t for t in off_topics))

        on = MqttPublisher(SETTINGS, "camera.terrarium",
                           ["bearded_dragon"], client=FakeClient(),
                           activity_enabled=True)
        msgs = dict(on.discovery_messages())
        self.assertEqual(len(msgs), 2 + 7 + 3)
        for key in ("current_zone", "basking_minutes_today",
                    "basking_visits_today", "hide_minutes_today",
                    "active_minutes_today", "rest_minutes_today"):
            topic = (f"homeassistant/sensor/camera_terrarium"
                     f"_bearded_dragon_{key}/config")
            self.assertIn(topic, msgs)
            payload = json.loads(msgs[topic])
            self.assertEqual(
                payload["state_topic"],
                f"animal_detector/camera_terrarium/bearded_dragon/{key}")
            self.assertEqual(
                payload["availability_topic"],
                "animal_detector/camera_terrarium/availability")
        minutes = json.loads(msgs[
            "homeassistant/sensor/camera_terrarium"
            "_bearded_dragon_basking_minutes_today/config"])
        self.assertEqual(minutes["unit_of_measurement"], "min")
        # The full activity snapshot (incl. baseline) is wired as
        # this sensor's attributes — without json_attributes_topic
        # the published activity_attributes topic reaches no entity.
        self.assertEqual(
            minutes["json_attributes_topic"],
            "animal_detector/camera_terrarium/bearded_dragon"
            "/activity_attributes")
        zone = json.loads(msgs[
            "homeassistant/sensor/camera_terrarium"
            "_bearded_dragon_current_zone/config"])
        self.assertNotIn("json_attributes_topic", zone)
        visits = json.loads(msgs[
            "homeassistant/sensor/camera_terrarium"
            "_bearded_dragon_basking_visits_today/config"])
        self.assertNotIn("unit_of_measurement", visits)


class TestWorkerActivity(unittest.TestCase):
    def make_worker(self, tmp, detections, activity=True, **cfg_over):
        client = FakeClient()
        pub = MqttPublisher(
            SETTINGS, "camera.terrarium", ["bearded_dragon"],
            client=client, activity_enabled=activity)
        pub.connect()
        pub._on_connect(client, None, None, 0)
        collector = UncertainFrameCollector(os.path.join(tmp, "unc"), 10)
        det = MutableDetector(detections)
        ha = FakeHA()
        cfg = worker_config(tmp, **cfg_over)
        # RTSP only (v1.11.0): frames come from the shared
        # RTSP source (FakeRtspSource).
        tracker = None
        if activity:
            tracker = ActivityTracker(
                cfg, db_path=os.path.join(tmp, "activity.db"))
            self.addCleanup(tracker.close)
        worker = worker_main.Worker(cfg, ha, det, pub, collector,
                                    tracker=tracker,
                                    rtsp_source=FakeRtspSource())
        client.published.clear()
        return worker, client, ha, det, tracker

    def test_activity_published_on_zone_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, client, ha, det, tracker = self.make_worker(
                tmp, [BASK_DETECTION])
            worker.run_once()  # basking candidate starts
            worker.run_once()  # settle=0 -> confirmed on 2nd scan
            zones = activity_publishes(client, "current_zone")
            self.assertTrue(zones)
            self.assertEqual(zones[-1], "basking")
            visits = activity_publishes(client, "basking_visits_today")
            self.assertEqual(visits[-1], "1")
            attrs = [p for t, p, _ in client.published
                     if t.endswith("/activity_attributes")]
            self.assertTrue(attrs)
            snap = json.loads(attrs[-1])
            self.assertEqual(snap["current_zone"], "basking")
            self.assertEqual(snap["basking_visits"], 1)

    def test_camera_failure_pauses_without_fake_absence(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, client, ha, det, tracker = self.make_worker(
                tmp, [HIDE_DETECTION])
            worker.run_once()
            state_topic = ("animal_detector/camera_terrarium/"
                           "bearded_dragon/state")
            before = [p for p in client.published if p[0] == state_topic]
            self.assertEqual(len(before), 1)
            self.assertEqual(before[0][1], "ON")
            client.published.clear()
            worker.rtsp_source._failed = True
            worker.rtsp_source.frame = None
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            # No presence publish at all on camera failure.
            self.assertEqual(
                [p for p in client.published if p[0] == state_topic], [])
            # Tracker kept the hide session; no fake "absent".
            snap = tracker.today_snapshot("bearded_dragon")
            self.assertEqual(snap["current_zone"], "hide")

    def test_hiding_long_triggers_notify(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, client, ha, det, tracker = self.make_worker(
                tmp, [HIDE_DETECTION],
                hide_timeout_minutes=0,
                notify_service="notify.mobile_app_phone",
                notify_events=["hiding_long"])
            worker.run_once()
            self.assertEqual(len(ha.notifications), 1)
            service, title, _msg = ha.notifications[0]
            self.assertEqual(service, "notify.mobile_app_phone")
            self.assertIn("hiding", title.lower())
            worker.run_once()
            self.assertEqual(len(ha.notifications), 1)  # once per bout

    def test_worker_never_reads_env_states(self):
        # Amendment #3: with the env sampling removed, a scan cycle
        # performs no HA state reads for sensors at all.
        with tempfile.TemporaryDirectory() as tmp:
            worker, client, ha, det, tracker = self.make_worker(
                tmp, [HIDE_DETECTION])
            worker.run_once()
            worker.run_once()
            self.assertEqual(ha.env_reads, 0)

    def test_activity_disabled_means_no_activity_traffic(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, client, ha, det, tracker = self.make_worker(
                tmp, [BASK_DETECTION], activity=False)
            worker.run_once()
            worker.run_once()
            self.assertEqual(activity_publishes(client, "current_zone"), [])
            # Presence still published as before.
            state = activity_publishes(client, "state")
            self.assertEqual(state, ["ON"])


if __name__ == "__main__":
    unittest.main()
