"""Feed zone: priority, sessions/counters, DB migration, MQTT shape."""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from activity import ActivityTracker
from mqtt_pub import MqttPublisher

TZ = timezone(timedelta(hours=-3))
CLS = "bearded_dragon"
FEED = (0.50, 0.75)
ELSE = (0.45, 0.25)  # top-middle: outside basking/feed/hide below

SETTINGS = {
    "host": "core-mosquitto",
    "port": 1883,
    "username": "addons",
    "password": "secret",
    "use_tls": False,
}


def at(day, hour, minute=0):
    return datetime(2026, 10, day, hour, minute, tzinfo=TZ)


def make_config(**overrides):
    cfg = {
        "basking_zone": [0.55, 0.05, 0.95, 0.45],
        "hide_zone": [0.02, 0.55, 0.30, 0.95],
        "feed_zone": [0.40, 0.60, 0.60, 0.95],
        "basking_settle_seconds": 60,
        "hide_timeout_minutes": 30,
        "moving_motion_threshold": 0.02,
        "activity_gap_seconds": 300,
        "retention_days_observations": 14,
        "retention_days_summaries": 365,
    }
    cfg.update(overrides)
    return cfg


class FakeClient:
    def __init__(self):
        self.published = []

    def publish(self, topic, payload, qos=0, retain=False):
        self.published.append((topic, payload, retain))


class FeedZoneTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "activity.db")

    def tearDown(self):
        self.tmp.cleanup()

    def make_tracker(self, **overrides):
        tracker = ActivityTracker(
            make_config(**overrides), db_path=self.db_path)
        self.addCleanup(tracker.close)
        return tracker


class TestZonePriority(FeedZoneTestCase):
    def test_feed_zone_lookup(self):
        tracker = self.make_tracker()
        self.assertEqual(tracker.zone_of(FEED), "feed")

    def test_basking_wins_over_feed(self):
        tracker = self.make_tracker(
            feed_zone=[0.40, 0.30, 0.95, 0.95])
        # (0.75, 0.35) is inside both basking and this feed zone.
        self.assertEqual(tracker.zone_of((0.75, 0.35)), "basking")

    def test_feed_wins_over_hide(self):
        tracker = self.make_tracker(
            hide_zone=[0.02, 0.55, 0.50, 0.95])
        # (0.45, 0.75) is inside both feed and this hide zone.
        self.assertEqual(tracker.zone_of((0.45, 0.75)), "feed")

    def test_no_feed_zone_when_not_configured(self):
        cfg = make_config()
        del cfg["feed_zone"]
        tracker = ActivityTracker(cfg, db_path=self.db_path)
        self.addCleanup(tracker.close)
        self.assertIsNone(tracker.feed_zone)
        self.assertNotEqual(tracker.zone_of(FEED), "feed")


class TestFeedAccounting(FeedZoneTestCase):
    def test_feed_session_and_counter(self):
        tracker = self.make_tracker()
        t0 = at(24, 8)
        tracker.observe(t0, CLS, FEED)
        tracker.observe(t0 + timedelta(seconds=60), CLS, FEED)
        snap = tracker.today_snapshot(CLS)
        self.assertEqual(snap["current_zone"], "feed")
        self.assertAlmostEqual(snap["feed_minutes"], 1.0, places=1)
        # Leaving the feed zone closes a feed session.
        tracker.observe(t0 + timedelta(seconds=120), CLS, ELSE)
        db = sqlite3.connect(self.db_path)
        try:
            rows = db.execute(
                "SELECT zone, duration_s FROM sessions").fetchall()
            feed_s = db.execute(
                "SELECT feed_s FROM daily_summaries WHERE class = ?",
                (CLS,)).fetchone()[0]
        finally:
            db.close()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "feed")
        self.assertAlmostEqual(rows[0][1], 120.0, places=1)
        self.assertAlmostEqual(feed_s, 120.0, places=1)

    def test_snapshot_always_has_feed_minutes(self):
        tracker = self.make_tracker()
        snap = tracker.today_snapshot(CLS)
        self.assertIn("feed_minutes", snap)
        self.assertEqual(snap["feed_minutes"], 0.0)


OLD_SUMMARIES_SCHEMA = """
CREATE TABLE daily_summaries (
    date TEXT,
    class TEXT,
    basking_s REAL DEFAULT 0,
    hide_s REAL DEFAULT 0,
    elsewhere_s REAL DEFAULT 0,
    unknown_s REAL DEFAULT 0,
    active_s REAL DEFAULT 0,
    rest_s REAL DEFAULT 0,
    basking_visits INTEGER DEFAULT 0,
    first_seen TEXT,
    last_seen TEXT,
    temp_min REAL,
    temp_max REAL,
    temp_avg REAL,
    humidity_avg REAL,
    temp_count INTEGER DEFAULT 0,
    humidity_count INTEGER DEFAULT 0,
    PRIMARY KEY (date, class)
)
"""


class TestFeedMigration(FeedZoneTestCase):
    def test_pre_feed_database_is_migrated(self):
        db = sqlite3.connect(self.db_path)
        try:
            db.execute(OLD_SUMMARIES_SCHEMA)
            db.execute(
                "INSERT INTO daily_summaries (date, class, basking_s)"
                " VALUES ('2026-10-20', ?, 3600)", (CLS,))
            db.commit()
        finally:
            db.close()

        tracker = self.make_tracker()
        db = sqlite3.connect(self.db_path)
        try:
            cols = [r[1] for r in
                    db.execute("PRAGMA table_info(daily_summaries)")]
            row = db.execute(
                "SELECT basking_s, feed_s FROM daily_summaries"
                " WHERE date = '2026-10-20'").fetchone()
        finally:
            db.close()
        self.assertIn("feed_s", cols)
        self.assertEqual(row, (3600.0, 0.0))
        # And the migrated database is fully usable.
        tracker.observe(at(24, 8), CLS, FEED)
        snap = tracker.today_snapshot(CLS)
        self.assertEqual(snap["current_zone"], "feed")


class TestFeedDiscovery(unittest.TestCase):
    def test_feed_sensor_in_discovery_and_publish(self):
        client = FakeClient()
        pub = MqttPublisher(SETTINGS, "camera.terrarium",
                            ["bearded_dragon"], client=client,
                            activity_enabled=True)
        msgs = dict(pub.discovery_messages())
        topic = ("homeassistant/sensor/camera_terrarium"
                 "_bearded_dragon_feed_minutes_today/config")
        self.assertIn(topic, msgs)
        payload = json.loads(msgs[topic])
        self.assertEqual(payload["unit_of_measurement"], "min")
        self.assertEqual(
            payload["state_topic"],
            "animal_detector/camera_terrarium/bearded_dragon"
            "/feed_minutes_today")
        self.assertEqual(
            payload["unique_id"],
            "animal_detector_camera_terrarium_bearded_dragon"
            "_feed_minutes_today")

        pub._client = client  # publish_activity needs a client set
        pub.publish_activity("bearded_dragon", {"feed_minutes": 12.34})
        feed = [p for t, p, _ in client.published
                if t.endswith("/feed_minutes_today")]
        self.assertEqual(feed, ["12.3"])


if __name__ == "__main__":
    unittest.main()
