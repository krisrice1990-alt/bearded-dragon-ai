"""Kaggle nightly Learn, fully automatic (v1.12.53).

Covers, offline, with fake Kaggle runners and fake Supervisor
transports only — no real Kaggle call, no real token, no live
HA, no network beyond localhost:
- Nightly morning record (learn.py): shapes + plain-language
  text for installed / held / refused / failed / skipped;
  public_state carries it (never the key); a restart-mid-cycle
  still gets its "interrupted by restart" record.
- Nightly runner (Worker._learn_nightly_check): only when
  learning is on, signed in, AND Auto-promote is on; at most
  one attempt per calendar day; nights with no new lessons
  skip quietly (no GPU run) and record "skipped"; never a
  second cycle while one runs; a refused start clears the
  pending flag; nothing here breaks detection.
- Auto-promote (Worker._run_learn_cycle completion): a clean
  PASS gate installs through the panel's existing approve
  path (same checks, new versioned file, old model kept);
  FAIL / NEEDS_HUMAN_REVIEW never installs; a manual cycle
  auto-promotes too when the switch is on, but writes no
  nightly record; auto-promote off mid-cycle holds the
  candidate; no panel means no install.
- Auto-promote switch (panel): Settings AI toggles card
  checkbox + /api/learn/auto-promote endpoint, sign-in-gated
  like the Learning switch; learn_status carries it; the
  nightly record shows in the panel Learn section and in
  both diagnostics reports.
"""

import datetime
import hashlib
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

import learn  # noqa: E402
import kaggle_cycle  # noqa: E402
from config import DEFAULTS  # noqa: E402
from selfconfig import SelfConfigWriter, settings_fields  # noqa: E402
from webui import PanelServer, PanelState  # noqa: E402
import main as worker_main  # noqa: E402

FAKE_JPG = b"\xff\xd8\xff\xe0FAKE-JPEG-FOR-TESTING\xff\xd9"
USER = "exampleuser"
KEY = "FAKE-TEST-KEY-NOT-A-REAL-CREDENTIAL"
DAY = datetime.date(2026, 10, 26)
RUN = "animal-detector-train-20261026-2lessons"


class NightlyRecordCase(unittest.TestCase):
    """learn.py: the dated morning record itself."""

    def test_record_nightly_all_outcomes(self):
        cases = {
            "installed": ("merged-" + RUN, "new model installed"),
            "held": ("needs a human review", "held for your review"),
            "refused": ("test_map50 regressed", "refused"),
            "failed": ("kernel failed", "nightly Learn failed"),
            "skipped": ("no new lessons", "skipped"),
        }
        for outcome, (detail, words) in cases.items():
            state = learn.default_state()
            state["nightly_pending"] = True
            state = learn.record_nightly(state, outcome, detail, "2026-10-26")
            rec = state["nightly"]
            self.assertEqual(rec["date"], "2026-10-26")
            self.assertEqual(rec["outcome"], outcome)
            self.assertEqual(rec["detail"], detail)
            self.assertIn("2026-10-26", rec["text"])
            self.assertIn(words, rec["text"])
            self.assertFalse(state["nightly_pending"])

    def test_nightly_text_empty_without_record(self):
        self.assertEqual(learn.nightly_text(None), "")
        self.assertEqual(learn.nightly_text({}), "")
        self.assertEqual(learn.nightly_text({"outcome": "installed"}), "")

    def test_public_state_includes_nightly_not_pending(self):
        state = learn.default_state()
        state = learn.record_nightly(
            state, "installed", "merged-" + RUN, "2026-10-26")
        state["last_nightly_date"] = "2026-10-26"
        state["nightly_pending"] = True  # must never leak to the panel
        pub = learn.public_state(state)
        self.assertEqual(pub["nightly"]["outcome"], "installed")
        self.assertEqual(pub["last_nightly_date"], "2026-10-26")
        self.assertNotIn("nightly_pending", pub)
        self.assertNotIn(KEY, json.dumps(pub))

    def test_clear_stale_cycle_writes_nightly_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "learn", "state.json")
            state = learn.load_state(path)
            state["cycle_running"] = True
            state["status"] = "training"
            state["nightly_pending"] = True
            state["last_nightly_date"] = "2026-10-26"
            learn.save_state(path, state)
            self.assertTrue(learn.clear_stale_cycle(path))
            cleared = learn.load_state(path)
            self.assertEqual(cleared["status"], "failed")
            self.assertEqual(cleared["nightly"]["outcome"], "failed")
            self.assertEqual(cleared["nightly"]["detail"],
                             "interrupted by restart")
            self.assertEqual(cleared["nightly"]["date"], "2026-10-26")
            self.assertFalse(cleared["nightly_pending"])

    def test_clear_stale_cycle_without_pending_writes_no_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "learn", "state.json")
            state = learn.load_state(path)
            state["cycle_running"] = True
            state["status"] = "training"
            learn.save_state(path, state)
            self.assertTrue(learn.clear_stale_cycle(path))
            cleared = learn.load_state(path)
            self.assertIsNone(cleared["nightly"])

    def test_promoted_model_survives_reload(self):
        # v1.12.53 regression: learn_approve wrote promoted_model
        # but default_state lacked the key, so load_state dropped
        # it on every reload — the promoted model vanished after
        # a restart and the nightly record could not name it.
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "learn", "state.json")
            state = learn.load_state(path)
            state["promoted_model"] = {
                "model_path": "/x/retrained-y.onnx",
                "model_sha256": "abc", "classes": ["bearded_dragon"],
                "model_version": "merged-y"}
            learn.save_state(path, state)
            reloaded = learn.load_state(path)
            self.assertEqual(
                reloaded["promoted_model"]["model_version"], "merged-y")


class NightlyRunnerCase(unittest.TestCase):
    """Worker._learn_nightly_check: gating, once-a-day, skip."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = self._tmp.name
        self.feedback = os.path.join(self.base, "feedback")
        os.makedirs(self.feedback)
        self.state_path = os.path.join(self.base, "learn", "state.json")
        self._orig_state_path = learn.DEFAULT_STATE_PATH
        learn.DEFAULT_STATE_PATH = self.state_path
        self.addCleanup(
            lambda: setattr(learn, "DEFAULT_STATE_PATH",
                            self._orig_state_path))
        self.worker = worker_main.Worker.__new__(worker_main.Worker)
        self.worker.panel = None
        self.start_calls = []
        self.worker.start_learn_cycle = self._stub_start

    def _stub_start(self, nightly=False):
        self.start_calls.append(nightly)
        return True, "started (stub)"

    def _config(self, **over):
        cfg = {"learn_enabled": True,
               "learn_kaggle_username": USER,
               "learn_kaggle_api_key": KEY,
               "learn_auto_promote": True,
               "feedback_root": self.feedback,
               "learn_trigger_min_new": 2,
               "learn_trigger_min_boxed": 2,
               "learn_trigger_min_days": 1,
               "learn_time_cap_days": 90}
        cfg.update(over)
        return cfg

    def _feedback(self, boxed=2):
        lines = []
        for i in range(boxed):
            name = f"uncertain_20261026-12000{i}_0.30_b{i}.jpg"
            ddir = os.path.join(self.feedback, "boxed")
            os.makedirs(ddir, exist_ok=True)
            with open(os.path.join(ddir, name), "wb") as fh:
                fh.write(FAKE_JPG)
            with open(os.path.join(ddir, name.replace(".jpg", ".txt")), "w") as fh:
                fh.write("0 0.5 0.5 0.2 0.2\n")
            lines.append({"ts": "2026-10-26T12:00:00+00:00",
                          "verdict": "boxed",
                          "stored_as": os.path.join(ddir, name)})
        with open(os.path.join(self.feedback, "verdicts.jsonl"), "w") as fh:
            for rec in lines:
                fh.write(json.dumps(rec) + "\n")
        return self.feedback

    def test_guards_do_nothing(self):
        for over in ({"learn_enabled": False},
                     {"learn_auto_promote": False},
                     {"learn_kaggle_username": ""},
                     {"learn_kaggle_api_key": ""}):
            self.worker.config = self._config(**over)
            self.worker._learn_nightly_check(today=DAY)
            state = learn.load_state(self.state_path)
            self.assertIsNone(state["last_nightly_date"])
            self.assertIsNone(state["nightly"])
            self.assertEqual(self.start_calls, [])

    def test_skip_quietly_with_no_new_lessons(self):
        self.worker.config = self._config()
        self.worker._learn_nightly_check(today=DAY)
        state = learn.load_state(self.state_path)
        self.assertEqual(state["last_nightly_date"], "2026-10-26")
        self.assertEqual(state["nightly"]["outcome"], "skipped")
        self.assertIn("no new lessons", state["nightly"]["text"])
        self.assertEqual(self.start_calls, [])

    def test_starts_cycle_when_trigger_fires(self):
        self._feedback(boxed=2)
        self.worker.config = self._config()
        self.worker._learn_nightly_check(today=DAY)
        self.assertEqual(self.start_calls, [True])
        state = learn.load_state(self.state_path)
        self.assertEqual(state["last_nightly_date"], "2026-10-26")
        self.assertTrue(state["nightly_pending"])
        self.assertEqual(state["status"], "triggered")

    def test_never_starts_second_cycle(self):
        self._feedback(boxed=2)
        state = learn.load_state(self.state_path)
        state["cycle_running"] = True
        state["status"] = "training"
        learn.save_state(self.state_path, state)
        self.worker.config = self._config()
        self.worker._learn_nightly_check(today=DAY)
        self.assertEqual(self.start_calls, [])
        state = learn.load_state(self.state_path)
        self.assertIsNone(state["last_nightly_date"])
        self.assertIsNone(state["nightly"])

    def test_once_a_day(self):
        self._feedback(boxed=2)
        self.worker.config = self._config()
        self.worker._learn_nightly_check(today=DAY)
        self.assertEqual(self.start_calls, [True])
        self.worker._learn_nightly_check(today=DAY)
        self.assertEqual(self.start_calls, [True])
        self.worker._learn_nightly_check(
            today=datetime.date(2026, 10, 27))
        self.assertEqual(len(self.start_calls), 2)

    def test_start_refused_clears_pending(self):
        self._feedback(boxed=2)
        self.worker.start_learn_cycle = lambda nightly=False: (
            False, "already running")
        self.worker.config = self._config()
        self.worker._learn_nightly_check(today=DAY)
        state = learn.load_state(self.state_path)
        self.assertEqual(state["last_nightly_date"], "2026-10-26")
        self.assertFalse(state["nightly_pending"])


class StubPanel:
    """Counts learn_approve calls; installs nothing."""

    def __init__(self):
        self.approve_calls = 0

    def learn_approve(self):
        self.approve_calls += 1
        return True, "promoted (stub)"


class AutoPromoteCase(unittest.TestCase):
    """Worker._run_learn_cycle completion: install / hold / refuse."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = self._tmp.name
        self.feedback = os.path.join(self.base, "feedback")
        os.makedirs(self.feedback)
        self.state_path = os.path.join(self.base, "learn", "state.json")
        self._orig_state_path = learn.DEFAULT_STATE_PATH
        learn.DEFAULT_STATE_PATH = self.state_path
        self.addCleanup(
            lambda: setattr(learn, "DEFAULT_STATE_PATH",
                            self._orig_state_path))
        self._orig_cycle = kaggle_cycle.run_train_cycle
        self.addCleanup(
            lambda: setattr(kaggle_cycle, "run_train_cycle",
                            self._orig_cycle))
        self.models_dir = os.path.join(self.base, "models")
        os.makedirs(self.models_dir)
        self.running_model = os.path.join(self.models_dir, "model.onnx")
        with open(self.running_model, "wb") as fh:
            fh.write(b"RUNNING-MODEL-BYTES")
        self.candidate_bytes = b"CANDIDATE-ONNX-BYTES"
        self.candidate_path = os.path.join(self.base, "best.onnx")
        with open(self.candidate_path, "wb") as fh:
            fh.write(self.candidate_bytes)
        self.candidate_sha = hashlib.sha256(self.candidate_bytes).hexdigest()
        self.worker = worker_main.Worker.__new__(worker_main.Worker)
        self.worker.panel = None

    def _config(self, **over):
        cfg = {"learn_enabled": True,
               "learn_kaggle_username": USER,
               "learn_kaggle_api_key": KEY,
               "learn_auto_promote": True,
               "feedback_root": self.feedback,
               "model_path": self.running_model,
               "model_sha256": hashlib.sha256(b"RUNNING-MODEL-BYTES").hexdigest()}
        cfg.update(over)
        return cfg

    def _seed_candidate(self, gate_outcome="PASS"):
        state = learn.load_state(self.state_path)
        state["status"] = "awaiting_approval"
        state["candidate"] = {
            "path": self.candidate_path, "sha256": self.candidate_sha,
            "run_name": RUN, "classes": ["bearded_dragon"],
            "model_version": "merged-" + RUN}
        state["gate_report"] = {
            "outcome": gate_outcome,
            "checks": {"populated_classes": ["bearded_dragon"]},
            "reasons": []}
        learn.save_state(self.state_path, state)

    def _real_panel(self):
        current = dict(DEFAULTS)
        current.update({"camera_entity": "camera.terrarium",
                        "scan_interval": 10,
                        "learn_enabled": True,
                        "learn_kaggle_username": USER,
                        "learn_kaggle_api_key": KEY,
                        "learn_auto_promote": True,
                        "model_path": self.running_model,
                        "model_sha256": hashlib.sha256(
                            b"RUNNING-MODEL-BYTES").hexdigest()})
        calls = []

        def transport(method, path, payload):
            calls.append((method, path, payload))
            return 200, b"{}"

        writer = SelfConfigWriter(
            current, transport=transport,
            restart_scheduler=lambda delay, fn: None)
        return PanelState(
            "camera.terrarium", "model",
            os.path.join(self.base, "snaps"),
            os.path.join(self.base, "uncertain"),
            settings=worker_main.panel_settings(current),
            settings_fields=settings_fields(),
            on_save=writer.save,
            learn_state_path=self.state_path,
            model_dir=self.models_dir)

    def _run(self, result, nightly=True):
        kaggle_cycle.run_train_cycle = lambda *a, **k: result
        self.worker._run_learn_cycle(nightly=nightly)

    def test_nightly_pass_installs_and_records(self):
        self._seed_candidate("PASS")
        self.worker.config = self._config()
        self.worker.panel = self._real_panel()
        state = learn.load_state(self.state_path)
        state["last_nightly_date"] = "2026-10-26"
        state["nightly_pending"] = True
        learn.save_state(self.state_path, state)
        self._run({"ok": True, "status": "awaiting_approval",
                   "gate": {"outcome": "PASS", "reasons": [],
                            "checks": {}}})
        installed = os.path.join(self.models_dir, "retrained-" + RUN + ".onnx")
        self.assertTrue(os.path.isfile(installed), "candidate installed")
        self.assertTrue(os.path.isfile(
            os.path.join(self.models_dir, "retrained-" + RUN + ".txt")),
            "merged labelmap written beside it")
        self.assertTrue(os.path.isfile(self.running_model),
                        "old model kept, never overwritten")
        state = learn.load_state(self.state_path)
        self.assertEqual(state["status"], "promoted")
        self.assertIsNone(state["candidate"])
        self.assertEqual(state["nightly"]["outcome"], "installed")
        self.assertIn("merged-" + RUN, state["nightly"]["text"])
        self.assertFalse(state["nightly_pending"])

    def test_nightly_needs_review_holds(self):
        self._seed_candidate("NEEDS_HUMAN_REVIEW")
        panel = StubPanel()
        self.worker.config = self._config()
        self.worker.panel = panel
        state = learn.load_state(self.state_path)
        state["last_nightly_date"] = "2026-10-26"
        state["nightly_pending"] = True
        learn.save_state(self.state_path, state)
        self._run({"ok": True, "status": "awaiting_approval",
                   "gate": {"outcome": "NEEDS_HUMAN_REVIEW",
                            "reasons": ["per-class data missing"],
                            "checks": {}}})
        self.assertEqual(panel.approve_calls, 0)
        state = learn.load_state(self.state_path)
        self.assertEqual(state["nightly"]["outcome"], "held")
        self.assertIn("per-class data missing", state["nightly"]["text"])
        self.assertIsNotNone(state["candidate"])
        self.assertFalse(os.path.exists(
            os.path.join(self.models_dir, "retrained-" + RUN + ".onnx")))

    def test_nightly_refuse_records_refused(self):
        self._seed_candidate("REFUSE")
        panel = StubPanel()
        self.worker.config = self._config()
        self.worker.panel = panel
        state = learn.load_state(self.state_path)
        state["last_nightly_date"] = "2026-10-26"
        state["nightly_pending"] = True
        learn.save_state(self.state_path, state)
        self._run({"ok": False, "status": "failed",
                   "reason": "gate refused: test_map50 regressed",
                   "gate": {"outcome": "REFUSE",
                            "reasons": ["test_map50 regressed"],
                            "checks": {}}})
        self.assertEqual(panel.approve_calls, 0)
        state = learn.load_state(self.state_path)
        self.assertEqual(state["nightly"]["outcome"], "refused")
        self.assertIn("test_map50 regressed", state["nightly"]["text"])

    def test_nightly_cycle_failure_records_failed(self):
        panel = StubPanel()
        self.worker.config = self._config()
        self.worker.panel = panel
        state = learn.load_state(self.state_path)
        state["last_nightly_date"] = "2026-10-26"
        state["nightly_pending"] = True
        learn.save_state(self.state_path, state)
        self._run({"ok": False, "status": "failed",
                   "reason": "kernel failed: boom"})
        self.assertEqual(panel.approve_calls, 0)
        state = learn.load_state(self.state_path)
        self.assertEqual(state["nightly"]["outcome"], "failed")
        self.assertIn("boom", state["nightly"]["text"])

    def test_manual_cycle_auto_promotes_without_nightly_record(self):
        self._seed_candidate("PASS")
        self.worker.config = self._config()
        self.worker.panel = self._real_panel()
        self._run({"ok": True, "status": "awaiting_approval",
                   "gate": {"outcome": "PASS", "reasons": [],
                            "checks": {}}}, nightly=False)
        installed = os.path.join(self.models_dir, "retrained-" + RUN + ".onnx")
        self.assertTrue(os.path.isfile(installed))
        state = learn.load_state(self.state_path)
        self.assertIsNone(state["nightly"])

    def test_nightly_pass_with_auto_promote_off_holds(self):
        self._seed_candidate("PASS")
        panel = StubPanel()
        self.worker.config = self._config(learn_auto_promote=False)
        self.worker.panel = panel
        state = learn.load_state(self.state_path)
        state["last_nightly_date"] = "2026-10-26"
        state["nightly_pending"] = True
        learn.save_state(self.state_path, state)
        self._run({"ok": True, "status": "awaiting_approval",
                   "gate": {"outcome": "PASS", "reasons": [],
                            "checks": {}}})
        self.assertEqual(panel.approve_calls, 0)
        state = learn.load_state(self.state_path)
        self.assertEqual(state["nightly"]["outcome"], "held")
        self.assertIn("Auto-promote is off", state["nightly"]["text"])

    def test_nightly_pass_without_panel_fails(self):
        self._seed_candidate("PASS")
        self.worker.config = self._config()
        self.worker.panel = None
        state = learn.load_state(self.state_path)
        state["last_nightly_date"] = "2026-10-26"
        state["nightly_pending"] = True
        learn.save_state(self.state_path, state)
        self._run({"ok": True, "status": "awaiting_approval",
                   "gate": {"outcome": "PASS", "reasons": [],
                            "checks": {}}})
        state = learn.load_state(self.state_path)
        self.assertEqual(state["nightly"]["outcome"], "failed")
        self.assertIn("panel unavailable", state["nightly"]["text"])
        self.assertIsNotNone(state["candidate"])

    def test_run_cycle_exception_records_failed(self):
        self.worker.config = self._config()
        self.worker.panel = StubPanel()
        state = learn.load_state(self.state_path)
        state["last_nightly_date"] = "2026-10-26"
        state["nightly_pending"] = True
        learn.save_state(self.state_path, state)

        def _boom(*a, **k):
            raise RuntimeError("kaboom")

        kaggle_cycle.run_train_cycle = _boom
        self.worker._run_learn_cycle(nightly=True)  # must not raise
        state = learn.load_state(self.state_path)
        self.assertEqual(state["nightly"]["outcome"], "failed")
        self.assertFalse(state["nightly_pending"])


class AutoPromotePanelCase(unittest.TestCase):
    """Panel: the Auto-promote switch + nightly record display."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        self.feedback_root = os.path.join(self._tmp.name, "feedback")
        for path in (self.snaps, self.uncertain, self.feedback_root):
            os.makedirs(path)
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
            feedback_root=self.feedback_root)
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

    def test_page_contains_auto_promote_toggle_and_nightly_line(self):
        code, body = self.fetch("/")
        text = body.decode("utf-8")
        self.assertEqual(code, 200)
        html, js = text.split("<script>", 1)
        # JS-built AI toggles card, like the Learning switch.
        self.assertNotIn('id="learn-auto-promote-toggle"', html)
        self.assertEqual(js.count('id="learn-auto-promote-toggle"'), 1)
        self.assertIn("Auto-promote on", js)
        self.assertIn("api/learn/auto-promote", js)
        self.assertNotIn('name="learn_auto_promote"', html + js)
        # Nightly morning line lives in the static Learn section.
        self.assertIn('id="learn-nightly-text"', html)

    def test_auto_promote_toggle_on_without_signin_refuses(self):
        code, body = self.post_learn(
            "/api/learn/auto-promote", {"learn_auto_promote": "true"})
        self.assertEqual(code, 400)
        self.assertIn("Sign in to Kaggle first", body.decode("utf-8"))
        self.assertFalse(any(p.endswith("/options")
                             for _m, p, _pl in self.calls))

    def test_auto_promote_toggle_on_then_off_persists(self):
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
        code, body = self.fetch("/api/learn/status")
        payload = json.loads(body)
        self.assertTrue(payload["auto_promote"])
        code, body = self.post_learn(
            "/api/learn/auto-promote", {"learn_auto_promote": "false"})
        self.assertEqual(code, 200, body)
        self.assertIn("Auto-promote turned off", body.decode("utf-8"))
        options_calls = [pl for _m, p, pl in self.calls
                         if p.endswith("/options")]
        self.assertFalse(options_calls[-1]["options"]["learn_auto_promote"])
        code, body = self.fetch("/api/learn/status")
        self.assertFalse(json.loads(body)["auto_promote"])

    def test_auto_promote_toggle_invalid_value_refuses(self):
        code, _body = self.post_learn(
            "/api/learn/auto-promote", {"learn_auto_promote": "maybe"})
        self.assertEqual(code, 400)

    def test_auto_promote_toggle_requires_form_token(self):
        data = urllib.parse.urlencode(
            {"learn_auto_promote": "true", "token": "wrong-token"}).encode("utf-8")
        code, _body = self.fetch("/api/learn/auto-promote",
                                 method="POST", data=data)
        self.assertIn(code, (400, 403))

    def test_learn_status_carries_auto_promote(self):
        code, body = self.fetch("/api/learn/status")
        payload = json.loads(body)
        self.assertIn("auto_promote", payload)
        self.assertFalse(payload["auto_promote"])

    def test_reports_include_nightly_record(self):
        state = learn.load_state(self.learn_state)
        state = learn.record_nightly(
            state, "installed", "merged-" + RUN, "2026-10-26")
        learn.save_state(self.learn_state, state)
        self.assertIn("merged-" + RUN, self.state.learn_report())
        self.assertIn("Last night (2026-10-26): new model installed",
                      self.state.learn_report())
        self.assertIn("Last night (2026-10-26): new model installed",
                      self.state.learning_report())


if __name__ == "__main__":
    unittest.main()
