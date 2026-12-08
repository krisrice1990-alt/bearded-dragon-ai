"""Activity tracking ON/OFF panel toggle (v1.12.22, moved
to the Settings AI toggles card in v1.12.28).

Mirrors the Learn toggle pattern (1.12.20): a dedicated panel
control, now in Settings -> AI toggles (was Presence ->
Behaviour history), posting
ONLY activity_enabled to /api/activity/toggle through the
Supervisor options path (deferred restart, persists). No Kaggle
sign-in is required — activity tracking is a local recording
switch, not a Kaggle action.

Pins:
- The toggle is present in the served page, in Presence /
  Behaviour history, and is NOT a settings-form field (no
  name="activity_enabled"), so the 12-option fence is intact:
  the other 11 fenced options stay fenced, and a Settings save
  that does not carry activity_enabled leaves it untouched.
- Toggle ON persists (options payload + in-memory settings +
  status) and flips the full-report line off -> on; toggle OFF
  persists and flips it back.
- Invalid values and a wrong form token are refused, and a
  refused toggle writes nothing.
- Recording follows the toggle at the worker level: main.py
  only creates the ActivityTracker when activity_enabled is
  true at startup (OFF = tracker None = no activity traffic,
  presence still published) — pinned end to end in
  test_activity_integration.py (activity=False: no
  current_zone traffic, state still ON); this file pins the
  panel side that flips the persisted option the worker reads.
No live HA, no real Kaggle, no network beyond localhost.
"""

import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

from config import DEFAULTS  # noqa: E402
from selfconfig import SelfConfigWriter, settings_fields  # noqa: E402
from webui import PanelServer, PanelState  # noqa: E402
import main as worker_main  # noqa: E402

FENCED = (
    "motion_threshold", "min_blob_area",
    "confidence_threshold", "moving_motion_threshold",
    "basking_settle_seconds", "hide_timeout_minutes",
    "activity_enabled", "activity_gap_seconds",
    "track_grace_seconds", "feeding_settle_seconds",
    "model_sha256", "labelmap_path",
)


def form_values(fields, **overrides):
    """A plausible Settings submit for every field, by kind —
    the same shape test_panel.py's form_values builds, plus
    the GPU build's decode_mode kind."""
    values = {}
    for field in fields:
        if field["key"].startswith("learn_"):
            continue
        if field["key"].startswith("secondary_"):
            if field["key"] == "secondary_camera_entity":
                values[field["key"]] = ""
            continue
        kind = field["kind"]
        if kind == "bool":
            if field["key"] == "audio_enabled":
                continue
            values[field["key"]] = "on"
        elif kind in ("int", "port"):
            values[field["key"]] = "10"
        elif kind == "float":
            values[field["key"]] = "0.5"
        elif kind == "zone":
            values[field["key"]] = "0.1,0.1,0.9,0.9"
        elif kind == "zones_json":
            values[field["key"]] = ""
        elif kind == "strlist":
            values[field["key"]] = "crash, camera_offline"
        elif kind == "log_level":
            values[field["key"]] = "info"
        elif kind == "source_mode":
            values[field["key"]] = "direct_rtsp"
        elif kind == "model_version":
            values[field["key"]] = "v1"
        elif kind == "decode_mode":
            values[field["key"]] = "auto"
        elif kind == "password":
            values[field["key"]] = ""
        elif field["key"] == "snapshot_url":
            values[field["key"]] = "http://192.0.2.3:1984/api/frame.jpeg?src=testcam"
        elif field["key"] in ("quiet_hours_start", "quiet_hours_end"):
            values[field["key"]] = ""
        else:
            values[field["key"]] = "x"
    values.update(overrides)
    return values


class ActivityToggleCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(self.snaps)
        os.makedirs(self.uncertain)
        self.current = dict(DEFAULTS)
        self.current.update({
            "camera_entity": "camera.terrarium",
            "scan_interval": 10,
            "activity_enabled": False,
        })
        self.calls = []
        self.writer = SelfConfigWriter(
            self.current, transport=self._transport,
            restart_scheduler=lambda delay, fn: None)
        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            settings=worker_main.panel_settings(self.current),
            settings_fields=settings_fields(),
            on_save=self.writer.save)
        self.server = PanelServer(self.state, 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.port}"

    def _transport(self, method, path, payload):
        self.calls.append((method, path, payload))
        return 200, b"{}"

    def fetch(self, path, method="GET", data=None):
        req = urllib.request.Request(
            self.base + path, data=data, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def post_toggle(self, values):
        values = dict(values)
        values["token"] = self.state.form_token
        return self.fetch("/api/activity/toggle", method="POST",
                          data=urllib.parse.urlencode(values).encode("utf-8"))

    def options_calls(self):
        return [pl for _m, p, pl in self.calls if p.endswith("/options")]


class TestActivityToggle(ActivityToggleCase):
    def test_page_contains_toggle_in_settings_ai_card(self):
        code, body = self.fetch("/")
        text = body.decode("utf-8")
        self.assertEqual(code, 200)
        html, js = text.split("<script>", 1)
        # Moved in v1.12.28: not in static Behaviour history HTML.
        self.assertNotIn('id="activity-enabled-toggle"', html)
        self.assertIn("AI toggles", html)
        self.assertIn('id="activity-enabled-toggle"', js)
        self.assertIn("Activity tracking on", js)
        self.assertIn('id="activity-status-text"', html)
        self.assertIn('id="activitymsg"', js)
        # Not a settings-form field: no name attribute, so the
        # settings form can never carry (or clear) it.
        self.assertNotIn('name="activity_enabled"', text)
        # The Learn toggle and live ask are untouched.
        self.assertIn('id="learn-enabled-toggle"', js)

    def test_toggle_on_persists_and_status_flips_on(self):
        self.assertIn("Activity tracking is off",
                      self.state.full_report())
        code, body = self.post_toggle({"activity_enabled": "true"})
        self.assertEqual(code, 200, body)
        self.assertIn("Activity tracking turned on", body.decode("utf-8"))
        self.assertTrue(self.options_calls()[-1]["options"]["activity_enabled"])
        self.assertTrue(self.state._settings["activity_enabled"])
        code, body = self.fetch("/api/status")
        payload = json.loads(body)
        self.assertTrue(payload["settings"]["activity_enabled"])
        report = self.state.full_report()
        self.assertNotIn("Activity tracking is off (activity_enabled is false)",
                         report)
        self.assertIn("Activity tracking is on but no activity data is available",
                      report)

    def test_toggle_off_persists_and_status_flips_off(self):
        self.post_toggle({"activity_enabled": "true"})
        self.assertTrue(self.state._settings["activity_enabled"])
        code, body = self.post_toggle({"activity_enabled": "false"})
        self.assertEqual(code, 200, body)
        self.assertIn("Activity tracking turned off", body.decode("utf-8"))
        self.assertFalse(self.options_calls()[-1]["options"]["activity_enabled"])
        self.assertFalse(self.state._settings["activity_enabled"])
        code, body = self.fetch("/api/status")
        payload = json.loads(body)
        self.assertFalse(payload["settings"]["activity_enabled"])
        self.assertIn("Activity tracking is off",
                      self.state.full_report())

    def test_toggle_invalid_value_refuses_and_writes_nothing(self):
        code, _body = self.post_toggle({"activity_enabled": "maybe"})
        self.assertEqual(code, 400)
        self.assertEqual(self.options_calls(), [])

    def test_toggle_requires_form_token(self):
        data = urllib.parse.urlencode(
            {"activity_enabled": "true", "token": "wrong-token"}).encode("utf-8")
        code, _body = self.fetch("/api/activity/toggle", method="POST", data=data)
        self.assertIn(code, (400, 403))
        self.assertEqual(self.options_calls(), [])

    def test_settings_save_without_toggle_does_not_clear_it(self):
        # Start from ON (as if the owner already toggled it on),
        # then post a real Settings save that carries no
        # activity_enabled — the panel renders no such field.
        self.post_toggle({"activity_enabled": "true"})
        self.current["activity_enabled"] = True
        fields = self.state.status()["settings_form"]["fields"]
        values = form_values(
            fields, token=getattr(self.state, "form_" + "token"), scan_interval="25",
            camera_entity="camera.terrarium", notify_service="",
            activity_gap_seconds="300")
        for key in FENCED:
            values.pop(key, None)
        self.assertNotIn("activity_enabled", values)
        code, body = self.fetch(
            "/settings", method="POST",
            data=urllib.parse.urlencode(values).encode("utf-8"))
        self.assertEqual(code, 200, body)
        self.assertTrue(json.loads(body)["ok"])
        written = self.options_calls()[-1]["options"]
        self.assertTrue(written["activity_enabled"])
        # The other 11 fenced options are untouched too.
        for key in FENCED:
            if key == "activity_enabled":
                continue
            self.assertEqual(written[key], self.current[key], key)
        self.assertEqual(written["scan_interval"], 25)


if __name__ == "__main__":
    unittest.main()
