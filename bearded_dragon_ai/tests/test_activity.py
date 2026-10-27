"""ActivityTracker unit tests with explicit timestamps.

Covers the zone/session state machine (settle, gaps, rollover,
retention), movement accounting, hiding_long, the routine baseline,
the activity_unusual pattern flag, and opening databases created
before the v1.5.3 removal of the enclosure-sensor sampling.
"""
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from activity import ActivityTracker

TZ = timezone(timedelta(hours=-3))
BASK = (0.75, 0.25)
HIDE = (0.15, 0.75)
ELSE = (0.45, 0.60)
CLS = "bearded_dragon"


def at(day, hour, minute=0, second=0):
    return datetime(2026, 10, day, hour, minute, second, tzinfo=TZ)


def make_config(**overrides):
    cfg = {
        "basking_zone": [0.55, 0.05, 0.95, 0.45],
        "hide_zone": [0.02, 0.55, 0.30, 0.95],
        "basking_settle_seconds": 60,
        "hide_timeout_minutes": 30,
        "moving_motion_threshold": 0.02,
        "activity_gap_seconds": 300,
        "retention_days_observations": 14,
        "retention_days_summaries": 365,
    }
    cfg.update(overrides)
    return cfg


class TrackerTestCase(unittest.TestCase):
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

    def sessions(self):
        db = sqlite3.connect(self.db_path)
        try:
            return db.execute(
                "SELECT class, zone, start_ts, end_ts, duration_s,"
                " end_reason FROM sessions ORDER BY start_ts").fetchall()
        finally:
            db.close()

    def insert_summary(self, date_str, basking_s, cls=CLS):
        db = sqlite3.connect(self.db_path)
        try:
            db.execute(
                "INSERT OR REPLACE INTO daily_summaries"
                " (date, class, basking_s) VALUES (?, ?, ?)",
                (date_str, cls, basking_s))
            db.commit()
        finally:
            db.close()


class TestZoneAndSettle(TrackerTestCase):
    def test_removed_zone_never_matches(self):
        # Zones v2 (v1.7.0): a classic the owner removed is
        # synced to [] in the options; the tracker must treat
        # it as "no such zone" — never as the default rect.
        tracker = self.make_tracker(hide_zone=[], feed_zone=[])
        self.assertIsNone(tracker.hide_zone)
        self.assertIsNone(tracker.feed_zone)
        self.assertEqual(tracker.zone_of(HIDE), "elsewhere")
        self.assertEqual(tracker.zone_of(BASK), "basking")
        tracker_all_gone = self.make_tracker(
            basking_zone=[], hide_zone=[], feed_zone=[])
        self.assertEqual(tracker_all_gone.zone_of(BASK), "elsewhere")

    def test_zone_lookup_and_basking_wins_overlap(self):
        tracker = ActivityTracker(
            make_config(basking_zone=[0.0, 0.0, 0.5, 0.5],
                        hide_zone=[0.25, 0.25, 0.75, 0.75]),
            db_path=self.db_path)
        self.addCleanup(tracker.close)
        self.assertEqual(tracker.zone_of((0.3, 0.3)), "basking")
        self.assertEqual(tracker.zone_of((0.6, 0.6)), "hide")
        self.assertEqual(tracker.zone_of((0.9, 0.1)), "elsewhere")

    def test_basking_confirmed_only_after_settle(self):
        tracker = self.make_tracker()
        t0 = at(24, 8)
        tracker.observe(t0, CLS, BASK)
        tracker.observe(t0 + timedelta(seconds=30), CLS, BASK)
        snap = tracker.today_snapshot(CLS)
        self.assertEqual(snap["current_zone"], "unknown")
        self.assertEqual(snap["basking_visits"], 0)
        tracker.observe(t0 + timedelta(seconds=70), CLS, BASK)
        snap = tracker.today_snapshot(CLS)
        self.assertEqual(snap["current_zone"], "basking")
        self.assertEqual(snap["basking_visits"], 1)
        # Settle period counts as basking once confirmed (70s total).
        self.assertAlmostEqual(snap["basking_minutes"], 70 / 60, places=1)

    def test_walk_through_never_counts_as_basking(self):
        tracker = self.make_tracker()
        t0 = at(24, 8)
        tracker.observe(t0, CLS, BASK)
        tracker.observe(t0 + timedelta(seconds=30), CLS, ELSE)
        tracker.observe(t0 + timedelta(seconds=120), CLS, ELSE)
        snap = tracker.today_snapshot(CLS)
        self.assertEqual(snap["basking_visits"], 0)
        self.assertEqual(snap["basking_minutes"], 0.0)
        self.assertEqual(snap["current_zone"], "elsewhere")

    def test_hide_and_elsewhere_confirm_immediately(self):
        tracker = self.make_tracker()
        tracker.observe(at(24, 8), CLS, HIDE)
        self.assertEqual(tracker.today_snapshot(CLS)["current_zone"], "hide")


class TestGaps(TrackerTestCase):
    def _confirm_basking(self, tracker, t0):
        tracker.observe(t0, CLS, BASK)
        tracker.observe(t0 + timedelta(seconds=70), CLS, BASK)
        return t0 + timedelta(seconds=70)

    def test_single_missed_scan_does_not_split_session(self):
        tracker = self.make_tracker()
        t0 = at(24, 8)
        last = self._confirm_basking(tracker, t0)
        tracker.observe(last + timedelta(seconds=10), CLS, None)
        tracker.observe(last + timedelta(seconds=20), CLS, BASK)
        snap = tracker.today_snapshot(CLS)
        self.assertEqual(snap["current_zone"], "basking")
        self.assertEqual(snap["basking_visits"], 1)
        # The 20 missed seconds are unknown, not basking.
        self.assertAlmostEqual(snap["unknown_minutes"], 20 / 60, places=1)

    def test_long_gap_closes_session_at_last_seen(self):
        tracker = self.make_tracker()
        t0 = at(24, 8)
        last = self._confirm_basking(tracker, t0)
        # Missed scans; the one past the 300s gap closes the session.
        tracker.observe(last + timedelta(seconds=200), CLS, None)
        self.assertEqual(tracker.today_snapshot(CLS)["current_zone"],
                         "basking")
        tracker.observe(last + timedelta(seconds=400), CLS, None)
        snap = tracker.today_snapshot(CLS)
        self.assertEqual(snap["current_zone"], "unknown")
        rows = self.sessions()
        self.assertEqual(len(rows), 1)
        _, zone, start_ts, end_ts, duration, reason = rows[0]
        self.assertEqual(zone, "basking")
        self.assertEqual(end_ts, last.timestamp())
        self.assertAlmostEqual(duration, 70.0, places=1)
        self.assertEqual(reason, "gap_timeout")
        # Unknown covers the missed span up to the closing observation.
        self.assertAlmostEqual(snap["unknown_minutes"], 400 / 60, places=1)

    def test_camera_down_counts_unknown_and_keeps_session(self):
        tracker = self.make_tracker()
        t0 = at(24, 8)
        tracker.observe(t0, CLS, HIDE)
        tracker.observe(t0 + timedelta(seconds=60), CLS, HIDE)
        # 10 minutes of camera failure: far beyond the 300s gap, but a
        # dead camera must not close the session.
        for step in range(60, 661, 60):
            tracker.observe(t0 + timedelta(seconds=step), CLS, None,
                            camera_ok=False)
        snap = tracker.today_snapshot(CLS)
        self.assertEqual(snap["current_zone"], "hide")
        tracker.observe(t0 + timedelta(seconds=720), CLS, HIDE)
        snap = tracker.today_snapshot(CLS)
        self.assertEqual(snap["current_zone"], "hide")
        self.assertEqual(self.sessions(), [])
        # Outage interval (last seen 08:01 -> return 08:12) is unknown.
        self.assertAlmostEqual(snap["unknown_minutes"], 660 / 60, places=1)
        self.assertAlmostEqual(snap["hide_minutes"], 60 / 60, places=1)


class TestMovement(TrackerTestCase):
    def test_rest_vs_active_by_center_distance(self):
        tracker = self.make_tracker()
        t0 = at(24, 8)
        tracker.observe(t0, CLS, ELSE)
        tracker.observe(t0 + timedelta(seconds=60), CLS, ELSE)  # still
        moved = (ELSE[0] + 0.05, ELSE[1])  # 0.05 > 0.02 threshold
        tracker.observe(t0 + timedelta(seconds=120), CLS, moved)
        snap = tracker.today_snapshot(CLS)
        self.assertAlmostEqual(snap["rest_minutes"], 1.0, places=1)
        self.assertAlmostEqual(snap["active_minutes"], 1.0, places=1)

    def test_movement_ignored_across_long_gap(self):
        tracker = self.make_tracker()
        t0 = at(24, 8)
        tracker.observe(t0, CLS, ELSE)
        tracker.observe(t0 + timedelta(seconds=1000), CLS,
                        (ELSE[0] + 0.2, ELSE[1]))
        snap = tracker.today_snapshot(CLS)
        self.assertEqual(snap["active_minutes"], 0.0)
        self.assertEqual(snap["rest_minutes"], 0.0)


class TestHidingLong(TrackerTestCase):
    def test_hide_zone_variant_fires_once_per_bout(self):
        tracker = self.make_tracker()
        t0 = at(24, 8)
        events = []
        for step in range(0, 2401, 60):
            events += tracker.observe(t0 + timedelta(seconds=step),
                                      CLS, HIDE)
        fired = [e for e in events if e["type"] == "hiding_long"]
        self.assertEqual(len(fired), 1)
        # Bout ends (elsewhere), a new long hide fires again.
        events = tracker.observe(t0 + timedelta(seconds=2460), CLS, ELSE)
        events = []
        for step in range(2520, 4400, 60):
            events += tracker.observe(t0 + timedelta(seconds=step),
                                      CLS, HIDE)
        fired = [e for e in events if e["type"] == "hiding_long"]
        self.assertEqual(len(fired), 1)

    def test_not_detected_variant_fires_once_per_bout(self):
        tracker = self.make_tracker()
        t0 = at(24, 8)
        tracker.observe(t0, CLS, ELSE)
        events = []
        for step in range(300, 3601, 300):
            events += tracker.observe(t0 + timedelta(seconds=step),
                                      CLS, None)
        fired = [e for e in events if e["type"] == "hiding_long"]
        self.assertEqual(len(fired), 1)
        self.assertIn("not detected", fired[0]["reason"])
        # Detection resets the bout.
        tracker.observe(t0 + timedelta(seconds=3900), CLS, ELSE)
        events = []
        for step in range(4200, 7201, 300):
            events += tracker.observe(t0 + timedelta(seconds=step),
                                      CLS, None)
        fired = [e for e in events if e["type"] == "hiding_long"]
        self.assertEqual(len(fired), 1)

    def test_camera_down_does_not_fire_not_detected_variant(self):
        tracker = self.make_tracker()
        t0 = at(24, 8)
        tracker.observe(t0, CLS, ELSE)
        events = []
        for step in range(60, 3601, 60):
            events += tracker.observe(t0 + timedelta(seconds=step),
                                      CLS, None, camera_ok=False)
        self.assertEqual(
            [e for e in events if e["type"] == "hiding_long"], [])


class TestRolloverAndCounters(TrackerTestCase):
    def test_day_rollover_closes_session_and_starts_new_day(self):
        tracker = self.make_tracker()
        t0 = at(24, 23, 59)
        tracker.observe(t0, CLS, ELSE)
        tracker.observe(at(25, 0, 1), CLS, ELSE)
        rows = self.sessions()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][5], "day_rollover")
        self.assertAlmostEqual(rows[0][4], 60.0, places=1)
        snap = tracker.today_snapshot(CLS)
        self.assertEqual(snap["date"], "2026-10-25")
        self.assertEqual(snap["current_zone"], "elsewhere")
        self.assertAlmostEqual(snap["elsewhere_minutes"], 1.0, places=1)
        db = sqlite3.connect(self.db_path)
        try:
            day1 = db.execute(
                "SELECT elsewhere_s FROM daily_summaries"
                " WHERE date = '2026-10-24' AND class = ?",
                (CLS,)).fetchone()
        finally:
            db.close()
        self.assertIsNotNone(day1)
        self.assertAlmostEqual(day1[0], 60.0, places=1)

    def test_daily_counters_sum_to_elapsed(self):
        tracker = self.make_tracker()
        t0 = at(24, 8)
        step = timedelta(seconds=60)
        t = t0
        # elsewhere 10 min
        for _ in range(10):
            tracker.observe(t, CLS, ELSE)
            t += step
        # basking 10 min (confirmed after settle)
        for _ in range(10):
            tracker.observe(t, CLS, BASK)
            t += step
        # 1 missed scan, basking again
        tracker.observe(t, CLS, None)
        t += step
        tracker.observe(t, CLS, BASK)
        t += step
        # camera down 2 min, then hide
        for _ in range(2):
            tracker.observe(t, CLS, None, camera_ok=False)
            t += step
        tracker.observe(t, CLS, HIDE)
        t += step
        tracker.observe(t, CLS, HIDE)
        snap = tracker.today_snapshot(CLS)
        total_min = (
            snap["basking_minutes"] + snap["hide_minutes"]
            + snap["elsewhere_minutes"] + snap["unknown_minutes"])
        elapsed_min = (t - t0).total_seconds() / 60
        self.assertAlmostEqual(total_min, elapsed_min, delta=1.1)
        self.assertEqual(snap["basking_visits"], 1)
        self.assertGreater(snap["hide_minutes"], 0)


class TestRetention(TrackerTestCase):
    def test_pruning_on_init(self):
        db = sqlite3.connect(self.db_path)
        try:
            db.execute(
                "CREATE TABLE IF NOT EXISTS sessions ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, class TEXT,"
                " zone TEXT, start_ts REAL, end_ts REAL,"
                " duration_s REAL, end_reason TEXT)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS daily_summaries ("
                "date TEXT, class TEXT, basking_s REAL DEFAULT 0,"
                " hide_s REAL DEFAULT 0, elsewhere_s REAL DEFAULT 0,"
                " unknown_s REAL DEFAULT 0, active_s REAL DEFAULT 0,"
                " rest_s REAL DEFAULT 0, basking_visits INTEGER DEFAULT 0,"
                " first_seen TEXT, last_seen TEXT, temp_min REAL,"
                " temp_max REAL, temp_avg REAL, humidity_avg REAL,"
                " temp_count INTEGER DEFAULT 0,"
                " humidity_count INTEGER DEFAULT 0,"
                " PRIMARY KEY (date, class))")
            old = datetime.now(TZ) - timedelta(days=30)
            recent = datetime.now(TZ) - timedelta(days=1)
            for stamp in (old, recent):
                db.execute(
                    "INSERT INTO sessions (class, zone, start_ts, end_ts,"
                    " duration_s, end_reason) VALUES (?, ?, ?, ?, ?, ?)",
                    (CLS, "hide", stamp.timestamp(),
                     stamp.timestamp() + 60, 60, "zone_change"))
            db.execute(
                "INSERT INTO daily_summaries (date, class, basking_s)"
                " VALUES ('2025-01-01', ?, 10)", (CLS,))
            db.execute(
                "INSERT INTO daily_summaries (date, class, basking_s)"
                " VALUES (?, ?, 10)",
                (recent.date().isoformat(), CLS))
            db.commit()
        finally:
            db.close()
        tracker = self.make_tracker()
        rows = self.sessions()
        self.assertEqual(len(rows), 1)
        self.assertGreater(rows[0][2], old.timestamp())
        db = sqlite3.connect(self.db_path)
        try:
            dates = [r[0] for r in db.execute(
                "SELECT date FROM daily_summaries").fetchall()]
        finally:
            db.close()
        self.assertNotIn("2025-01-01", dates)
        self.assertEqual(len(dates), 1)


class TestBaselineAndUnusual(TrackerTestCase):
    def _seed_prior_days(self, tracker, n_days, basking_s=7200.0,
                         end_day=23):
        for i in range(n_days):
            day = end_day - i
            self.insert_summary(f"2026-10-{day:02d}", basking_s)

    def test_baseline_needs_seven_days_and_median_math(self):
        tracker = self.make_tracker()
        self._seed_prior_days(tracker, 6)
        self.assertIsNone(tracker.baseline(CLS))
        # 10 days total with varied values -> median of the 10 newest.
        for i, day in enumerate((13, 12, 11, 10)):
            self.insert_summary(f"2026-10-{day:02d}", 3600.0 * (i + 1))
        base = tracker.baseline(CLS)
        self.assertIsNotNone(base)
        self.assertEqual(base["days"], 10)
        # Values: 7200 x6, 3600, 7200, 10800, 14400 -> sorted median.
        values = sorted([7200.0] * 6 + [3600.0, 7200.0, 10800.0, 14400.0])
        self.assertAlmostEqual(base["basking_s"], 7200.0, places=1)
        self.assertEqual(values[4], 7200.0)  # sanity on the fixture

    def test_snapshot_includes_baseline_when_available(self):
        tracker = self.make_tracker()
        self._seed_prior_days(tracker, 10)
        tracker.observe(at(24, 9), CLS, ELSE)
        snap = tracker.today_snapshot(CLS)
        self.assertAlmostEqual(snap["baseline_basking_minutes"], 120.0)

    def test_unusual_needs_14_days_and_1600_and_fires_once(self):
        tracker = self.make_tracker()
        self._seed_prior_days(tracker, 13)
        # 13 prior days: not enough for the unusual flag.
        events = tracker.observe(at(24, 17), CLS, ELSE)
        self.assertEqual(
            [e for e in events if e["type"] == "activity_unusual"], [])
        self.insert_summary("2026-10-09", 7200.0)  # 14th prior day
        # Before 16:00: no flag even with the baseline in place.
        tracker2 = self.make_tracker()
        events = tracker2.observe(at(24, 15), CLS, ELSE)
        self.assertEqual(
            [e for e in events if e["type"] == "activity_unusual"], [])
        # At/after 16:00 with zero basking today (< half of 120 min).
        events = tracker2.observe(at(24, 16, 30), CLS, ELSE)
        fired = [e for e in events if e["type"] == "activity_unusual"]
        self.assertEqual(len(fired), 1)
        self.assertIn("under half", fired[0]["reason"])
        events = tracker2.observe(at(24, 17), CLS, ELSE)
        self.assertEqual(
            [e for e in events if e["type"] == "activity_unusual"], [])

    def test_unusual_not_fired_when_basking_near_normal(self):
        tracker = self.make_tracker()
        self._seed_prior_days(tracker, 14)
        # 90 minutes of basking today (> half of the 120 min baseline).
        t0 = at(24, 8)
        for step in range(0, 5401, 300):
            tracker.observe(t0 + timedelta(seconds=step), CLS, BASK)
        events = tracker.observe(at(24, 17), CLS, BASK)
        self.assertEqual(
            [e for e in events if e["type"] == "activity_unusual"], [])


class TestEnvRemoved(TrackerTestCase):
    """v1.5.3 amendment #3: the enclosure-sensor sampling is gone.

    - observe_env no longer exists and new databases carry no
      temp_*/humidity_* columns.
    - A database created by 1.5.x WITH those columns (the owner's live
      /share activity.db) still opens, updates, and exports — the
      legacy columns are simply left unused; nothing is migrated
      destructively.
    """

    ENV_COLS = {"temp_min", "temp_max", "temp_avg", "humidity_avg",
                "temp_count", "humidity_count"}

    def _summary_columns(self):
        db = sqlite3.connect(self.db_path)
        try:
            return {row[1] for row in db.execute(
                "PRAGMA table_info(daily_summaries)")}
        finally:
            db.close()

    def test_observe_env_is_gone_and_new_db_has_no_env_columns(self):
        tracker = self.make_tracker()
        self.assertFalse(hasattr(tracker, "observe_env"))
        tracker.observe(at(24, 8), CLS, ELSE)
        self.assertEqual(self._summary_columns() & self.ENV_COLS, set())

    def _create_legacy_db(self):
        db = sqlite3.connect(self.db_path)
        try:
            db.execute(
                "CREATE TABLE daily_summaries ("
                "date TEXT, class TEXT, basking_s REAL DEFAULT 0,"
                " hide_s REAL DEFAULT 0, feed_s REAL DEFAULT 0,"
                " elsewhere_s REAL DEFAULT 0,"
                " unknown_s REAL DEFAULT 0, active_s REAL DEFAULT 0,"
                " rest_s REAL DEFAULT 0,"
                " basking_visits INTEGER DEFAULT 0,"
                " first_seen TEXT, last_seen TEXT, temp_min REAL,"
                " temp_max REAL, temp_avg REAL, humidity_avg REAL,"
                " temp_count INTEGER DEFAULT 0,"
                " humidity_count INTEGER DEFAULT 0,"
                " PRIMARY KEY (date, class))")
            db.execute(
                "INSERT INTO daily_summaries"
                " (date, class, basking_s, temp_min, temp_max,"
                " temp_avg, humidity_avg, temp_count, humidity_count)"
                " VALUES ('2026-10-24', ?, 600, 20.0, 30.0, 25.0,"
                " 50.0, 3, 3)", (CLS,))
            db.commit()
        finally:
            db.close()

    def test_existing_db_with_env_columns_opens_and_updates(self):
        self._create_legacy_db()
        tracker = self.make_tracker(
            export_dir=os.path.join(self.tmp.name, "exports"))  # no raise
        tracker.observe(at(24, 9), CLS, HIDE)
        snap = tracker.today_snapshot(CLS)
        self.assertEqual(snap["current_zone"], "hide")
        # The pre-existing row was updated in place (its legacy
        # env values are still there, untouched and unused).
        db = sqlite3.connect(self.db_path)
        try:
            row = db.execute(
                "SELECT hide_s, temp_avg FROM daily_summaries"
                " WHERE date = '2026-10-24' AND class = ?",
                (CLS,)).fetchone()
        finally:
            db.close()
        self.assertIsNotNone(row)
        self.assertAlmostEqual(row[1], 25.0)
        # Export over the legacy table works too.
        summaries_csv, _sessions_csv = tracker.export_all()
        self.assertTrue(os.path.isfile(summaries_csv))


if __name__ == "__main__":
    unittest.main()
