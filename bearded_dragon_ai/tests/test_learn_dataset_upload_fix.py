"""Dataset-step upload fix tests (the 2026-10-27 live failure).

Kris's manual Prepare -> Start ran a 2-lesson cycle that
failed at the dataset step with:

    dataset create failed: Skipping folder: valid; use
    '--dir-mode' to upload folders / Starting upload for file
    data.yaml / Authentication required to call the Kaggle
    API. [...]

Three defects combined, one per test class below:

* ``datasets create`` ran WITHOUT ``--dir-mode`` — the pinned
  Kaggle CLI 2.2.5 defaults it to "skip", so the train /
  valid / test folders were skipped and only loose files
  uploaded (the version call in the same module already
  passes ``--dir-mode zip``). The CLI also prints
  "Dataset creation error: ..." yet exits 0 when the slug is
  already in use, which the shipped check mistook for a
  successful create.
* ``ensure_dataset_ready`` treated ANY download failure as
  "the dataset does not exist" and charged into that create
  — but an auth rejection fails the download exactly the
  same way, and the dataset DID exist. The create's own
  internal status check reads a 401 as "not found" too, so
  the first honest surface was the upload's 401, reported
  as a create failure.
* The aftermath wedged the lessons: the package is merged
  and the watermark advanced BEFORE the dataset step, so a
  dataset-step failure left status "failed" with the
  package unrecorded — Prepare would not keep it (its guard
  needs status "prepared") and a bare Start re-merged zero
  lessons and failed again. The package can now be handed
  back as "prepared" for dataset-step failures only, so the
  SAME lessons can be retried once the cause is fixed.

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

# The live failure's CLI output, as captured into the cycle's
# last error (the add-on keeps the first 200 chars).
LIVE_CREATE_OUTPUT = (
    "Skipping folder: valid; use '--dir-mode' to upload folders\n"
    "Starting upload for file data.yaml\n"
    "Authentication required to call the Kaggle API.\n")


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


class CreateArgvCase(unittest.TestCase):
    def test_create_uploads_folders_with_dir_mode_zip(self):
        calls = []

        def runner(cmd, env=None):
            calls.append(list(cmd))
            return FakeProc(0, "Your private Dataset is being created.")

        with tempfile.TemporaryDirectory() as td:
            kaggle_cycle._create_dataset(td, runner, USER, KEY)
        self.assertEqual(len(calls), 1)
        self.assertEqual(
            calls[0][:4], ["kaggle", "datasets", "create", "-p"])
        # Same upload contract as version_dataset: folders go
        # up as zip archives of themselves, never skipped.
        self.assertEqual(calls[0][5:], ["--dir-mode", "zip"])

    def test_create_error_printed_with_exit_zero_still_fails(self):
        def runner(cmd, env=None):
            return FakeProc(
                0, 'Dataset creation error: The requested slug '
                   '"animal-detector-dataset" is already in use '
                   'by a dataset. Please choose another slug.')

        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(kaggle_cycle.CycleError) as ctx:
                kaggle_cycle._create_dataset(td, runner, USER, KEY)
        self.assertIn("dataset create failed", str(ctx.exception))


class RecordingKaggle:
    """Download always fails; status and create are scripted
    per test. Records every call."""

    def __init__(self, status_rc=1, create_rc=0,
                 create_out="created"):
        self.status_rc = status_rc
        self.create_rc = create_rc
        self.create_out = create_out
        self.calls = []

    def verbs(self, *words):
        return [c for c in self.calls
                if c[1:1 + len(words)] == list(words)]

    def __call__(self, cmd, env=None):
        cmd = list(cmd)
        self.calls.append(cmd)
        if cmd[1:3] == ["datasets", "download"]:
            return FakeProc(1, "", "404 Not Found")
        if cmd[1:3] == ["datasets", "status"]:
            if self.status_rc != 0:
                return FakeProc(1, "", "404 Not Found")
            return FakeProc(0, json.dumps(
                {"status": "ready", "current_version_number": 3}))
        if cmd[1:3] == ["datasets", "create"]:
            return FakeProc(self.create_rc, self.create_out)
        if cmd[1:3] == ["datasets", "list"]:
            return FakeProc(0, json.dumps(
                [{"ref": REF, "is_private": True}]))
        return FakeProc(1, "", "unknown command")


class EnsureProbeCase(unittest.TestCase):
    def setUp(self):
        self.base = tempfile.mkdtemp(prefix="ensure-probe-")
        self.addCleanup(lambda: __import__("shutil").rmtree(
            self.base, True))
        self.staging = os.path.join(self.base, "staging")
        self.pkg = os.path.join(self.base, "pkg")
        _write_tree(self.pkg, {"train": ["p1"], "valid": [],
                               "test": []})

    def test_existing_dataset_is_never_created_over(self):
        # The dataset answers its status probe (it exists and
        # the sign-in works) but the download failed — the
        # honest failure is the download's, and NO create may
        # be attempted against the existing dataset.
        fake = RecordingKaggle(status_rc=0)
        with self.assertRaises(kaggle_cycle.CycleError) as ctx:
            kaggle_cycle.ensure_dataset_ready(
                self.staging, fake, USER, KEY,
                package_provider=lambda: self.pkg)
        self.assertIn("exists but could not be downloaded",
                      str(ctx.exception))
        self.assertEqual(fake.verbs("datasets", "create"), [])

    def test_missing_dataset_still_seeds(self):
        # Status probe fails too (genuinely missing): the
        # bootstrap seed path runs exactly as before.
        fake = RecordingKaggle(status_rc=1, create_rc=0)
        result = kaggle_cycle.ensure_dataset_ready(
            self.staging, fake, USER, KEY,
            package_provider=lambda: self.pkg)
        self.assertEqual(result["action"], "seeded")
        self.assertEqual(len(fake.verbs("datasets", "create")), 1)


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

    def test_fresh_merge_dataset_failure_hands_package_back(self):
        # Kris's exact shape: no prepared state (the cycle
        # merges), the download fails, the status probe fails
        # too (auth down), and the create dies with the live
        # output. The run reports failed — but the merged
        # package must be handed back as prepared, recorded,
        # so Start can retry the SAME 2 lessons.
        feedback = self._feedback(boxed=2)
        fake = RecordingKaggle(status_rc=1, create_rc=1,
                               create_out=LIVE_CREATE_OUTPUT)
        result = self._run(feedback, fake)
        self.assertFalse(result["ok"])
        self.assertIn("dataset create failed", result["reason"])
        state = learn.load_state(self.state_path)
        self.assertFalse(state["cycle_running"])
        self.assertEqual(state["status"], "prepared")
        self.assertEqual(state["package"]["merged"], 2)
        self.assertIn("dataset create failed",
                      state["last_error"])

    def test_prepared_package_survives_dataset_failure(self):
        # Prepare -> Start, and the dataset EXISTS but its
        # download fails: the prepared package and its record
        # must survive for a retry, not flip to "failed"
        # (which made Prepare refuse to keep it).
        feedback = self._feedback(boxed=2)
        self._prepared_state(feedback)
        fake = RecordingKaggle(status_rc=0)
        result = self._run(feedback, fake)
        self.assertFalse(result["ok"])
        self.assertIn("exists but could not be downloaded",
                      result["reason"])
        state = learn.load_state(self.state_path)
        self.assertEqual(state["status"], "prepared")
        self.assertEqual(state["package"]["merged"], 2)

    def test_version_step_failure_stays_failed(self):
        # Guard: the hand-back is for the dataset step ONLY.
        # A failure after it (here: the version upload) keeps
        # the plain "failed" state it has always had.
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
                    fh.write(kaggle_cycle._data_yaml_text())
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
