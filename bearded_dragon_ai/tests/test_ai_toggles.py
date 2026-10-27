"""AI toggle switches consolidated into one Settings card (v1.12.28).

Narrowed scope: switches ONLY. The AI on/off switches that
used to live in other tabs — Learning (Teach -> Learn) and
Activity tracking (Presence -> Behaviour history) — now live in
one "AI toggles" card in Settings, and nowhere else. Auto-promote
(v1.12.53) joined the same card: it is a third switch, same
pattern (own toggle endpoint, own Supervisor options key, no
name attribute). Model choice (v1/v3 + Download), Kaggle
sign-in, and Prepare/Start/Approve buttons were NOT moved and
stay where they were. AI detection on/off is not a switch at
all: it is derived from the model choice ("None — motion only"
vs a model file), so there is no fourth switch to move.

Pins:
- Served static HTML (before <script>) contains neither
  toggle checkbox, but contains a pointer in each old spot.
- The Settings card builder in JS contains both toggles, with
  their old ids and old endpoints, and no name attribute, so
  a Settings save can never carry or clear them (fence intact).
- Toggle endpoints still persist via the Supervisor options
  path (activity) / sign-in-gated path (learn).
- Status texts stay in their old spots (Behaviour history
  on/off line, Learn cycle status line) — only switches moved.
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

USER = "exampleuser"
KEY = "FAKE-TEST-KEY-NOT-A-REAL-CREDENTIAL"


class AiTogglesCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(self.snaps)
        os.makedirs(self.uncertain)
        self.learn_state = os.path.join(self._tmp.name, "learn", "state.json")
        self.current = dict(DEFAULTS)
        self.current.update({"camera_entity": "camera.terrarium",
                             "scan_interval": 10,
                             "activity_enabled": False})
        self.calls = []
        self.writer = SelfConfigWriter(
            self.current, transport=self._transport,
            restart_scheduler=lambda delay, fn: None)
        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            settings=worker_main.panel_settings(self.current),
            settings_fields=settings_fields(),
            on_save=self.writer.save,
            learn_state_path=self.learn_state)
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

    def post(self, path, values):
        values = dict(values)
        values["token"] = self.state.form_token
        return self.fetch(path, method="POST",
                          data=urllib.parse.urlencode(values).encode("utf-8"))


class TestAiTogglesCard(AiTogglesCase):
    def _page(self):
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        text = body.decode("utf-8")
        html, js = text.split("<script>", 1)
        return html, js

    def test_old_spots_have_no_switches_but_have_pointers(self):
        html, js = self._page()
        self.assertNotIn('id="learn-enabled-toggle"', html)
        self.assertNotIn('id="activity-enabled-toggle"', html)
        self.assertIn("Settings", html)
        self.assertIn("AI toggles", html)
        # Status texts stay where they were (only switches moved).
        self.assertIn('id="activity-status-text"', html)
        self.assertIn('id="learn-status-text"', html)
        # Non-toggle AI controls stay where they were.
        self.assertIn('id="learn-signin-form"', html)
        self.assertIn('id="learn-prepare"', html)
        self.assertIn('id="learn-start"', html)
        # v1.12.34: the per-report Learn copy button is gone;
        # the Learn report is copied via the bundle. The
        # logging consolidation moved the bundle's controls
        # into Settings → Help & support (Copy support report).
        self.assertNotIn('id="learn-copy-report"', html)
        # The support button is script-built (Help & support
        # card), so it lives in the page's script half.
        self.assertIn('id="support-copy"', js)

    def test_settings_card_contains_both_switches(self):
        _html, js = self._page()
        self.assertIn("ai-toggles-card", js)
        self.assertIn("buildAiTogglesCard", js)
        self.assertIn("bindAiToggles", js)
        self.assertIn("renderAiToggles", js)
        self.assertEqual(js.count('id="learn-enabled-toggle"'), 1)
        self.assertEqual(js.count('id="activity-enabled-toggle"'), 1)
        self.assertIn("Learning on", js)
        self.assertIn("Activity tracking on", js)
        self.assertIn("api/learn/toggle", js)
        self.assertIn("api/activity/toggle", js)
        # Auto-promote (v1.12.53): third switch, same pattern.
        self.assertEqual(js.count('id="learn-auto-promote-toggle"'), 1)
        self.assertIn("Auto-promote on", js)
        self.assertIn("api/learn/auto-promote", js)
        # Not settings-form fields: no name attribute anywhere.
        self.assertNotIn('name="learn_enabled"', _html + js)
        self.assertNotIn('name="activity_enabled"', _html + js)
        self.assertNotIn('name="learn_auto_promote"', _html + js)
        # Model choice was NOT moved into the card: the card's
        # own HTML (between its innerHTML assignment and the
        # activitymsg line) contains no model chooser.
        card_html = js.split('card.innerHTML =', 1)[1].split(
            '<p class="sub" id="activitymsg"></p>', 1)[0]
        self.assertNotIn("model_path", card_html)
        self.assertNotIn("modeldownload", card_html)

    def test_activity_toggle_endpoint_still_persists(self):
        code, body = self.post("/api/activity/toggle",
                               {"activity_enabled": "true"})
        self.assertEqual(code, 200, body)
        opts = [pl for _m, p, pl in self.calls if p.endswith("/options")]
        self.assertTrue(opts[-1]["options"]["activity_enabled"])
        code, body = self.fetch("/api/status")
        self.assertTrue(json.loads(body)["settings"]["activity_enabled"])

    def test_learn_toggle_endpoint_still_gated_and_persists(self):
        code, _body = self.post("/api/learn/toggle",
                                {"learn_enabled": "true"})
        self.assertEqual(code, 400)  # no sign-in yet: refused, writes nothing
        code, body = self.post("/api/learn/signin",
                               {"learn_kaggle_username": USER,
                                "learn_kaggle_api_key": KEY})
        self.assertEqual(code, 200, body)
        code, body = self.post("/api/learn/toggle",
                               {"learn_enabled": "true"})
        self.assertEqual(code, 200, body)
        opts = [pl for _m, p, pl in self.calls if p.endswith("/options")]
        self.assertTrue(opts[-1]["options"]["learn_enabled"])
        code, body = self.fetch("/api/learn/status")
        self.assertTrue(json.loads(body)["enabled"])


if __name__ == "__main__":
    unittest.main()
