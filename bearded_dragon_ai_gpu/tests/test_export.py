"""Activity CSV export + rolling database backup."""
import csv
import glob
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from activity import ActivityTracker

TZ = timezone(timedelta(hours=-3))
CLS = "bearded_dragon"
ELSE = (0.45, 0.25)
HIDE = (0.15, 0.75)


def at(day, hour, minute=0):
    date = datetime.now(TZ).date() + timedelta(days=day - 24)
    return datetime(date.year, date.month, date.day, hour, minute, tzinfo=TZ)


def read_csv(path):
    with open(path, newline="") as fh:
        rows = list(csv.reader(fh))
    return rows[0], rows[1:]


class ExportTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "activity.db")
        self.export_dir = os.path.join(self.tmp.name, "exports")
        self.backup_dir = os.path.join(self.tmp.name, "backups")

    def tearDown(self):
        self.tmp.cleanup()

    def make_tracker(self):
        cfg = {
            "basking_zone": [0.55, 0.05, 0.95, 0.45],
            "hide_zone": [0.02, 0.55, 0.30, 0.95],
            "basking_settle_seconds": 60,
            "hide_timeout_minutes": 30,
            "moving_motion_threshold": 0.02,
            "activity_gap_seconds": 300,
            "retention_days_observations": 14,
            "retention_days_summaries": 365,
            "export_dir": self.export_dir,
            "backup_dir": self.backup_dir,
        }
        tracker = ActivityTracker(cfg, db_path=self.db_path)
        self.addCleanup(tracker.close)
        return tracker

    def record_some_activity(self, tracker):
        t0 = at(24, 8)
        tracker.observe(t0, CLS, ELSE)
        tracker.observe(t0 + timedelta(seconds=60), CLS, ELSE)
        tracker.observe(t0 + timedelta(seconds=120), CLS, HIDE)
        tracker.observe(t0 + timedelta(seconds=180), CLS, HIDE)


class TestExportAll(ExportTestCase):
    def test_export_writes_both_csvs_with_headers_and_rows(self):
        tracker = self.make_tracker()
        self.record_some_activity(tracker)
        summaries_path, sessions_path = tracker.export_all()
        self.assertEqual(
            summaries_path,
            os.path.join(self.export_dir, "daily_summaries.csv"))
        self.assertEqual(
            sessions_path, os.path.join(self.export_dir, "sessions.csv"))

        header, rows = read_csv(summaries_path)
        for col in ("date", "class", "basking_s", "hide_s", "feed_s",
                    "elsewhere_s", "unknown_s", "basking_visits"):
            self.assertIn(col, header)
        self.assertEqual(len(rows), 1)
        row = dict(zip(header, rows[0]))
        self.assertEqual(row["date"], at(24, 8).date().isoformat())
        self.assertEqual(row["class"], CLS)
        self.assertAlmostEqual(float(row["elsewhere_s"]), 120.0)
        self.assertAlmostEqual(float(row["hide_s"]), 60.0)

        header, rows = read_csv(sessions_path)
        for col in ("class", "zone", "start_ts", "end_ts",
                    "duration_s", "end_reason"):
            self.assertIn(col, header)
        # Only the finished elsewhere session is in the table so far.
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][header.index("zone")], "elsewhere")

        # Close the hide session too; a re-export picks it up.
        tracker.observe(at(24, 8, 4), CLS, ELSE)
        tracker.export_all()
        _header, rows = read_csv(sessions_path)
        self.assertEqual(len(rows), 2)
        zones = sorted(r[_header.index("zone")] for r in rows)
        self.assertEqual(zones, ["elsewhere", "hide"])

    def test_export_with_no_activity_writes_headers_only(self):
        tracker = self.make_tracker()
        summaries_path, sessions_path = tracker.export_all()
        _h, rows = read_csv(summaries_path)
        self.assertEqual(rows, [])
        _h, rows = read_csv(sessions_path)
        self.assertEqual(rows, [])


class TestBackupDb(ExportTestCase):
    def test_backup_creates_valid_copy_and_prunes_to_seven(self):
        tracker = self.make_tracker()
        self.record_some_activity(tracker)
        returned = None
        for _ in range(9):
            returned = tracker.backup_db()
        self.assertIsNotNone(returned)
        self.assertTrue(os.path.isfile(returned))
        files = sorted(
            glob.glob(os.path.join(self.backup_dir, "activity-*.db")))
        self.assertEqual(len(files), 7)
        self.assertIn(returned, files)
        # The newest copy is a readable database with the data in it.
        db = sqlite3.connect(returned)
        try:
            count = db.execute(
                "SELECT COUNT(*) FROM daily_summaries").fetchone()[0]
        finally:
            db.close()
        self.assertEqual(count, 1)

    def test_rollover_marks_the_finalized_day(self):
        tracker = self.make_tracker()
        self.assertIsNone(tracker.last_rollover_date)
        tracker.observe(at(24, 23, 59), CLS, ELSE)
        self.assertIsNone(tracker.last_rollover_date)
        tracker.observe(at(25, 0, 1), CLS, ELSE)
        self.assertEqual(tracker.last_rollover_date, at(24, 8).date().isoformat())


if __name__ == "__main__":
    unittest.main()
