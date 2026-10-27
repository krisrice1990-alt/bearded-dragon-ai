"""v1.12.65: activity hydration, honest Behaviour display, and the
manual feeding-log removal.

Fix 1 — restart clobber (diagnosed 2026-10-27, chat 35a5746d):
daily_summaries is upserted FROM the tracker's in-memory counters
on every scan, and the counters were never loaded back, so every
add-on restart reset "today" in the trend to zero while the
database still held the day's real totals (hourly buckets, being
DB-additive, kept them — the two views disagreed). The tracker now
seeds a fresh day state from the stored row for that exact date.

Fix 2 — honest display: Behaviour history (panel + the full
report's copy of it) printed only basking / hide / feed (+ active),
so a day recorded as elsewhere / unknown / rest rendered as all
zeros, and zones that were never drawn printed a fake 0.0 forever.
The section now shows elsewhere + unknown, rest beside active,
and a zone column only when that zone is defined — an undefined
zone is named once in words ("No Hide zone drawn").

Fix 3 — the manual feeding log is out (owner decision,
2026-10-27: feeding is the AI's job, not manual self-entry). The "Fed ..." input, the
Log feeding button, the manual entries lists, the feeding/log
route, PanelState.log_feeding and the tracker's feeding-log
storage are gone. AI feeding is untouched: the Feed zone, feed
minutes, possible-feeding events and their Yes/No confirm all
stay, and confirming "no" still records the verdict on the event
itself (it just no longer files a manual-log correction line).
Existing databases keep their old manual-log table on disk,
unused — nothing is deleted.
"""
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

from activity import ActivityTracker  # noqa: E402
from webui import PanelState, _PAGE_HTML  # noqa: E402

CLS = "bearded_dragon"
BASK = (0.75, 0.25)
FEED = (0.50, 0.75)
UTC = timezone.utc


def at(day, hour, minute=0, second=0):
    return datetime(2026, 10, day, hour, minute, second, tzinfo=UTC)


def make_cfg(db_path, **overrides):
    cfg = {
        "basking_zone": [0.55, 0.05, 0.95, 0.45],
        "hide_zone": [0.02, 0.55, 0.30, 0.95],
        "feed_zone": [0.40, 0.60, 0.60, 0.95],
        "basking_settle_seconds": 0,
        "hide_timeout_minutes": 30,
        "moving_motion_threshold": 0.02,
        "activity_gap_seconds": 300,
        "retention_days_observations": 14,
        "retention_days_summaries": 365,
        "feeding_settle_seconds": 60,
        "activity_db_path": db_path,
        "export_dir": os.path.join(os.path.dirname(db_path), "exports"),
        "backup_dir": os.path.join(os.path.dirname(db_path), "backups"),
    }
    cfg.update(overrides)
    return cfg


class TrackerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "activity.db")

    def tearDown(self):
        self.tmp.cleanup()

    def make_tracker(self, **overrides):
        tracker = ActivityTracker(
            make_cfg(self.db_path, **overrides), db_path=self.db_path)
        self.addCleanup(tracker.close)
        return tracker


class HydrationTests(TrackerCase):
    def test_restart_keeps_todays_totals(self):
        # Ten minutes of continuous basking detections, then a
        # restart (a brand-new tracker on the same database).
        now = datetime.now().astimezone()
        t0 = now - timedelta(minutes=15)
        first = self.make_tracker()
        for i in range(11):
            first.observe(t0 + timedelta(minutes=i), CLS, BASK,
                          confidence=0.9)
        first.close()
        second = self.make_tracker()
        # The snapshot shows the stored day BEFORE any new scan —
        # it used to come back all zeros after a restart.
        snap = second.today_snapshot(CLS)
        self.assertAlmostEqual(snap["basking_minutes"], 10.0, delta=0.3)
        self.assertAlmostEqual(snap["rest_minutes"], 10.0, delta=0.3)
        self.assertEqual(snap["basking_visits"], 1)
        self.assertEqual(snap["first_seen"], t0.isoformat())
        # And one missed scan after the restart must not wipe the
        # stored day (the upsert now starts from the loaded row).
        second.observe(now, CLS, None, camera_ok=True)
        rows = second.daily_trend(CLS, days=2)
        today = [r for r in rows
                 if r["date"] == now.date().isoformat()]
        self.assertEqual(len(today), 1)
        self.assertAlmostEqual(today[0]["basking_s"], 600.0, delta=20)

    def test_yesterday_does_not_leak_into_today(self):
        first = self.make_tracker()
        for i in range(6):
            first.observe(at(24, 10, i), CLS, BASK, confidence=0.9)
        first.close()
        second = self.make_tracker()
        second.observe(at(25, 9, 0), CLS, None, camera_ok=True)
        rows = {r["date"]: r for r in second.daily_trend(CLS, days=7)}
        self.assertGreater(rows["2026-10-24"]["basking_s"], 0.0)
        self.assertEqual(rows["2026-10-25"]["basking_s"], 0.0)


class HonestDisplayTests(TrackerCase):
    def make_state(self):
        tracker = self.make_tracker(hide_zone=[], feed_zone=[])
        return PanelState("camera.terrarium", "model", "/tmp",
                          tracker=tracker), tracker

    def test_behaviour_history_reports_which_zones_exist(self):
        state, _tracker = self.make_state()
        behaviour = state.behaviour_history()
        self.assertEqual(behaviour["zones_defined"],
                         {"basking": True, "hide": False,
                          "feed": False})

    def test_full_report_names_undefined_zones_in_words(self):
        state, tracker = self.make_state()
        # Fixture updated for the hide-empty rule (2026-10-27):
        # this test's subject is the rendered table FORMAT, so
        # its day now carries real basking activity — the old
        # fixture (a single missed scan, an all-zero day) is an
        # empty report under the new rule and renders no tables
        # at all; that case is pinned by
        # test_empty_behaviour_report instead. Every assertion
        # below is unchanged.
        now = datetime.now().astimezone()
        t0 = now - timedelta(minutes=15)
        tracker.observe(t0, CLS, BASK, confidence=0.9)
        tracker.observe(t0 + timedelta(minutes=10), CLS, BASK,
                        confidence=0.9)
        tracker.observe(now, CLS, None, camera_ok=True)
        report = state.full_report()
        self.assertIn("No Hide zone drawn", report)
        self.assertIn("No Feed zone drawn", report)
        self.assertNotIn("No Basking zone drawn", report)
        # The old three-zone-only copy is gone; the counters that
        # hold a real day (elsewhere / unknown / rest) are shown.
        self.assertNotIn("minutes basking / hide / feed", report)
        self.assertRegex(report, r"elsewhere \d+\.\d, unknown \d+\.\d")
        self.assertRegex(report, r"active \d+\.\d, rest \d+\.\d")


DRIVER = r"""
const fs = require("fs");
const script = fs.readFileSync(process.argv[2], "utf8");
function extract(name, next) {
  const start = script.indexOf("function " + name);
  const end = script.indexOf("function " + next, start);
  if (start < 0 || end < 0) { console.log("EXTRACT-FAIL"); process.exit(2); }
  return script.slice(start, end);
}
const code = extract("renderBehaviour", "renderActivityToggle")
           + extract("renderFeeding", "renderSupport");
const els = {};
function $(id) {
  return els[id] || (els[id] = {innerHTML: "",
    querySelectorAll: function() { return []; }});
}
function esc(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;");
}
eval(code);
const status = {
  behaviour: {
    zones_defined: {basking: true, hide: false, feed: false},
    hourly: [{hour: 11, basking_s: 600, hide_s: 0, feed_s: 0,
              elsewhere_s: 120, unknown_s: 3000, active_s: 0,
              rest_s: 480}],
    trend: [{date: "2026-10-27", basking_s: 600, hide_s: 0,
             feed_s: 0, elsewhere_s: 120, unknown_s: 3000,
             active_s: 60, rest_s: 540}],
    timeline: []
  },
  feeding: {events: [{id: 7, ts: "2026-10-27T12:00:00-02:30",
                      confidence: 0.8, verdict: ""}]}
};
renderBehaviour(status);
console.log("BEHAVIOUR>>>" + els["behaviour"].innerHTML + "<<<");
renderFeeding(status);
console.log("FEEDING>>>" + els["feeding"].innerHTML + "<<<");
"""


class PanelRenderTests(unittest.TestCase):
    def test_rendered_behaviour_is_honest(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("node not installed")
        script = _PAGE_HTML.split("<script>", 1)[1].split(
            "</script>", 1)[0]
        with tempfile.TemporaryDirectory() as td:
            page_js = os.path.join(td, "page.js")
            driver = os.path.join(td, "driver.js")
            with open(page_js, "w", encoding="utf-8") as fh:
                fh.write(script)
            with open(driver, "w", encoding="utf-8") as fh:
                fh.write(DRIVER)
            proc = subprocess.run(
                [node, driver, page_js],
                capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        behaviour = re.search(
            r"BEHAVIOUR>>>(.*?)<<<", proc.stdout, re.S).group(1)
        self.assertIn("No Hide zone drawn", behaviour)
        self.assertIn("No Feed zone drawn", behaviour)
        self.assertIn("basking 10.0", behaviour)
        self.assertIn("elsewhere 2.0", behaviour)
        self.assertIn("unknown 50.0", behaviour)
        self.assertIn("active 1.0", behaviour)
        self.assertIn("rest 9.0", behaviour)
        # Undefined zones never print a fake 0.0.
        self.assertNotIn("hide 0.0", behaviour)
        self.assertNotIn("feed 0.0", behaviour)
        feeding = re.search(
            r"FEEDING>>>(.*?)<<<", proc.stdout, re.S).group(1)
        # The AI's possible-feeding events still render, with the
        # confirm buttons; the manual log is gone.
        self.assertIn("Possible feeding events", feeding)
        self.assertIn('data-feed-yes="7"', feeding)
        self.assertNotIn("Feeding log:", feeding)
        self.assertNotIn("manual feeding entries", feeding)


class ManualLogRemovalTests(TrackerCase):
    def test_manual_log_api_is_gone_ai_confirm_stays(self):
        self.assertFalse(hasattr(PanelState, "log_feeding"))
        self.assertTrue(hasattr(PanelState, "confirm_feeding"))
        self.assertFalse(hasattr(ActivityTracker, "log_feeding"))
        self.assertFalse(hasattr(ActivityTracker, "list_feeding_log"))

    def test_fresh_database_has_no_manual_log_table(self):
        tracker = self.make_tracker()
        tracker.close()
        db = sqlite3.connect(self.db_path)
        try:
            tables = {r[0] for r in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            db.close()
        self.assertNotIn("feeding_log", tables)

    def test_old_database_opens_and_confirm_adds_no_log_row(self):
        # Simulate an old install: a leftover manual-log table
        # with one entry. The new code must open the database,
        # leave that table exactly as it was (nothing deleted,
        # nothing added), and still record verdicts on events.
        tracker = self.make_tracker()
        tracker.close()
        db = sqlite3.connect(self.db_path)
        db.execute(
            "CREATE TABLE IF NOT EXISTS feeding_log (id INTEGER"
            " PRIMARY KEY AUTOINCREMENT, ts TEXT, source TEXT,"
            " note TEXT, confirmed TEXT DEFAULT '')")
        db.execute(
            "INSERT INTO feeding_log (ts, source, note) VALUES"
            " ('2026-10-20T08:00:00', 'manual', '5 crickets')")
        db.commit()
        db.close()
        tracker = self.make_tracker()
        tracker.observe(at(24, 12, 0), CLS, FEED, confidence=0.9)
        tracker.observe(at(24, 12, 1, 5), CLS, FEED, confidence=0.9)
        event = [e for e in tracker.timeline(CLS)
                 if e["type"] == "feeding_possible"][0]
        self.assertTrue(tracker.confirm_event(event["id"], "no"))
        self.assertEqual(
            [e for e in tracker.timeline(CLS)
             if e["id"] == event["id"]][0]["verdict"], "no")
        tracker.close()
        db = sqlite3.connect(self.db_path)
        try:
            rows = db.execute(
                "SELECT note FROM feeding_log").fetchall()
        finally:
            db.close()
        self.assertEqual(rows, [("5 crickets",)])

    def test_ai_feeding_events_still_flow_to_the_panel(self):
        tracker = self.make_tracker()
        state = PanelState("camera.terrarium", "model", "/tmp",
                           tracker=tracker)
        tracker.observe(at(24, 12, 0), CLS, FEED, confidence=0.9)
        tracker.observe(at(24, 12, 1, 5), CLS, FEED, confidence=0.9)
        behaviour = state.behaviour_history()
        self.assertNotIn("feeding_log", behaviour)
        self.assertEqual(len(behaviour["feeding_events"]), 1)
        status = state.status()
        self.assertEqual(len(status["feeding"]["events"]), 1)
        self.assertNotIn("log", status["feeding"])


class RemovalStaticPins(unittest.TestCase):
    def test_page_has_no_manual_log_ui(self):
        self.assertNotIn('id="feednote"', _PAGE_HTML)
        self.assertNotIn('id="logfeed"', _PAGE_HTML)
        self.assertNotIn("Log feeding</button>", _PAGE_HTML)
        self.assertNotIn("function logFeeding", _PAGE_HTML)
        self.assertNotIn("feeding/log", _PAGE_HTML)
        self.assertNotIn("No manual feeding entries", _PAGE_HTML)
        # The AI side of the card is untouched.
        self.assertIn('id="feeding"', _PAGE_HTML)
        self.assertIn('id="feedmsg"', _PAGE_HTML)
        self.assertIn("feeding/confirm", _PAGE_HTML)
        self.assertIn("Possible feeding events", _PAGE_HTML)
        # The old three-zone-only Behaviour copy is gone.
        self.assertNotIn("minutes basking / hide / feed", _PAGE_HTML)

    def test_sources_have_no_manual_log_remnants(self):
        app_dir = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "app"))
        for name in ("webui.py", "activity.py"):
            with open(os.path.join(app_dir, name),
                      encoding="utf-8") as fh:
                src = fh.read()
            self.assertNotIn("feeding_log", src, name)
            self.assertNotIn("log_feeding", src, name)
        with open(os.path.join(app_dir, "webui.py"),
                  encoding="utf-8") as fh:
            webui_src = fh.read()
        self.assertNotIn('"/feeding/log"', webui_src)
        self.assertIn('"/feeding/confirm"', webui_src)


if __name__ == "__main__":
    unittest.main()
