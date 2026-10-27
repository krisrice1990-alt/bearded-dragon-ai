"""Learn cycle fixes (v1.12.25) + Learn bug report.

Covers, offline, with fake Kaggle runners only:
- D: a panel-Prepared package is actually used by Start (the
  pre-1.12.25 code overwrote status to "training" before the
  prepared check, so it always re-merged to zero lessons and
  failed "no new lessons to train on").
- D recovery: a package clobbered to merged=0 by a second
  Prepare still trains, counted from the staged files on disk.
- B: a second Prepare keeps the previous good package instead
  of overwriting it with merged=0; a zero-lesson Prepare with
  no good package to keep refuses instead of pretending.
- C: a restart-mid-cycle wedge is cleared at startup.
- A: the cycle result is logged by the worker, and the panel
  status carries last_error (the JS renders it — marker test).
- Learn report: "Copy Learn report" content — last_error and
  gate reasons when failed, running + step (no stale failed
  line) when running, honest "none yet" when never run, and
  never a key value or the key's field name.
No real Kaggle call, no real token, no live HA, no network.
"""

import hashlib
import json
import logging
import os
import sys
import tempfile
import unittest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

import learn  # noqa: E402
import kaggle_cycle  # noqa: E402
from config import DEFAULTS  # noqa: E402
from selfconfig import SelfConfigWriter, settings_fields  # noqa: E402
from webui import PanelState  # noqa: E402
import main as worker_main  # noqa: E402

FAKE_JPG = b"\xff\xd8\xff\xe0FAKE-JPEG-FOR-TESTING\xff\xd9"
USER = "exampleuser"
KEY = "FAKE-TEST-KEY-NOT-A-REAL-CREDENTIAL"


class FakeProc:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _arg(cmd, flag):
    return cmd[cmd.index(flag) + 1] if flag in cmd else None


def _write_tree(base, stems_by_split):
    for split, stems in stems_by_split.items():
        img_dir = os.path.join(base, split, "images")
        lbl_dir = os.path.join(base, split, "labels")
        os.makedirs(img_dir, exist_ok=True)
        os.makedirs(lbl_dir, exist_ok=True)
        for stem in stems:
            with open(os.path.join(img_dir, stem + ".jpg"), "wb") as fh:
                fh.write(FAKE_JPG)
            with open(os.path.join(lbl_dir, stem + ".txt"), "w") as fh:
                fh.write("0 0.5 0.5 0.2 0.2\n")


class FakeKaggle:
    """Minimal fake CLI: download, list (private), status, version,
    push, poll, output. Mirrors tests/test_kaggle_cycle.py's fake."""

    def __init__(self, existing_tree=None):
        self.existing_tree = existing_tree or {}
        self.version = 2
        self.calls = []
        self.expected_hash = ""
        self.on_output = None

    def __call__(self, cmd, env):
        self.calls.append(list(cmd))
        if cmd[1:3] == ["datasets", "list"]:
            ref = f"{USER}/{kaggle_cycle.DATASET_SLUG_SUFFIX}"
            return FakeProc(0, json.dumps([{"ref": ref, "is_private": True}]))
        if cmd[1:3] == ["datasets", "download"]:
            if not self.existing_tree:
                return FakeProc(1, "", "not found")
            _write_tree(_arg(cmd, "-p"), self.existing_tree)
            return FakeProc(0, "downloaded")
        if cmd[1:3] == ["datasets", "status"]:
            return FakeProc(0, json.dumps(
                {"status": "ready", "current_version_number": self.version}))
        if cmd[1:3] == ["datasets", "version"]:
            self.version += 1
            return FakeProc(0, "version created")
        if cmd[1:3] == ["kernels", "push"]:
            return FakeProc(0, "Kernel version 3 successfully pushed.")
        if cmd[1:3] == ["kernels", "status"]:
            return FakeProc(0, "'s' has status \"COMPLETE\"")
        if cmd[1:3] == ["kernels", "output"]:
            if self.on_output is not None:
                self.on_output(cmd, env)
            out_dir = _arg(cmd, "-p")
            os.makedirs(out_dir, exist_ok=True)
            onnx = b"FAKE-ONNX-BYTES"
            with open(os.path.join(out_dir, "best.onnx"), "wb") as fh:
                fh.write(onnx)
            merged = os.path.join(
                os.path.dirname(out_dir), "dataset", "merged")
            test_dir = os.path.join(merged, "test", "images")
            test_count = len(os.listdir(test_dir)) if os.path.isdir(test_dir) else 0
            summary = {
                "onnx_sha256": hashlib.sha256(onnx).hexdigest(),
                "onnx_eval": {
                    "test_map50": 0.85, "test_map50_95": 0.80,
                    "per_class": {
                        "bearded_dragon": {"precision": 0.9, "recall": 0.85},
                        "heating_lamp": {"precision": 0.8, "recall": 0.75}},
                    "confidence_threshold": 0.45, "imgsz": 640,
                    "test_images": test_count},
                "dataset": {"data_yaml_sha256": self.expected_hash},
            }
            with open(os.path.join(out_dir, "run_summary.json"), "w") as fh:
                json.dump(summary, fh)
            return FakeProc(0, "downloaded")
        return FakeProc(1, "", "unknown command")


def _fake_evaluator(path, img_dir, lbl_dir, classes):
    count = len(os.listdir(img_dir)) if os.path.isdir(img_dir) else 0
    return {
        "test_map50": 0.80, "test_map50_95": 0.75,
        "per_class": {
            "bearded_dragon": {"precision": 0.85, "recall": 0.80},
            "heating_lamp": {"precision": 0.75, "recall": 0.70}},
        "confidence_threshold": 0.45, "imgsz": 640,
        "test_images": count}


class CycleFixCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = self._tmp.name

    def _feedback(self, boxed=2):
        fb = os.path.join(self.base, "feedback")
        lines = []
        for i in range(boxed):
            name = f"uncertain_20260901-12000{i}_0.30_b{i}.jpg"
            ddir = os.path.join(fb, "boxed")
            os.makedirs(ddir, exist_ok=True)
            with open(os.path.join(ddir, name), "wb") as fh:
                fh.write(FAKE_JPG)
            with open(os.path.join(ddir, name.replace(".jpg", ".txt")), "w") as fh:
                fh.write("0 0.5 0.5 0.2 0.2\n")
            lines.append({"ts": "2026-09-01T12:00:00+00:00",
                          "verdict": "boxed",
                          "stored_as": os.path.join(ddir, name)})
        with open(os.path.join(fb, "verdicts.jsonl"), "w") as fh:
            for rec in lines:
                fh.write(json.dumps(rec) + "\n")
        return fb

    def _config(self):
        model = os.path.join(self.base, "running.onnx")
        open(model, "wb").close()
        return {"learn_enabled": True, "learn_kaggle_username": USER,
                "learn_kaggle_api_key": KEY, "model_path": model}

    def _prepared_state(self, feedback, state_path):
        """Stage a package exactly as the panel's Prepare does,
        then record it as prepared in state."""
        base, package_dir, watermark = learn.learn_paths(state_path)
        report = learn.merge_lessons(feedback, package_dir,
                                     watermark_path=watermark)
        state = learn.load_state(state_path)
        state["status"] = "prepared"
        state["package"] = {"merged": len(report["merged"]),
                            "skipped": len(report["skipped"]),
                            "rebox_queue": len(report["rebox_queue"]),
                            "days": report["days"],
                            "split_days": report["split_days"],
                            "out_dir": package_dir}
        learn.save_state(state_path, state)
        return package_dir, report

    def _run(self, feedback, state_path, existing):
        fake = FakeKaggle(existing_tree=existing)

        def set_hash(cmd, env):
            out_dir = _arg(cmd, "-p")
            merged = os.path.join(
                os.path.dirname(out_dir), "dataset", "merged")
            fake.expected_hash = learn._sha256(
                os.path.join(merged, "data.yaml"))

        fake.on_output = set_hash
        import datetime
        result = kaggle_cycle.run_train_cycle(
            self._config(), feedback, state_path, runner=fake,
            sleep=lambda s: None, today=datetime.date(2026, 10, 25),
            evaluator=_fake_evaluator,
            script_src=os.path.abspath(os.path.join(
                os.path.dirname(__file__), "..", "app", "kaggle_train.py")))
        return result, fake

    def test_prepared_package_is_used_not_remerged_to_zero(self):
        """D: Prepare -> Start must train, not fail 'no new lessons'."""
        feedback = self._feedback(boxed=2)
        state_path = os.path.join(self.base, "learn", "state.json")
        self._prepared_state(feedback, state_path)
        result, fake = self._run(
            feedback, state_path,
            {"train": ["o1", "o2"], "valid": ["v1"], "test": ["t1", "t2"]})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status"], "awaiting_approval")
        self.assertTrue(any(c[1:3] == ["datasets", "download"]
                            for c in fake.calls))
        state = learn.load_state(state_path)
        self.assertIsNotNone(state["candidate"])

    def test_clobbered_package_recovers_from_staged_files(self):
        """D recovery: merged=0 in state but staged files on disk
        (pre-1.12.25 second Prepare) still trains on those files."""
        feedback = self._feedback(boxed=2)
        state_path = os.path.join(self.base, "learn", "state.json")
        package_dir, _report = self._prepared_state(feedback, state_path)
        state = learn.load_state(state_path)
        state["package"]["merged"] = 0  # the old clobber
        learn.save_state(state_path, state)
        staged = kaggle_cycle._count_package_images(package_dir)
        self.assertGreater(staged, 0)
        result, _fake = self._run(
            feedback, state_path,
            {"train": ["o1"], "valid": ["v1"], "test": ["t1"]})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status"], "awaiting_approval")

    def test_stale_cycle_clear(self):
        """C: restart wedge cleared, and only for training cycles."""
        state_path = os.path.join(self.base, "learn", "state.json")
        state = learn.load_state(state_path)
        state["cycle_running"] = True
        state["status"] = "training"
        state["cycle"] = {"run_slug": "r1", "attempt": 1, "step": "poll"}
        learn.save_state(state_path, state)
        self.assertTrue(learn.clear_stale_cycle(state_path))
        cleared = learn.load_state(state_path)
        self.assertFalse(cleared["cycle_running"])
        self.assertEqual(cleared["status"], "failed")
        self.assertEqual(cleared["last_error"], "interrupted by restart")
        self.assertFalse(learn.clear_stale_cycle(state_path))
        self.assertFalse(learn.clear_stale_cycle(
            os.path.join(self.base, "nope", "state.json")))

    def test_run_learn_cycle_logs_result(self):
        """A: Worker._run_learn_cycle logs the terminal result."""
        worker = worker_main.Worker.__new__(worker_main.Worker)
        worker.config = {"feedback_root": os.path.join(self.base, "fb")}
        orig = kaggle_cycle.run_train_cycle
        kaggle_cycle.run_train_cycle = lambda *a, **k: {
            "ok": False, "status": "failed", "reason": "no new lessons"}
        try:
            with self.assertLogs("animal_detector", level="INFO") as cm:
                worker._run_learn_cycle()
        finally:
            kaggle_cycle.run_train_cycle = orig
        self.assertTrue(any("learn cycle finished" in line
                            and "no new lessons" in line
                            for line in cm.output))


class PanelFixCase(unittest.TestCase):
    """Panel-level: Prepare trap + Learn report, via PanelState."""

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
                             "learn_enabled": True,
                             "learn_kaggle_username": USER,
                             "learn_kaggle_api_key": KEY})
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

    def _transport(self, method, path, payload):
        self.calls.append((method, path, payload))
        return 200, b"{}"

    def _feedback(self, boxed=2, yes=1):
        fb = os.path.join(self._tmp.name, "feedback")
        lines = []
        for i in range(boxed):
            name = f"uncertain_20260901-12000{i}_0.30_b{i}.jpg"
            ddir = os.path.join(fb, "boxed")
            os.makedirs(ddir, exist_ok=True)
            with open(os.path.join(ddir, name), "wb") as fh:
                fh.write(FAKE_JPG)
            with open(os.path.join(ddir, name.replace(".jpg", ".txt")), "w") as fh:
                fh.write("0 0.5 0.5 0.2 0.2\n")
            lines.append({"ts": "2026-09-01T12:00:00+00:00",
                          "verdict": "boxed",
                          "stored_as": os.path.join(ddir, name)})
        for i in range(yes):
            name = f"uncertain_20260901-12010{i}_0.30_y{i}.jpg"
            ddir = os.path.join(fb, "yes")
            os.makedirs(ddir, exist_ok=True)
            with open(os.path.join(ddir, name), "wb") as fh:
                fh.write(FAKE_JPG)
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

    def test_second_prepare_keeps_good_package(self):
        """B: second Prepare does not clobber merged=2 with 0."""
        self.state.feedback_root = self._feedback()
        ok, msg = self.state.learn_prepare()
        self.assertTrue(ok, msg)
        ok, msg = self.state.learn_prepare()
        self.assertTrue(ok, msg)
        self.assertIn("keeping the previous package", msg)
        state = learn.load_state(self.learn_state)
        self.assertEqual(state["status"], "prepared")
        self.assertEqual(state["package"]["merged"], 2)

    def test_prepare_zero_without_good_package_refuses(self):
        """B: a 0-lesson Prepare with nothing to keep is not 'ready'."""
        self.state.feedback_root = self._feedback(boxed=0, yes=1)
        ok, msg = self.state.learn_prepare()
        self.assertFalse(ok)
        self.assertIn("No new lessons", msg)
        state = learn.load_state(self.learn_state)
        self.assertNotEqual(state["status"], "prepared")

    def test_learn_status_carries_last_error(self):
        """A: api/learn/status (public_state) carries the real reason."""
        self._write_state({"status": "failed",
                           "last_error": "no new lessons to train on",
                           "gate_report": {"outcome": "REFUSE",
                                           "reasons": ["test_map50 regressed"],
                                           "checks": {}}})
        status = self.state.learn_status()
        self.assertEqual(status["last_error"], "no new lessons to train on")
        self.assertEqual(status["gate_report"]["reasons"],
                         ["test_map50 regressed"])
        self.assertNotIn(KEY, json.dumps(status))

    def test_panel_js_renders_last_error(self):
        """A: loadLearn appends last_error + gate reasons on failed."""
        src = os.path.join(os.path.dirname(__file__), "..", "app", "webui.py")
        with open(src, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn('if (s.last_error) line += " — " + s.last_error', text)
        self.assertIn("gate_report.reasons", text)
        # v1.12.34: endpoint stays server-side, the hub
        # bundle pair replaced the per-report button; the
        # logging consolidation then moved that pair into
        # Settings → Help & support (Copy support report).
        self.assertNotIn('id="learn-copy-report"', text)
        self.assertIn("api/learn-report", text)
        self.assertIn('id="support-copy"', text)

    def test_learn_report_failed(self):
        """Bug report: failed cycle shows error + gate, no key."""
        self._write_state({"status": "failed",
                           "last_error": "no new lessons to train on",
                           "gate_report": {"outcome": "REFUSE",
                                           "reasons": ["test_map50 regressed"],
                                           "checks": {}},
                           "package": {"merged": 2, "skipped": 0,
                                       "rebox_queue": 1, "days": ["2026-09-01"]},
                           "cycle": {"run_slug": "r1", "attempt": 1,
                                     "step": "dataset", "dataset_version": 3},
                           "cycle_running": False})
        report = self.state.learn_report()
        self.assertIn("no new lessons to train on", report)
        self.assertIn("test_map50 regressed", report)
        self.assertIn("merged 2", report)
        self.assertIn("dataset version 3", report)
        self.assertIn(USER + "/animal-detector-dataset", report)
        self.assertIn("Kaggle key set: yes", report)
        self.assertNotIn(KEY, report)
        self.assertNotIn("learn_kaggle_api_key", report)
        self.assertNotIn("api_key", report)

    def test_learn_report_running_no_stale_failed_line(self):
        """Bug report: running cycle shows step, not a stale error."""
        self._write_state({"status": "training",
                           "last_error": "old failure from before",
                           "cycle_running": True,
                           "cycle": {"run_slug": "r2", "attempt": 1,
                                     "step": "poll", "dataset_version": 4}})
        report = self.state.learn_report()
        self.assertIn("running", report)
        self.assertIn("poll", report)
        self.assertNotIn("old failure from before", report)
        self.assertNotIn("Last error:", report)

    def test_learn_report_never_run(self):
        """Bug report: no state file yet is honest, not invented."""
        report = self.state.learn_report()
        self.assertIn("none yet", report)
        self.assertNotIn(KEY, report)
        self.assertNotIn("learn_kaggle_api_key", report)


if __name__ == "__main__":
    unittest.main()
