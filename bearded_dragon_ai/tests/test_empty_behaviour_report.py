"""Hide the Behaviour report when it is empty (owner's ask,
2026-10-27: "I don't want to see this unless there's something
happened" — the Presence tab showed a full day of zero rows:
every hour basking 0.0 / elsewhere 0.0 / unknown ~60, history
days the same, active/rest 0.0).

Rule, identical on both surfaces (the panel's renderBehaviour
and the full report's Behaviour history section):

  * When the report holds NO recorded activity, the "Today by
    hour" table, the "Last N days" rows and the "Timeline
    (newest first)" list — headings included — do not render
    at all. No replacement line is printed.
  * Activity = any recorded zone time (basking / hide / feed /
    elsewhere), active or rest time, or basking visit, in any
    hourly row or history day the report would show. If ANY of
    those is non-zero, the WHOLE report renders exactly as
    before (no partial hiding).
  * Unknown time NEVER counts as activity: a day the camera
    watched but presence was never confirmed is an empty day.
  * The timeline alone does not count either: a lone zone_exit
    on an otherwise all-zero day (the exact shape of the
    owner's screenshot) is still an empty report, and the
    timeline renders only when the counters show activity.
  * The "No <zone> zone drawn — <zone> time is not tracked."
    notes are setup honesty, not activity data: they render
    exactly as before, hidden report or not.
  * No rows at all (fresh install, or activity tracking off —
    off means no tracker, hence no rows) keeps the existing
    "No behaviour history yet" rendering untouched, and the
    explicit activity-off check keeps rows rendering as before
    even if rows were somehow present while off.

Display only: no tracker, storage or collection change.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

from webui import PanelState, _PAGE_HTML  # noqa: E402


def hrow(hour=10, **kw):
    row = {"hour": hour, "basking_s": 0.0, "hide_s": 0.0,
           "feed_s": 0.0, "elsewhere_s": 0.0, "unknown_s": 0.0,
           "active_s": 0.0, "rest_s": 0.0}
    row.update(kw)
    return row


def drow(date="2026-10-27", **kw):
    row = {"date": date, "basking_s": 0.0, "hide_s": 0.0,
           "feed_s": 0.0, "elsewhere_s": 0.0, "unknown_s": 0.0,
           "active_s": 0.0, "rest_s": 0.0, "basking_visits": 0}
    row.update(kw)
    return row


ZERO_HOURLY = [hrow(0, unknown_s=3600.0), hrow(1, unknown_s=3540.0)]
ZERO_TREND = [drow("2026-10-26", unknown_s=2736.0),
              drow("2026-10-27", unknown_s=5880.0)]
BASKING_HOURLY = [hrow(11, basking_s=600.0, unknown_s=3000.0,
                       rest_s=540.0)]
BASKING_TREND = [drow("2026-10-27", basking_s=600.0,
                      unknown_s=3000.0, active_s=60.0, rest_s=540.0,
                      basking_visits=1)]
BASKING_TIMELINE = [{
    "id": 3, "ts": "2026-10-27T11:05:00-02:30",
    "class": "bearded_dragon", "type": "zone_enter",
    "zone": "basking", "detail": "Entered the basking zone.",
    "confidence": None, "snapshot": None, "verdict": ""}]
EXIT_TIMELINE = [{
    "id": 4, "ts": "2026-10-27T11:32:00-02:30",
    "class": "bearded_dragon", "type": "zone_exit",
    "zone": "elsewhere", "detail": "Left the elsewhere zone.",
    "confidence": None, "snapshot": None, "verdict": ""}]

ALL_ZONES = {"basking": True, "hide": True, "feed": True}


# ----------------------------------------------------------------
# Panel surface: run the shipped renderBehaviour under node.
# ----------------------------------------------------------------

DRIVER = r"""
const fs = require("fs");
const script = fs.readFileSync(process.argv[2], "utf8");
function extract(name, next) {
  const start = script.indexOf("function " + name);
  const end = script.indexOf("function " + next, start);
  if (start < 0 || end < 0) { console.log("EXTRACT-FAIL"); process.exit(2); }
  return script.slice(start, end);
}
const code = extract("renderBehaviour", "renderActivityToggle");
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
function H(hour, over) {
  return Object.assign({hour: hour, basking_s: 0, hide_s: 0,
    feed_s: 0, elsewhere_s: 0, unknown_s: 0, active_s: 0,
    rest_s: 0}, over || {});
}
function D(date, over) {
  return Object.assign({date: date, basking_s: 0, hide_s: 0,
    feed_s: 0, elsewhere_s: 0, unknown_s: 0, active_s: 0,
    rest_s: 0, basking_visits: 0}, over || {});
}
const ALLZ = {basking: true, hide: true, feed: true};
const ZERO_H = [H(0, {unknown_s: 3600}), H(1, {unknown_s: 3540})];
const ZERO_T = [D("2026-10-26", {unknown_s: 2736}),
                D("2026-10-27", {unknown_s: 5880})];
const scenarios = {
  empty: {settings: {activity_enabled: true},
    behaviour: {zones_defined: ALLZ, hourly: ZERO_H, trend: ZERO_T,
                timeline: []}},
  basking: {settings: {activity_enabled: true},
    behaviour: {zones_defined: ALLZ,
      hourly: [H(11, {basking_s: 600, unknown_s: 3000, rest_s: 540})],
      trend: [D("2026-10-27", {basking_s: 600, unknown_s: 3000,
              active_s: 60, rest_s: 540, basking_visits: 1})],
      timeline: [{ts: "2026-10-27T11:05:00-02:30", type: "zone_enter",
                  zone: "basking",
                  detail: "Entered the basking zone."}]}},
  history: {settings: {activity_enabled: true},
    behaviour: {zones_defined: ALLZ, hourly: ZERO_H,
      trend: [D("2026-10-26", {basking_s: 1800, unknown_s: 900}),
              D("2026-10-27", {unknown_s: 5880})],
      timeline: []}},
  unknown_only: {settings: {activity_enabled: true},
    behaviour: {zones_defined: ALLZ,
      hourly: [H(9, {unknown_s: 3600})],
      trend: [D("2026-10-27", {unknown_s: 3600})], timeline: []}},
  timeline_only: {settings: {activity_enabled: true},
    behaviour: {zones_defined: ALLZ, hourly: ZERO_H, trend: ZERO_T,
      timeline: [{ts: "2026-10-27T11:32:00-02:30", type: "zone_exit",
                  zone: "elsewhere",
                  detail: "Left the elsewhere zone."}]}},
  notes: {settings: {activity_enabled: true},
    behaviour: {zones_defined: {basking: true, hide: false,
                feed: false},
      hourly: ZERO_H, trend: ZERO_T, timeline: []}},
  no_rows: {settings: {activity_enabled: true},
    behaviour: {zones_defined: ALLZ, hourly: [], trend: [],
                timeline: []}},
  off_rows: {settings: {activity_enabled: false},
    behaviour: {zones_defined: ALLZ, hourly: ZERO_H, trend: ZERO_T,
                timeline: []}},
  visits_only: {settings: {activity_enabled: true},
    behaviour: {zones_defined: ALLZ, hourly: [H(10, {})],
      trend: [D("2026-10-27", {basking_visits: 1})], timeline: []}},
  rest_only: {settings: {activity_enabled: true},
    behaviour: {zones_defined: ALLZ,
      hourly: [H(9, {rest_s: 900, unknown_s: 100})],
      trend: [D("2026-10-27", {rest_s: 900, unknown_s: 100})],
      timeline: []}}
};
for (const name of Object.keys(scenarios)) {
  els["behaviour"] = {innerHTML: "",
    querySelectorAll: function() { return []; }};
  renderBehaviour(scenarios[name]);
  console.log("CASE " + name + ">>>" + els["behaviour"].innerHTML + "<<<");
}
"""


class PanelEmptyReportTests(unittest.TestCase):
    outputs = None

    @classmethod
    def setUpClass(cls):
        node = shutil.which("node")
        if node is None:
            cls.outputs = None
            return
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
        if proc.returncode != 0:
            raise AssertionError(proc.stdout + proc.stderr)
        cls.outputs = dict(re.findall(
            r"CASE (\w+)>>>(.*?)<<<", proc.stdout, re.S))

    def case(self, name):
        if self.outputs is None:
            self.skipTest("node not installed")
        return self.outputs[name]

    def test_empty_day_hides_whole_report(self):
        out = self.case("empty")
        self.assertNotIn("Today by hour", out)
        self.assertNotIn("days (minutes", out)
        self.assertNotIn("Timeline (newest first)", out)
        self.assertNotIn(":00 —", out)
        # All zones drawn, no notes owed: nothing renders at all.
        self.assertEqual(out, "")

    def test_basking_day_shows_report_unchanged(self):
        out = self.case("basking")
        self.assertIn("Today by hour", out)
        self.assertIn("basking 10.0", out)
        self.assertIn("Last 1 days", out)
        self.assertIn("active 1.0", out)
        self.assertIn("Timeline (newest first)", out)
        self.assertIn("zone_enter", out)

    def test_history_activity_shows_whole_report(self):
        # Today is empty but yesterday has basking time: the
        # whole report renders, today's zero rows included —
        # no partial hiding.
        out = self.case("history")
        self.assertIn("Today by hour", out)
        self.assertIn("00:00 —", out)
        self.assertIn("Last 2 days", out)
        self.assertIn("basking 30.0", out)

    def test_unknown_only_never_counts_as_activity(self):
        out = self.case("unknown_only")
        self.assertNotIn("Today by hour", out)
        self.assertNotIn("days (minutes", out)
        self.assertEqual(out, "")

    def test_timeline_alone_does_not_show_report(self):
        # The owner's screenshot shape: all counters zero plus
        # one zone_exit. Still an empty report.
        out = self.case("timeline_only")
        self.assertNotIn("Timeline (newest first)", out)
        self.assertNotIn("zone_exit", out)
        self.assertEqual(out, "")

    def test_zone_notes_stay_when_report_hidden(self):
        out = self.case("notes")
        self.assertIn("No Hide zone drawn", out)
        self.assertIn("No Feed zone drawn", out)
        self.assertNotIn("Today by hour", out)
        self.assertNotIn("days (minutes", out)

    def test_no_rows_message_unchanged(self):
        out = self.case("no_rows")
        self.assertIn("No behaviour history yet", out)

    def test_tracking_off_renders_as_before(self):
        out = self.case("off_rows")
        self.assertIn("Today by hour", out)
        self.assertIn("Last 2 days", out)

    def test_visits_count_as_activity(self):
        out = self.case("visits_only")
        self.assertIn("Last 1 days", out)

    def test_rest_time_counts_as_activity(self):
        out = self.case("rest_only")
        self.assertIn("Today by hour", out)
        self.assertIn("rest 15.0", out)


# ----------------------------------------------------------------
# Full-report surface: PanelState.full_report() with a stub
# tracker feeding behaviour_history() fixed rows.
# ----------------------------------------------------------------

class StubTracker:
    def __init__(self, hourly, trend, timeline,
                 basking_zone=(0.55, 0.05, 0.95, 0.45),
                 hide_zone=(0.02, 0.55, 0.30, 0.95),
                 feed_zone=(0.40, 0.60, 0.60, 0.95)):
        self._hourly = hourly
        self._trend = trend
        self._timeline = timeline
        self.basking_zone = basking_zone
        self.hide_zone = hide_zone
        self.feed_zone = feed_zone

    def hourly_summary(self, class_name):
        return list(self._hourly)

    def daily_trend(self, class_name, days=7):
        return list(self._trend)

    def timeline(self, class_name, limit=50):
        return list(self._timeline)


class FullReportEmptyTests(unittest.TestCase):
    def report(self, hourly, trend, timeline, settings=None, **zones):
        tracker = StubTracker(hourly, trend, timeline, **zones)
        state = PanelState(
            "camera.terrarium", "model", "/tmp",
            settings=(settings if settings is not None
                      else {"activity_enabled": True}),
            tracker=tracker)
        return state.full_report()

    def test_empty_day_hides_whole_report(self):
        report = self.report(ZERO_HOURLY, ZERO_TREND, [])
        self.assertIn("Behaviour history", report)
        self.assertNotIn("Today by hour", report)
        self.assertNotIn("days (minutes", report)
        self.assertNotIn("Timeline (newest first)", report)

    def test_basking_day_shows_report_unchanged(self):
        report = self.report(BASKING_HOURLY, BASKING_TREND,
                             BASKING_TIMELINE)
        self.assertIn("Today by hour", report)
        self.assertIn("basking 10.0", report)
        self.assertIn("Last 1 days", report)
        self.assertIn("Timeline (newest first)", report)
        self.assertIn("zone_enter", report)

    def test_history_activity_shows_whole_report(self):
        trend = [drow("2026-10-26", basking_s=1800.0, unknown_s=900.0),
                 drow("2026-10-27", unknown_s=5880.0)]
        report = self.report(ZERO_HOURLY, trend, [])
        self.assertIn("Today by hour", report)
        self.assertIn("00:00 —", report)
        self.assertIn("Last 2 days", report)
        self.assertIn("basking 30.0", report)

    def test_unknown_only_never_counts_as_activity(self):
        report = self.report([hrow(9, unknown_s=3600.0)],
                             [drow(unknown_s=3600.0)], [])
        self.assertNotIn("Today by hour", report)
        self.assertNotIn("days (minutes", report)

    def test_timeline_alone_does_not_show_report(self):
        report = self.report(ZERO_HOURLY, ZERO_TREND, EXIT_TIMELINE)
        self.assertNotIn("Timeline (newest first)", report)
        self.assertNotIn("Left the elsewhere zone", report)

    def test_zone_notes_stay_when_report_hidden(self):
        report = self.report(ZERO_HOURLY, ZERO_TREND, [],
                             hide_zone=None, feed_zone=None)
        self.assertIn("No Hide zone drawn", report)
        self.assertIn("No Feed zone drawn", report)
        self.assertNotIn("Today by hour", report)
        self.assertNotIn("days (minutes", report)

    def test_no_rows_message_unchanged(self):
        report = self.report([], [], [])
        self.assertIn("No behaviour history yet", report)

    def test_tracking_off_renders_as_before(self):
        report = self.report(ZERO_HOURLY, ZERO_TREND, [],
                             settings={"activity_enabled": False})
        self.assertIn("Today by hour", report)
        self.assertIn("Last 2 days", report)

    def test_visits_count_as_activity(self):
        report = self.report([hrow(10)], [drow(basking_visits=1)], [])
        self.assertIn("Last 1 days", report)

    def test_rest_time_counts_as_activity(self):
        report = self.report(
            [hrow(9, rest_s=900.0, unknown_s=100.0)],
            [drow(rest_s=900.0, unknown_s=100.0)], [])
        self.assertIn("Today by hour", report)
        self.assertIn("rest 15.0", report)


if __name__ == "__main__":
    unittest.main()
