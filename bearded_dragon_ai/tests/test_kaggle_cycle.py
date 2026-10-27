"""Kaggle cycle + ONNX evaluator tests (offline).

Every Kaggle interaction goes through a fake runner that
simulates the CLI (list/status/version/push/poll/output)
and performs the filesystem side effects a real run would
(download creates the existing tree, output writes the
candidate files). No real Kaggle call, no real token, no
network, no onnxruntime (the evaluator is tested with a
fake detector; the real OnnxDetector path is only the
default constructor argument).
"""

import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

import learn  # noqa: E402
import evaluate  # noqa: E402
import kaggle_cycle  # noqa: E402
import kaggle_train  # noqa: E402

FAKE_JPG = b"\xff\xd8\xff\xe0FAKE-JPEG-FOR-TESTING\xff\xd9"
USER = "exampleuser"
KEY = "FAKE-TEST-KEY-NOT-A-REAL-CREDENTIAL"


class FakeProc:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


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


def _arg(cmd, flag):
    if flag in cmd:
        return cmd[cmd.index(flag) + 1]
    return None


class FakeKaggle:
    """Stateful fake CLI. Configure: private (list result),
    existing tree (download payload), version counter,
    status queues per kernel slug, output summary builder."""

    def __init__(self, existing_tree=None, private=True):
        self.existing_tree = existing_tree or {}
        self.private = private
        self.version = 2
        self.version_pending = False
        self.push_count = 0
        self.status_queues = {}
        self.default_status = ["QUEUED", "RUNNING", "COMPLETE"]
        self.calls = []
        self.error_first_push = False
        self._errored = False
        self.on_output = None
        self.expected_hash = ""

    def __call__(self, cmd, env):
        self.calls.append(list(cmd))
        if cmd[1:3] == ["datasets", "list"]:
            if self.private is None:
                return FakeProc(0, "not json")
            ref = f"{USER}/{kaggle_cycle.DATASET_SLUG_SUFFIX}"
            entries = ([{"ref": ref, "is_private": self.private}]
                       if self.private is not None else [])
            return FakeProc(0, json.dumps(entries))
        if cmd[1:3] == ["datasets", "download"]:
            if not self.existing_tree:
                return FakeProc(1, "", "not found")
            _write_tree(_arg(cmd, "-p"), self.existing_tree)
            return FakeProc(0, "downloaded")
        if cmd[1:3] == ["datasets", "status"]:
            if not self.existing_tree:
                # The real CLI fails status for a dataset that
                # does not exist (404) — the download-failure
                # probe in ensure_dataset_ready relies on it.
                return FakeProc(1, "", "404 Not Found")
            return FakeProc(0, json.dumps(
                {"status": "ready", "current_version_number": self.version}))
        if cmd[1:3] == ["datasets", "version"]:
            self.version += 1
            return FakeProc(0, "version created")
        if cmd[1:3] == ["kernels", "push"]:
            self.push_count += 1
            return FakeProc(0, "Kernel version 3 successfully pushed. "
                               "Please check progress at http://x/")
        if cmd[1:3] == ["kernels", "status"]:
            slug = cmd[3]
            if self.error_first_push and self.push_count == 1 \
                    and not self._errored:
                self._errored = True
                return FakeProc(0, "'s' has status \"ERROR\"\n"
                                  "Failure message: boom")
            queue = self.status_queues.get(slug, list(self.default_status))
            status = queue.pop(0) if queue else "COMPLETE"
            self.status_queues[slug] = queue
            out = f"'{slug}' has status \"{status}\""
            if status == "ERROR":
                out += "\nFailure message: out of quota"
            return FakeProc(0, out)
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
            test_count = len([n for n in os.listdir(test_dir)]
                             ) if os.path.isdir(test_dir) else 0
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


class CycleCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = self._tmp.name

    def _feedback(self, days=2, boxed_per_day=2):
        fb = os.path.join(self.base, "feedback")
        lines = []
        n = 0
        for d in range(1, days + 1):
            for _ in range(boxed_per_day):
                n += 1
                name = f"uncertain_202609{d:02d}-120000_0.30_{n}.jpg"
                ddir = os.path.join(fb, "boxed")
                os.makedirs(ddir, exist_ok=True)
                with open(os.path.join(ddir, name), "wb") as fh:
                    fh.write(FAKE_JPG)
                with open(os.path.join(ddir, name.replace(".jpg", ".txt")),
                          "w") as fh:
                    fh.write("0 0.5 0.5 0.2 0.2\n")
                lines.append({"ts": f"2026-09-{d:02d}T12:00:00+00:00",
                              "verdict": "boxed",
                              "stored_as": os.path.join(ddir, name)})
        with open(os.path.join(fb, "verdicts.jsonl"), "w") as fh:
            for rec in lines:
                fh.write(json.dumps(rec) + "\n")
        return fb


class TestSlugAndPrivacy(CycleCase):
    def test_slugify(self):
        self.assertEqual(
            kaggle_cycle.slugify_run_name("2026-10-25", 42),
            "animal-detector-train-20261025-42lessons")

    def test_privacy_fail_closed(self):
        ref = kaggle_cycle.dataset_ref(USER)
        self.assertTrue(kaggle_cycle.verify_dataset_private(
            FakeKaggle(private=True), USER, KEY, ref))
        self.assertFalse(kaggle_cycle.verify_dataset_private(
            FakeKaggle(private=False), USER, KEY, ref))
        self.assertFalse(kaggle_cycle.verify_dataset_private(
            FakeKaggle(private=None), USER, KEY, ref))

    def test_privacy_cli_missing_propagates(self):
        def missing(cmd, env):
            raise FileNotFoundError("no kaggle")
        with self.assertRaises(kaggle_cycle.CliMissing):
            kaggle_cycle.verify_dataset_private(
                missing, USER, KEY, kaggle_cycle.dataset_ref(USER))


class TestSyncAndVersion(CycleCase):
    def test_sync_overlays_without_overwriting(self):
        existing = {"train": ["old1", "old2"], "valid": ["v1"],
                    "test": ["t1", "t2"]}
        fake = FakeKaggle(existing_tree=existing)
        new_pkg = os.path.join(self.base, "newpkg")
        _write_tree(new_pkg, {"train": ["old1", "new1"],
                              "valid": [], "test": []})
        # Colliding stem, different content: must survive.
        with open(os.path.join(new_pkg, "train", "labels", "old1.txt"),
                  "w") as fh:
            fh.write("1 0.1 0.1 0.1 0.1\n")
        synced = kaggle_cycle.sync_cumulative_dataset(
            os.path.join(self.base, "staging"), new_pkg, fake, USER, KEY)
        self.assertEqual(synced["skipped_existing"], 2)  # image + label
        with open(os.path.join(synced["merged_dir"], "train", "labels",
                               "old1.txt")) as fh:
            self.assertTrue(fh.read().startswith("0 "))
        self.assertTrue(os.path.isfile(
            os.path.join(synced["merged_dir"], "train", "images", "new1.jpg")))
        self.assertTrue(os.path.isfile(
            os.path.join(synced["merged_dir"], "dataset-metadata.json")))

    def test_sync_without_dataset_and_create_unavailable_fails_cleanly(self):
        # v1.12.54: a missing dataset no longer refuses with
        # "seed it from a PC" — sync first tries to create +
        # seed it from the app. The stock fake's CLI cannot
        # create (unknown command), so the failure is still a
        # clean CycleError naming the create step, and nothing
        # is versioned or trained on. (The create-capable path
        # is covered in test_learn_bootstrap.py.)
        fake = FakeKaggle(existing_tree={})
        new_pkg = os.path.join(self.base, "newpkg")
        _write_tree(new_pkg, {"train": ["n1"], "valid": [], "test": []})
        with self.assertRaises(kaggle_cycle.CycleError) as ctx:
            kaggle_cycle.sync_cumulative_dataset(
                os.path.join(self.base, "staging"), new_pkg,
                fake, USER, KEY)
        self.assertIn("dataset create failed", str(ctx.exception))
        self.assertFalse(any(c[1:3] == ["datasets", "version"]
                             for c in fake.calls))
        self.assertEqual(fake.push_count, 0)

    def test_version_returns_new_number(self):
        fake = FakeKaggle(existing_tree={"train": ["a"], "valid": ["b"],
                                         "test": ["c"]})
        version = kaggle_cycle.version_dataset(
            os.path.join(self.base, "merged"), fake, USER, KEY,
            "retrain", sleep=lambda s: None)
        self.assertEqual(version, 3)


class TestPushPollDownload(CycleCase):
    def test_push_parses_version_and_failure(self):
        fake = FakeKaggle()
        self.assertEqual(kaggle_cycle.push_kernel(
            self.base, fake, USER, KEY), 3)

        def bad(cmd, env):
            return FakeProc(1, "", "push blew up")
        with self.assertRaises(kaggle_cycle.KernelFailed):
            kaggle_cycle.push_kernel(self.base, bad, USER, KEY)

    def test_poll_maps_statuses(self):
        fake = FakeKaggle()
        self.assertEqual(kaggle_cycle.poll_kernel(
            "animal-detector-train-20261025-4lessons", fake, USER, KEY,
            sleep=lambda s: None), "COMPLETE")
        fake2 = FakeKaggle()
        fake2.default_status = ["ERROR"]
        with self.assertRaises(kaggle_cycle.KernelFailed) as ctx:
            kaggle_cycle.poll_kernel("slug", fake2, USER, KEY,
                                     sleep=lambda s: None)
        self.assertIn("out of quota", str(ctx.exception))
        fake3 = FakeKaggle()
        fake3.default_status = ["WEIRD"]
        with self.assertRaises(kaggle_cycle.KernelFailed):
            kaggle_cycle.poll_kernel("slug", fake3, USER, KEY,
                                     sleep=lambda s: None)

    def test_download_verifies_sha_size_and_data_hash(self):
        fake = FakeKaggle()
        fake.expected_hash = "deadbeef"
        out_dir = os.path.join(self.base, "out")
        # Summary carries "deadbeef" but the staged hash is
        # different -> mismatch must fail the download.
        with self.assertRaises(kaggle_cycle.OutputVerificationError):
            kaggle_cycle.download_outputs("slug", fake, USER, KEY,
                                          out_dir, "zzz")
        # The fake writes the summary with expected_hash, so a
        # matching expectation passes; a different one fails.
        fake2 = FakeKaggle()
        fake2.expected_hash = "abc"
        out2 = os.path.join(self.base, "out2")
        result = kaggle_cycle.download_outputs("slug", fake2, USER, KEY,
                                               out2, "abc")
        self.assertTrue(os.path.isfile(result["onnx_path"]))
        with self.assertRaises(kaggle_cycle.OutputVerificationError):
            kaggle_cycle.download_outputs(
                "slug", fake2, USER, KEY,
                os.path.join(self.base, "out3"), "different-hash")


class TestEvaluatorGolden(unittest.TestCase):
    """The kernel's metric copy must agree with the add-on's,
    on identical synthetic predictions — or the gate would
    compare numbers from two different specs."""

    PREDS = {
        "img1": [("bearded_dragon", 0.9, (0.4, 0.4, 0.6, 0.6)),
                 ("bearded_dragon", 0.3, (0.0, 0.0, 0.1, 0.1)),
                 ("heating_lamp", 0.8, (0.1, 0.1, 0.3, 0.3))],
        "img2": [("heating_lamp", 0.6, (0.5, 0.5, 0.7, 0.7))],
    }
    GTS = {
        "img1": [("bearded_dragon", (0.4, 0.4, 0.6, 0.6)),
                 ("heating_lamp", (0.1, 0.1, 0.3, 0.3))],
        "img2": [("heating_lamp", (0.5, 0.5, 0.7, 0.7))],
    }

    def test_copies_agree(self):
        classes = ["bearded_dragon", "heating_lamp"]
        a = evaluate.compute_metrics(self.PREDS, self.GTS, classes)
        b = kaggle_train.compute_metrics(self.PREDS, self.GTS, classes)
        self.assertEqual(a, b)
        self.assertAlmostEqual(a["test_map50"], 1.0)
        self.assertEqual(a["per_class"]["bearded_dragon"]["instances"], 1)

    def test_kernel_script_compiles(self):
        import py_compile
        src = os.path.abspath(os.path.join(
            os.path.dirname(__file__), "..", "app", "kaggle_train.py"))
        self.assertTrue(py_compile.compile(src, doraise=True))


class TestEvaluateOnnxFakeDetector(CycleCase):
    def test_fake_detector_metrics(self):
        from PIL import Image
        img_dir = os.path.join(self.base, "test", "images")
        lbl_dir = os.path.join(self.base, "test", "labels")
        os.makedirs(img_dir)
        os.makedirs(lbl_dir)
        for stem, label in (("a", "0 0.5 0.5 0.2 0.2\n"),
                            ("b", "1 0.5 0.5 0.2 0.2\n")):
            Image.new("RGB", (32, 32), color="white").save(
                os.path.join(img_dir, stem + ".jpg"))
            with open(os.path.join(lbl_dir, stem + ".txt"), "w") as fh:
                fh.write(label)

        class Det:
            def __init__(self):
                self.calls = 0

            def detect(self, frame):
                self.calls += 1
                if self.calls == 1:
                    return [type("D", (), {"label": "bearded_dragon",
                                           "confidence": 0.9,
                                           "x1": 0.4, "y1": 0.4,
                                           "x2": 0.6, "y2": 0.6})()]
                return []

        result = evaluate.evaluate_onnx(
            "/nonexistent/model.onnx", img_dir, lbl_dir,
            ["bearded_dragon", "heating_lamp"], detector=Det())
        self.assertEqual(result["evaluated_images"], 2)
        self.assertEqual(
            result["per_class"]["bearded_dragon"]["instances"], 1)
        self.assertEqual(
            result["per_class"]["heating_lamp"]["instances"], 1)


class TestOrchestrator(CycleCase):
    def _config(self):
        model = os.path.join(self.base, "running.onnx")
        open(model, "wb").close()
        return {"learn_enabled": True, "learn_kaggle_username": USER,
                "learn_kaggle_api_key": KEY, "model_path": model}

    def _fake_evaluator(self, model_path, images_dir, labels_dir,
                        class_names):
        count = len([n for n in os.listdir(images_dir)
                     if n.lower().endswith(".jpg")])
        return {
            "test_map50": 0.80, "test_map50_95": 0.75,
            "per_class": {
                "bearded_dragon": {"precision": 0.85, "recall": 0.80},
                "heating_lamp": {"precision": 0.75, "recall": 0.70}},
            "confidence_threshold": 0.45, "imgsz": 640,
            "test_images": count}

    def test_happy_path_reaches_awaiting_approval(self):
        existing = {"train": ["o1", "o2"], "valid": ["v1"],
                    "test": ["t1", "t2"]}
        fake = FakeKaggle(existing_tree=existing)

        def set_hash(cmd, env):
            out_dir = _arg(cmd, "-p")
            merged = os.path.join(
                os.path.dirname(out_dir), "dataset", "merged")
            fake.expected_hash = learn._sha256(
                os.path.join(merged, "data.yaml"))

        fake.on_output = set_hash
        state_path = os.path.join(self.base, "learn", "state.json")
        result = kaggle_cycle.run_train_cycle(
            self._config(), self._feedback(), state_path, runner=fake,
            sleep=lambda s: None, today=__import__("datetime").date(2026, 10, 25),
            evaluator=self._fake_evaluator,
            script_src=os.path.abspath(os.path.join(
                os.path.dirname(__file__), "..", "app", "kaggle_train.py")))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status"], "awaiting_approval")
        self.assertEqual(result["gate"]["outcome"], "PASS")
        state = learn.load_state(state_path)
        self.assertFalse(state["cycle_running"])
        self.assertIsNotNone(state["candidate"])
        self.assertEqual(state["last_cycle"]["outcome"], "PASS")

    def test_attempt_two_after_kernel_error(self):
        existing = {"train": ["o1"], "valid": ["v1"], "test": ["t1"]}
        fake = FakeKaggle(existing_tree=existing)
        fake.error_first_push = True

        def set_hash(cmd, env):
            out_dir = _arg(cmd, "-p")
            merged = os.path.join(
                os.path.dirname(out_dir), "dataset", "merged")
            fake.expected_hash = learn._sha256(
                os.path.join(merged, "data.yaml"))

        fake.on_output = set_hash
        state_path = os.path.join(self.base, "learn", "state.json")
        result = kaggle_cycle.run_train_cycle(
            self._config(), self._feedback(days=1, boxed_per_day=2),
            state_path, runner=fake, sleep=lambda s: None,
            today=__import__("datetime").date(2026, 10, 25),
            evaluator=self._fake_evaluator,
            script_src=os.path.abspath(os.path.join(
                os.path.dirname(__file__), "..", "app", "kaggle_train.py")))
        self.assertTrue(result["ok"], result)
        self.assertEqual(fake.push_count, 2)

    def test_missing_cli_fails_cleanly(self):
        def missing(cmd, env):
            raise FileNotFoundError("no kaggle")

        state_path = os.path.join(self.base, "learn", "state.json")
        result = kaggle_cycle.run_train_cycle(
            self._config(), self._feedback(), state_path, runner=missing,
            sleep=lambda s: None,
            today=__import__("datetime").date(2026, 10, 25),
            evaluator=self._fake_evaluator)
        self.assertFalse(result["ok"])
        self.assertIn("Kaggle CLI not found", result["reason"])
        self.assertFalse(learn.load_state(state_path)["cycle_running"])

    def test_second_start_refused_while_running(self):
        state_path = os.path.join(self.base, "learn", "state.json")
        state = learn.load_state(state_path)
        state["cycle_running"] = True
        learn.save_state(state_path, state)
        result = kaggle_cycle.run_train_cycle(
            self._config(), self._feedback(), state_path,
            runner=FakeKaggle(), sleep=lambda s: None)
        self.assertFalse(result["ok"])
        self.assertIn("already running", result["reason"])


if __name__ == "__main__":
    unittest.main()
