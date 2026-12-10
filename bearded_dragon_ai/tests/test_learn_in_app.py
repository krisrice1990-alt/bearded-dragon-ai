"""In-app Learn on its own (app/learn.py) — local tests.

Synthetic lessons only, injected Kaggle runner only: no real
Kaggle call, no real token, no live HA, no network.
Lesson shapes mirror feedback.py: boxed = image + YOLO label,
no = image + empty label, yes = image + no label, plus an
uncertain-frame trap whose filed copy does NOT exist under
feedback/ (merge must skip it; it must never read a
source_frame / uncertain path).
"""

import hashlib
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

import learn  # noqa: E402

FAKE_JPG = b"\xff\xd8\xff\xe0FAKE-JPEG-FOR-TESTING\xff\xd9"
KEY = "FAKE-TEST-KEY-NOT-A-REAL-CREDENTIAL"


def make_feedback(base, days=25, boxed_per_day=3, no_per_day=1, yes=5):
    fb = os.path.join(base, "feedback")
    os.makedirs(fb, exist_ok=True)
    lines = []
    n = 0
    for d in range(1, days + 1):
        day = f"2026-09-{d:02d}T12:00:00+00:00"
        for _ in range(boxed_per_day):
            n += 1
            name = f"uncertain_202609{d:02d}-120000_0.30_{n}.jpg"
            ddir = os.path.join(fb, "boxed")
            os.makedirs(ddir, exist_ok=True)
            with open(os.path.join(ddir, name), "wb") as fh:
                fh.write(FAKE_JPG)
            with open(os.path.join(ddir, name.replace(".jpg", ".txt")), "w") as fh:
                fh.write("0 0.5 0.5 0.2 0.2\n")
            lines.append({"ts": day, "source_frame": "/data/uncertain/" + name,
                          "verdict": "boxed", "stored_as": os.path.join(ddir, name)})
        for _ in range(no_per_day):
            n += 1
            name = f"uncertain_202609{d:02d}-120100_0.30_{n}.jpg"
            ddir = os.path.join(fb, "no")
            os.makedirs(ddir, exist_ok=True)
            with open(os.path.join(ddir, name), "wb") as fh:
                fh.write(FAKE_JPG)
            open(os.path.join(ddir, name.replace(".jpg", ".txt")), "wb").close()
            lines.append({"ts": day, "source_frame": "/data/uncertain/" + name,
                          "verdict": "no", "stored_as": os.path.join(ddir, name)})
    for i in range(yes):
        name = f"uncertain_20260901-120200_0.30_yes{i}.jpg"
        ddir = os.path.join(fb, "yes")
        os.makedirs(ddir, exist_ok=True)
        with open(os.path.join(ddir, name), "wb") as fh:
            fh.write(FAKE_JPG)
        lines.append({"ts": "2026-09-01T12:00:00+00:00",
                      "source_frame": "/data/uncertain/" + name,
                      "verdict": "yes", "stored_as": os.path.join(ddir, name)})
    lines.append({"ts": "2026-09-02T12:00:00+00:00",
                  "source_frame": "/data/uncertain/uncertain_20260902-120000_0.30.jpg",
                  "verdict": "boxed",
                  "stored_as": "/data/uncertain/uncertain_20260902-120000_0.30.jpg"})
    with open(os.path.join(fb, "verdicts.jsonl"), "w") as fh:
        for rec in lines:
            fh.write(json.dumps(rec) + "\n")
    return fb


class FakeProc:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class TestSignIn(unittest.TestCase):
    def test_test_connection_success_and_scrub(self):
        seen = {}

        def runner(cmd, env):
            seen["cmd"] = cmd
            seen["env_dir"] = env.get("KAGGLE_CONFIG_DIR")
            # Temp token dir must be gone by the time we inspect:
            # runner runs inside the context, so it exists here.
            self.assertTrue(os.path.isfile(
                os.path.join(env["KAGGLE_CONFIG_DIR"], "kaggle.json")))
            return FakeProc(0, "datasets listed\n")

        ok, msg = learn.test_connection("exampleuser", KEY, runner=runner)
        self.assertTrue(ok)
        self.assertIn("exampleuser", msg)
        self.assertNotIn(KEY, msg)
        self.assertNotIn(KEY, json.dumps(seen["cmd"]))
        # Temp dir deleted after the call.
        self.assertFalse(os.path.exists(seen["env_dir"]))

    def test_test_connection_failure_never_leaks_key(self):
        def runner(cmd, env):
            return FakeProc(1, "", "401 bad key " + KEY)

        ok, msg = learn.test_connection("exampleuser", KEY, runner=runner)
        self.assertFalse(ok)
        self.assertNotIn(KEY, msg)

    def test_sign_in_state_and_logout_never_store_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "learn", "state.json")
            state = learn.sign_in_state(learn.default_state(), "exampleuser")
            state["enabled"] = True
            state = learn.sign_in_state(state, "exampleuser")
            learn.save_state(path, state)
            with open(path) as fh:
                raw = fh.read()
            self.assertNotIn(KEY, raw)
            self.assertIn("exampleuser", raw)
            self.assertNotIn("kaggle_api_key", raw)
            pub = learn.public_state(learn.load_state(path))
            self.assertNotIn(KEY, json.dumps(pub))
            # Logout wipes key via options, state resets.
            self.assertEqual(learn.logout_options(),
                             {"learn_kaggle_username": "",
                              "learn_kaggle_api_key": ""})
            out = learn.logout_state(learn.load_state(path))
            self.assertEqual(out["status"], "signed_out")
            self.assertFalse(out["token_set"])
            self.assertEqual(out["username"], "")

    def test_scrub(self):
        self.assertEqual(learn.scrub("bad " + KEY + " here", KEY), "bad *** here")
        self.assertEqual(learn.scrub("clean", KEY), "clean")


class TestTriggerMergeGate(unittest.TestCase):
    def test_trigger_fires_and_yes_does_not_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            fb = make_feedback(tmp)
            trig = learn.check_trigger(fb, None, learn.default_state())
            self.assertTrue(trig["fire"], trig)
            self.assertEqual(trig["new_boxed"], 75)
            self.assertEqual(trig["new_lessons"], 100)  # yes excluded

    def test_merge_day_split_newest_held_out_and_uncertain_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            fb = make_feedback(tmp)
            out = os.path.join(tmp, "dataset")
            wm = os.path.join(tmp, "watermark.json")
            rep = learn.merge_lessons(fb, out, wm, apply=True)
            self.assertEqual(len(rep["merged"]), 100, rep["skipped"])
            self.assertEqual(len(rep["rebox_queue"]), 5)
            self.assertTrue(any(s["reason"].startswith("filed copy not found")
                                for s in rep["skipped"]))
            newest = max(m["day"] for m in rep["merged"])
            self.assertTrue(all(m["split"] == "test" for m in rep["merged"]
                                if m["day"] == newest))
            self.assertTrue(os.path.isfile(os.path.join(out, "data.yaml")))
            # Second run: watermark prevents double-counting.
            rep2 = learn.merge_lessons(fb, out, wm, apply=True)
            self.assertEqual(len(rep2["merged"]), 0)

    def test_gate_pass_refuse_and_no_per_class_never_pass(self):
        old = {"test_map50": 0.81, "test_map50_95": 0.60}
        new = {"test_map50": 0.84, "test_map50_95": 0.62, "onnx_sha256": "x"}
        pc = {"old": {"bearded_dragon": {"precision": 0.84, "recall": 0.77},
                      "heating_lamp": {"precision": 0.80, "recall": 0.80}},
              "new": {"bearded_dragon": {"precision": 0.86, "recall": 0.80},
                      "heating_lamp": {"precision": 0.81, "recall": 0.80}}}
        self.assertEqual(learn.promotion_gate(old, new, pc)["outcome"], "PASS")
        self.assertEqual(learn.promotion_gate(old, new, None)["outcome"],
                         "NEEDS_HUMAN_REVIEW")
        bad = dict(new, test_map50=0.79)
        self.assertEqual(learn.promotion_gate(old, bad, pc)["outcome"], "REFUSE")

    def test_install_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            cand = os.path.join(tmp, "best.onnx")
            with open(cand, "wb") as fh:
                fh.write(b"fake-onnx")
            sha = hashlib.sha256(b"fake-onnx").hexdigest()
            models = os.path.join(tmp, "models")
            upd = learn.install_candidate(cand, sha, models, "2026-10-25-100")
            self.assertTrue(os.path.isfile(upd["model_path"]))
            self.assertEqual(upd["model_sha256"], sha)
            # SHA mismatch: install nothing.
            with self.assertRaises(ValueError):
                learn.install_candidate(cand, "0" * 64, models, "bad")
            state = {"previous_model": {"model_path": "/share/old.onnx",
                                        "model_sha256": "oldsha"}}
            self.assertEqual(learn.rollback_options(state),
                             {"model_path": "/share/old.onnx",
                              "model_sha256": "oldsha"})
            self.assertIsNone(learn.rollback_options({}))

    def test_notify_text_never_contains_key(self):
        state = {"username": "exampleuser", "last_error": None}
        for event in ("started", "completed", "refused", "failed",
                      "rolled_back", "signed_in", "signed_out"):
            text = learn.notify_text(event, state, {"checks": {}, "reasons": []})
            self.assertNotIn(KEY, text)
            self.assertNotIn("kaggle_api_key", text)


class TestKaggleCliPackaging(unittest.TestCase):
    """v1.12.8: the Kaggle CLI must ship in the image sets that
    can install it, so Test login stops reporting it missing.
    armv7 deliberately omits it (PyYAML has no armv7l wheel) —
    that omission is documented, not an accident, so it is
    asserted too."""

    def _read(self, name):
        root = os.path.abspath(os.path.join(
            os.path.dirname(__file__), ".."))
        with open(os.path.join(root, name), encoding="utf-8") as fh:
            return fh.read()

    def test_kaggle_pin_in_main_and_legacy_sets(self):
        for name in ("requirements.txt",
                     "requirements-legacy-cpu.txt"):
            self.assertIn("kaggle==2.2.5", self._read(name), name)

    def test_kaggle_in_armv7_set_with_pyyaml_pin(self):
        # v1.12.9, correcting v1.12.8: the CLI is no longer
        # omitted from armv7 — PyYAML builds pure-Python from
        # its sdist without a compiler, so the armv7 build
        # does not fail on it. PyYAML is pinned to guard
        # against a future build-backend change.
        text = self._read("requirements-armv7.txt")
        pins = [line.split("#", 1)[0].strip() for line in text.splitlines()]
        self.assertIn("kaggle==2.2.5", pins)
        self.assertIn("PyYAML==6.0.4", pins)


class TestDailyTrigger(unittest.TestCase):
    """v1.12.9: the worker's daily trigger check — enabled +
    signed in only, at most once a day, fire only on thresholds,
    and firing only records 'triggered' (nothing trains,
    uploads, or installs from this check)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fb = make_feedback(self._tmp.name, days=2, boxed_per_day=2,
                                no_per_day=0, yes=0)
        self.state_path = os.path.join(self._tmp.name, "learn", "state.json")
        self.config = {
            "learn_enabled": True,
            "learn_kaggle_username": "exampleuser",
            "learn_kaggle_api_key": KEY,
            "learn_trigger_min_new": 2,
            "learn_trigger_min_boxed": 1,
            "learn_trigger_min_days": 1,
            "learn_time_cap_days": 90,
        }

    def test_fires_and_records_triggered_once_per_day(self):
        from datetime import date
        today = date(2026, 10, 25)
        out = learn.daily_trigger_check(self.config, self.fb,
                                        self.state_path, today=today)
        self.assertTrue(out["checked"])
        self.assertTrue(out["fire"])
        self.assertEqual(out["new_lessons"], 4)
        self.assertEqual(out["new_boxed"], 4)
        state = learn.load_state(self.state_path)
        self.assertEqual(state["status"], "triggered")
        self.assertEqual(state["last_trigger_check"], "2026-10-25")
        self.assertEqual(state["trigger"]["new_lessons"], 4)
        again = learn.daily_trigger_check(self.config, self.fb,
                                          self.state_path, today=today)
        self.assertFalse(again["checked"])
        self.assertEqual(again["reason"], "already checked today")

    def test_off_or_unsigned_in_never_checks(self):
        from datetime import date
        today = date(2026, 10, 25)
        off = dict(self.config, learn_enabled=False)
        self.assertEqual(
            learn.daily_trigger_check(off, self.fb, self.state_path,
                                      today=today)["checked"], False)
        unsigned = dict(self.config, learn_kaggle_api_key="")
        self.assertEqual(
            learn.daily_trigger_check(unsigned, self.fb, self.state_path,
                                      today=today)["checked"], False)
        self.assertFalse(os.path.isfile(self.state_path))

    def test_below_threshold_checks_but_does_not_fire(self):
        from datetime import date
        today = date(2026, 10, 25)
        strict = dict(self.config, learn_trigger_min_new=100)
        out = learn.daily_trigger_check(strict, self.fb, self.state_path,
                                        today=today)
        self.assertTrue(out["checked"])
        self.assertFalse(out["fire"])
        self.assertEqual(learn.load_state(self.state_path)["status"], "off")


class TestStatusProbeFallback(unittest.TestCase):
    """v1.12.9 armv7: when the CLI binary is missing, Test
    login falls back to the stdlib status probe — 401 means
    the key was rejected, any other code means accepted.
    Injected probe only; no network in tests."""

    def _missing_runner(self, cmd, env):
        raise FileNotFoundError("no kaggle binary")

    def test_probe_401_rejects_key(self):
        ok, msg = learn.test_connection(
            "exampleuser", KEY, runner=self._missing_runner,
            api_probe=lambda u, k: 401)
        self.assertFalse(ok)
        self.assertIn("rejected", msg)
        self.assertNotIn(KEY, msg)

    def test_probe_non_401_accepts(self):
        ok, msg = learn.test_connection(
            "exampleuser", KEY, runner=self._missing_runner,
            api_probe=lambda u, k: 404)
        self.assertTrue(ok)
        self.assertIn("exampleuser", msg)
        self.assertNotIn(KEY, msg)

    def test_probe_failure_is_connection_failure(self):
        def boom(u, k):
            raise ConnectionError("network down")

        ok, msg = learn.test_connection(
            "exampleuser", KEY, runner=self._missing_runner,
            api_probe=boom)
        self.assertFalse(ok)
        self.assertIn("Could not reach Kaggle", msg)
        self.assertNotIn(KEY, msg)


if __name__ == "__main__":
    unittest.main()
