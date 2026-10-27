"""Dataset-step aftermath tests (the 2026-10-27 live failure).

This variant predates the in-app dataset bootstrap (no
``ensure_dataset_ready`` / ``_create_dataset`` here — its
sync raises DatasetMissing when the download fails), so the
create-argv and download-probe fixes live only in the CPU
variant's copy of this module. The third defect from that
failure IS shared, because run_train_cycle is:

The package is merged and the watermark advanced BEFORE the
dataset step, so a dataset-step failure left status
"failed" with the package unrecorded — Prepare would not
keep it (its guard needs status "prepared") and a bare Start
re-merged zero lessons and failed again, wedging the
lessons. For dataset-step failures only, the cycle now
hands the staged package back as "prepared" so the SAME
lessons can be retried once the cause is fixed; later-step
failures keep the plain "failed" state.

All Kaggle behaviour is exercised through recording fake
runners (``runner(cmd, env)``); nothing touches a network.
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import kaggle_cycle  # noqa: E402
import learn  # noqa: E402

FAKE_JPG = b"\xff\xd8\xff\xe0FAKE-JPEG-FOR-TESTING\xff\xd9"
USER = "someuser"
KEY = "FAKE-TEST-KEY-NOT-A-REAL-CREDENTIAL"
REF = kaggle_cycle.dataset_ref(USER)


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


def _data_yaml_text():
    return ("train: train/images\nval: valid/images\n"
            "test: test/images\nnames:\n" + "".join(
                f"  {i}: {name}\n"
                for i, name in enumerate(learn.CLASSES)))


class AftermathCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = self._tmp.name
        self.state_path = os.path.join(self.base, "learn",
                                       "state.json")

    def _feedback(self, boxed=2):
        fb = os.path.join(self.base, "feedback")
        lines = []
        for i in range(boxed):
            name = f"uncertain_20260901-12000{i}_0.30_b{i}.jpg"
            ddir = os.path.join(fb, "boxed")
            os.makedirs(ddir, exist_ok=True)
            with open(os.path.join(ddir, name), "wb") as fh:
                fh.write(FAKE_JPG)
            with open(os.path.join(
                    ddir, name.replace(".jpg", ".txt")), "w") as fh:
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
        return {"learn_enabled": True,
                "learn_kaggle_username": USER,
                "learn_kaggle_api_key": KEY,
                "model_path": model}

    def _prepared_state(self, feedback):
        base, package_dir, watermark = learn.learn_paths(
            self.state_path)
        report = learn.merge_lessons(feedback, package_dir,
                                     watermark_path=watermark)
        state = learn.load_state(self.state_path)
        state["status"] = "prepared"
        state["package"] = {"merged": len(report["merged"]),
                            "skipped": len(report["skipped"]),
                            "rebox_queue": len(
                                report["rebox_queue"]),
                            "days": report["days"],
                            "out_dir": package_dir}
        learn.save_state(self.state_path, state)
        return package_dir

    def _run(self, feedback, fake):
        return kaggle_cycle.run_train_cycle(
            self._config(), feedback, self.state_path,
            runner=fake, sleep=lambda s: None,
            today=date(2026, 10, 27))

    @staticmethod
    def _download_fails(cmd, env=None):
        return FakeProc(1, "", "404 Not Found")

    def test_fresh_merge_dataset_failure_hands_package_back(self):
        feedback = self._feedback(boxed=2)
        result = self._run(feedback, self._download_fails)
        self.assertFalse(result["ok"])
        state = learn.load_state(self.state_path)
        self.assertFalse(state["cycle_running"])
        self.assertEqual(state["status"], "prepared")
        self.assertEqual(state["package"]["merged"], 2)
        self.assertIn("dataset", state["last_error"].lower())

    def test_prepared_package_survives_dataset_failure(self):
        feedback = self._feedback(boxed=2)
        self._prepared_state(feedback)
        result = self._run(feedback, self._download_fails)
        self.assertFalse(result["ok"])
        state = learn.load_state(self.state_path)
        self.assertEqual(state["status"], "prepared")
        self.assertEqual(state["package"]["merged"], 2)

    def test_version_step_failure_stays_failed(self):
        # Guard: the hand-back is for the dataset step ONLY.
        feedback = self._feedback(boxed=2)
        self._prepared_state(feedback)

        def runner(cmd, env=None):
            cmd = list(cmd)
            if cmd[1:3] == ["datasets", "download"]:
                dest = _arg(cmd, "-p")
                _write_tree(dest, {"train": ["d1"], "valid": [],
                                   "test": []})
                with open(os.path.join(dest, "data.yaml"),
                          "w") as fh:
                    fh.write(_data_yaml_text())
                return FakeProc(0, "downloaded")
            if cmd[1:3] == ["datasets", "status"]:
                return FakeProc(0, json.dumps(
                    {"status": "ready",
                     "current_version_number": 3}))
            if cmd[1:3] == ["datasets", "list"]:
                return FakeProc(0, json.dumps(
                    [{"ref": REF, "is_private": True}]))
            if cmd[1:3] == ["datasets", "version"]:
                return FakeProc(1, "", "version boom")
            return FakeProc(1, "", "unknown command")

        result = self._run(feedback, runner)
        self.assertFalse(result["ok"])
        self.assertIn("dataset version failed", result["reason"])
        state = learn.load_state(self.state_path)
        self.assertEqual(state["status"], "failed")


if __name__ == "__main__":
    unittest.main()
