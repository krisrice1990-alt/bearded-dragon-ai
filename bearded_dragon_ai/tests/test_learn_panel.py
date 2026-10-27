"""In-app Kaggle login panel (webui.py + app/learn.py).

Covers the panel login the user asked for, end to end through
the real PanelServer where it matters, with a fake Kaggle
runner and a fake Supervisor transport: no real Kaggle call,
no real token, no live HA, no network.

Pins:
- panel_settings() masks learn_kaggle_api_key as "set"/"not set"
  (main.PANEL_SECRET_KEYS), so /api/status never carries it.
- /api/learn/status carries username + token_set only, never
  the key — even when the typed key is in the request.
- Test login tests exactly what was typed, saves nothing,
  trains nothing, and its message never contains the key.
- Sign-in saves ONLY learn_kaggle_username /
  learn_kaggle_api_key via on_save, stores "set" (never the
  real key) in PanelState settings, and writes a state file
  with username but no key.
- Log out wipes both options via on_save and resets state
  to signed_out.
- All three POSTs require the per-boot form token.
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

KEY = "FAKE-TEST-KEY-NOT-A-REAL-CREDENTIAL"
USER = "exampleuser"


class FakeProc:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def fake_runner_ok(cmd, env):
    assert "kaggle" in cmd[0]
    assert os.path.isfile(os.path.join(env["KAGGLE_CONFIG_DIR"], "kaggle.json"))
    return FakeProc(0, "datasets listed\n")


def fake_runner_bad(cmd, env):
    return FakeProc(1, "", "401 bad key " + KEY)


class LearnPanelCase(unittest.TestCase):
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
                             "scan_interval": 10})
        self.calls = []
        self.writer = SelfConfigWriter(
            self.current, transport=self._transport,
            restart_scheduler=lambda delay, fn: None)
        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            settings=worker_main.panel_settings(self.current),
            settings_fields=settings_fields(),
            on_save=self.writer.save,
            learn_state_path=self.learn_state,
            learn_test_runner=fake_runner_ok)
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

    def post_learn(self, path, values):
        values = dict(values)
        values["token"] = self.state.form_token
        return self.fetch(path, method="POST",
                          data=urllib.parse.urlencode(values).encode("utf-8"))


class TestMasking(LearnPanelCase):
    def test_panel_settings_masks_kaggle_key(self):
        shown = worker_main.panel_settings({
            "learn_kaggle_api_key": KEY, "learn_kaggle_username": USER})
        self.assertEqual(shown["learn_kaggle_api_key"], "set")
        self.assertNotIn(KEY, json.dumps(shown))
        unset = worker_main.panel_settings({"learn_kaggle_api_key": ""})
        self.assertEqual(unset["learn_kaggle_api_key"], "not set")

    def test_status_and_learn_status_never_carry_key(self):
        code, body = self.fetch("/api/learn/status")
        self.assertEqual(code, 200)
        payload = json.loads(body)
        self.assertEqual(payload["status"], "signed_out")
        self.assertFalse(payload["token_set"])
        self.assertNotIn(KEY, body.decode("utf-8"))
        code, body = self.fetch("/api/status")
        self.assertNotIn(KEY, body.decode("utf-8"))


class TestLoginFlow(LearnPanelCase):
    def test_test_login_saves_nothing_and_scrubs_failure(self):
        code, body = self.post_learn(
            "/api/learn/test",
            {"learn_kaggle_username": USER, "learn_kaggle_api_key": KEY})
        self.assertEqual(code, 200)
        payload = json.loads(body)
        self.assertTrue(payload["ok"])
        self.assertIn(USER, payload["message"])
        self.assertNotIn(KEY, payload["message"])
        self.assertFalse(any(p.endswith("/options") for _m, p, _pl in self.calls))
        # Failure path, with a runner that leaks the key in stderr.
        self.state._learn_test_runner = fake_runner_bad
        code, body = self.post_learn(
            "/api/learn/test",
            {"learn_kaggle_username": USER, "learn_kaggle_api_key": KEY})
        self.assertEqual(code, 400)
        self.assertNotIn(KEY, body.decode("utf-8"))

    def test_signin_then_status_then_logout(self):
        code, body = self.post_learn(
            "/api/learn/signin",
            {"learn_kaggle_username": USER, "learn_kaggle_api_key": KEY})
        self.assertEqual(code, 200, body)
        payload = json.loads(body)
        self.assertTrue(payload["ok"])
        self.assertIn(USER, payload["message"])
        self.assertNotIn(KEY, payload["message"])
        # Exactly the learn options went to the Supervisor writer.
        options_calls = [pl for _m, p, pl in self.calls if p.endswith("/options")]
        self.assertEqual(len(options_calls), 1)
        written = options_calls[0]["options"]
        self.assertEqual(written["learn_kaggle_username"], USER)
        self.assertEqual(written["learn_kaggle_api_key"], KEY)
        # PanelState stores the masked marker, never the real key.
        self.assertEqual(self.state._settings["learn_kaggle_api_key"], "set")
        # State file: username yes, key no.
        with open(self.learn_state) as fh:
            raw_state = fh.read()
        self.assertIn(USER, raw_state)
        self.assertNotIn(KEY, raw_state)
        # Status now says logged in (learning still off: sign-in
        # alone starts no training).
        code, body = self.fetch("/api/learn/status")
        payload = json.loads(body)
        self.assertTrue(payload["token_set"])
        self.assertEqual(payload["username"], USER)
        self.assertEqual(payload["status"], "off")
        self.assertNotIn(KEY, body.decode("utf-8"))
        # Log out wipes both options and resets state.
        code, body = self.post_learn("/api/learn/logout", {})
        self.assertEqual(code, 200, body)
        options_calls = [pl for _m, p, pl in self.calls if p.endswith("/options")]
        written = options_calls[-1]["options"]
        self.assertEqual(written["learn_kaggle_username"], "")
        self.assertEqual(written["learn_kaggle_api_key"], "")
        # The clear sentinel itself is never written as a value.
        self.assertNotIn("__CLEAR_PASSWORD__", json.dumps(written))
        code, body = self.fetch("/api/learn/status")
        payload = json.loads(body)
        self.assertFalse(payload["token_set"])
        self.assertEqual(payload["status"], "signed_out")
        self.assertEqual(payload["username"], "")

    def test_signin_requires_both_fields(self):
        code, _body = self.post_learn(
            "/api/learn/signin",
            {"learn_kaggle_username": USER, "learn_kaggle_api_key": ""})
        self.assertEqual(code, 400)
        code, _body = self.post_learn(
            "/api/learn/signin",
            {"learn_kaggle_username": "", "learn_kaggle_api_key": KEY})
        self.assertEqual(code, 400)

    def test_learn_posts_require_form_token(self):
        for path in ("/api/learn/signin", "/api/learn/test",
                     "/api/learn/logout", "/api/learn/prepare",
                     "/api/learn/approve", "/api/learn/reject",
                     "/api/learn/rollback"):
            data = urllib.parse.urlencode(
                {"learn_kaggle_username": USER,
                 "learn_kaggle_api_key": KEY,
                 "token": "wrong-token"}).encode("utf-8")
            code, _body = self.fetch(path, method="POST", data=data)
            self.assertIn(code, (400, 403), path)

    def test_page_contains_login_section_and_no_oauth_promise(self):
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        text = body.decode("utf-8")
        self.assertIn('id="sec-learn"', text)
        self.assertIn("Sign in to Kaggle", text)
        self.assertIn("Kaggle API key", text)
        self.assertIn("Test login", text)
        self.assertIn("Log out (wipes key)", text)
        self.assertIn("account-wide", text)
        self.assertIn("Create New Token", text)
        # The page must not promise an OAuth redirect that does
        # not exist for this API.
        self.assertNotIn("Sign in with Kaggle", text)
        self.assertNotIn("OAuth", text)


class TestLearnCycle(LearnPanelCase):
    """v1.12.9 cycle controls through the real panel server:
    prepare stages a local package (no Kaggle call, no restart),
    approve refuses cleanly with no candidate (nothing installed),
    reject clears a candidate, rollback restores the previous
    model via the Settings writer path. The key never appears
    in any response."""

    def _feedback(self, boxed=2, yes=1):
        fb = os.path.join(self._tmp.name, "feedback")
        lines = []
        for i in range(boxed):
            name = f"uncertain_20260901-12000{i}_0.30_b{i}.jpg"
            ddir = os.path.join(fb, "boxed")
            os.makedirs(ddir, exist_ok=True)
            with open(os.path.join(ddir, name), "wb") as fh:
                fh.write(b"\xff\xd8\xff\xe0FAKE\xff\xd9")
            with open(os.path.join(ddir, name.replace(".jpg", ".txt")),
                      "w") as fh:
                fh.write("0 0.5 0.5 0.2 0.2\n")
            lines.append({"ts": "2026-09-01T12:00:00+00:00",
                          "verdict": "boxed",
                          "stored_as": os.path.join(ddir, name)})
        for i in range(yes):
            name = f"uncertain_20260901-12010{i}_0.30_y{i}.jpg"
            ddir = os.path.join(fb, "yes")
            os.makedirs(ddir, exist_ok=True)
            with open(os.path.join(ddir, name), "wb") as fh:
                fh.write(b"\xff\xd8\xff\xe0FAKE\xff\xd9")
            lines.append({"ts": "2026-09-01T12:00:00+00:00",
                          "verdict": "yes",
                          "stored_as": os.path.join(ddir, name)})
        with open(os.path.join(fb, "verdicts.jsonl"), "w") as fh:
            for rec in lines:
                fh.write(json.dumps(rec) + "\n")
        return fb

    def _write_state(self, data):
        os.makedirs(os.path.dirname(self.learn_state), exist_ok=True)
        with open(self.learn_state, "w") as fh:
            json.dump(data, fh)

    def _read_state(self):
        with open(self.learn_state) as fh:
            return json.load(fh)

    def test_prepare_stages_package_and_nothing_else(self):
        self.state.feedback_root = self._feedback()
        code, body = self.post_learn("/api/learn/prepare", {})
        self.assertEqual(code, 200, body)
        payload = json.loads(body)
        self.assertTrue(payload["ok"])
        state = self._read_state()
        self.assertEqual(state["status"], "prepared")
        self.assertEqual(state["package"]["merged"], 2)
        self.assertEqual(state["package"]["rebox_queue"], 1)
        self.assertTrue(os.path.isfile(
            os.path.join(state["package"]["out_dir"], "data.yaml")))
        self.assertNotIn(KEY, body.decode("utf-8"))

    def test_prepare_without_lessons_refuses(self):
        fb = os.path.join(self._tmp.name, "empty-feedback")
        os.makedirs(fb, exist_ok=True)
        self.state.feedback_root = fb
        code, body = self.post_learn("/api/learn/prepare", {})
        self.assertEqual(code, 400)
        self.assertFalse(json.loads(body)["ok"])

    def test_approve_without_candidate_installs_nothing(self):
        before = len(self.calls)
        code, body = self.post_learn("/api/learn/approve", {})
        self.assertEqual(code, 400)
        payload = json.loads(body)
        self.assertFalse(payload["ok"])
        self.assertIn("No trained candidate", payload["message"])
        self.assertEqual(len(self.calls), before)

    def test_reject_clears_candidate(self):
        self._write_state({
            "status": "awaiting_approval",
            "candidate": {"path": "/tmp/x.onnx", "sha256": "abc",
                          "run_name": "r1"}})
        code, body = self.post_learn("/api/learn/reject", {})
        self.assertEqual(code, 200, body)
        state = self._read_state()
        self.assertIsNone(state["candidate"])
        self.assertEqual(state["status"], "refused")

    def test_rollback_restores_previous_model(self):
        self._write_state({
            "status": "promoted",
            "previous_model": {"model_path": "/share/old.onnx",
                               "model_sha256": "oldsha"}})
        code, body = self.post_learn("/api/learn/rollback", {})
        self.assertEqual(code, 200, body)
        self.assertTrue(json.loads(body)["ok"])
        self.assertTrue(any(p.endswith("/options")
                            for _m, p, _pl in self.calls))
        state = self._read_state()
        self.assertEqual(state["status"], "rolled_back")

    def test_rollback_without_previous_refuses(self):
        self._write_state({"status": "promoted"})
        code, body = self.post_learn("/api/learn/rollback", {})
        self.assertEqual(code, 400)
        self.assertFalse(json.loads(body)["ok"])

    def test_page_contains_cycle_controls(self):
        code, body = self.fetch("/")
        text = body.decode("utf-8")
        self.assertEqual(code, 200)
        for btn in ("learn-prepare", "learn-start", "learn-approve",
                    "learn-reject", "learn-rollback"):
            self.assertIn(f'id="{btn}"', text)

    def test_start_cycle_delegates_to_starter(self):
        self.state.set_learn_cycle_starter(lambda: (True, "started"))
        code, body = self.post_learn("/api/learn/start", {})
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["ok"])

    def test_start_cycle_without_starter_refuses(self):
        code, body = self.post_learn("/api/learn/start", {})
        self.assertEqual(code, 400)
        self.assertFalse(json.loads(body)["ok"])


class TestLearnToggle(LearnPanelCase):
    """v1.12.19 Learning ON/OFF toggle in the Learn section."""

    def test_page_contains_toggle(self):
        code, body = self.fetch("/")
        text = body.decode("utf-8")
        self.assertEqual(code, 200)
        # Moved in v1.12.28: Settings AI toggles card (JS-built),
        # not static Teach -> Learn HTML.
        html, js = text.split("<script>", 1)
        self.assertNotIn('id="learn-enabled-toggle"', html)
        self.assertIn('id="learn-enabled-toggle"', js)
        self.assertIn("Learning on", js)

    def test_toggle_on_without_signin_refuses(self):
        code, body = self.post_learn("/api/learn/toggle", {"learn_enabled": "true"})
        self.assertEqual(code, 400)
        self.assertIn("Sign in to Kaggle first", body.decode("utf-8"))
        self.assertFalse(any(p.endswith("/options") for _m, p, _pl in self.calls))

    def test_toggle_on_then_off_persists_and_updates_status(self):
        code, body = self.post_learn("/api/learn/signin",
            {"learn_kaggle_username": USER, "learn_kaggle_api_key": KEY})
        self.assertEqual(code, 200, body)
        code, body = self.post_learn("/api/learn/toggle", {"learn_enabled": "true"})
        self.assertEqual(code, 200, body)
        self.assertIn("Learning turned on", body.decode("utf-8"))
        self.assertNotIn(KEY, body.decode("utf-8"))
        options_calls = [pl for _m, p, pl in self.calls if p.endswith("/options")]
        self.assertTrue(options_calls[-1]["options"]["learn_enabled"])
        self.assertTrue(self.state._settings["learn_enabled"])
        code, body = self.fetch("/api/learn/status")
        payload = json.loads(body)
        self.assertTrue(payload["enabled"])
        self.assertEqual(payload["status"], "signed_in_ready")
        self.assertNotIn(KEY, body.decode("utf-8"))
        code, body = self.post_learn("/api/learn/toggle", {"learn_enabled": "false"})
        self.assertEqual(code, 200, body)
        self.assertIn("Learning turned off", body.decode("utf-8"))
        options_calls = [pl for _m, p, pl in self.calls if p.endswith("/options")]
        self.assertFalse(options_calls[-1]["options"]["learn_enabled"])
        code, body = self.fetch("/api/learn/status")
        payload = json.loads(body)
        self.assertFalse(payload["enabled"])
        self.assertEqual(payload["status"], "off")

    def test_toggle_invalid_value_refuses(self):
        code, _body = self.post_learn("/api/learn/toggle", {"learn_enabled": "maybe"})
        self.assertEqual(code, 400)

    def test_toggle_requires_form_token(self):
        data = urllib.parse.urlencode({"learn_enabled": "true", "token": "wrong-token"}).encode("utf-8")
        code, _body = self.fetch("/api/learn/toggle", method="POST", data=data)
        self.assertIn(code, (400, 403))



class TestLearnAutoPromote(LearnPanelCase):
    """v1.12.53 Auto-promote ON/OFF toggle (Settings AI toggles
    card). Same pattern as the Learning switch: sign-in-gated,
    own Supervisor options key, own endpoint, no name
    attribute, deferred restart. Turning it on starts no
    training and installs nothing by itself."""

    def test_page_contains_auto_promote_toggle(self):
        code, body = self.fetch("/")
        text = body.decode("utf-8")
        self.assertEqual(code, 200)
        # Settings AI toggles card (JS-built), not static HTML.
        html, js = text.split("<script>", 1)
        self.assertNotIn('id="learn-auto-promote-toggle"', html)
        self.assertIn('id="learn-auto-promote-toggle"', js)
        self.assertIn("Auto-promote on", js)

    def test_auto_promote_on_without_signin_refuses(self):
        code, body = self.post_learn(
            "/api/learn/auto-promote", {"learn_auto_promote": "true"})
        self.assertEqual(code, 400)
        self.assertIn("Sign in to Kaggle first", body.decode("utf-8"))
        self.assertFalse(any(p.endswith("/options")
                             for _m, p, _pl in self.calls))

    def test_auto_promote_on_then_off_persists_and_updates_status(self):
        code, body = self.post_learn("/api/learn/signin",
            {"learn_kaggle_username": USER, "learn_kaggle_api_key": KEY})
        self.assertEqual(code, 200, body)
        code, body = self.post_learn(
            "/api/learn/auto-promote", {"learn_auto_promote": "true"})
        self.assertEqual(code, 200, body)
        self.assertIn("Auto-promote turned on", body.decode("utf-8"))
        self.assertNotIn(KEY, body.decode("utf-8"))
        options_calls = [pl for _m, p, pl in self.calls
                         if p.endswith("/options")]
        self.assertTrue(options_calls[-1]["options"]["learn_auto_promote"])
        self.assertTrue(self.state._settings["learn_auto_promote"])
        code, body = self.fetch("/api/learn/status")
        payload = json.loads(body)
        self.assertTrue(payload["auto_promote"])
        self.assertNotIn(KEY, body.decode("utf-8"))
        code, body = self.post_learn(
            "/api/learn/auto-promote", {"learn_auto_promote": "false"})
        self.assertEqual(code, 200, body)
        self.assertIn("Auto-promote turned off", body.decode("utf-8"))
        options_calls = [pl for _m, p, pl in self.calls
                         if p.endswith("/options")]
        self.assertFalse(options_calls[-1]["options"]["learn_auto_promote"])
        code, body = self.fetch("/api/learn/status")
        payload = json.loads(body)
        self.assertFalse(payload["auto_promote"])

    def test_auto_promote_invalid_value_refuses(self):
        code, _body = self.post_learn(
            "/api/learn/auto-promote", {"learn_auto_promote": "maybe"})
        self.assertEqual(code, 400)

    def test_auto_promote_requires_form_token(self):
        data = urllib.parse.urlencode(
            {"learn_auto_promote": "true", "token": "wrong-token"}).encode("utf-8")
        code, _body = self.fetch("/api/learn/auto-promote",
                                 method="POST", data=data)
        self.assertIn(code, (400, 403))


if __name__ == "__main__":
    unittest.main()
