"""Dataset bootstrap tests (v1.12.54).

The add-on sets up its cumulative Kaggle dataset itself —
no PC seeding or migration steps:

* cycle time: kaggle_cycle.sync_cumulative_dataset calls
  ensure_dataset_ready before merging (create + seed when
  missing, migrate when old-format, finish a half-created
  shell, refuse plainly on anything unexpected);
* sign-in time: PanelState runs the SAME bootstrap when a
  Kaggle login succeeds and records the plain-words outcome
  in learn state ("dataset") — sign-in itself never fails
  because the bootstrap failed.

All Kaggle behaviour is exercised through the stateful fake
CLI below (same runner protocol as test_kaggle_cycle:
``runner(cmd, env)``); nothing here touches a real account.
"""
import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import kaggle_cycle  # noqa: E402
import learn  # noqa: E402
import main as worker_main  # noqa: E402
from config import DEFAULTS  # noqa: E402
from selfconfig import settings_fields  # noqa: E402
from webui import PanelState  # noqa: E402

FAKE_JPG = b"\xff\xd8\xff\xe0FAKE-JPEG-FOR-TESTING\xff\xd9"
USER = "someuser"
KEY = "FAKE-TEST-KEY-NOT-A-REAL-CREDENTIAL"
REF = kaggle_cycle.dataset_ref(USER)
DRAGON = "0 0.500000 0.500000 0.400000 0.400000"
LAMP = "1 0.200000 0.200000 0.100000 0.100000"
OLD = list(kaggle_cycle.OLD_CLASSES)
CURRENT = list(learn.CLASSES)
SPLIT_NAMES = ("train", "valid", "test")


class FakeProc:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _arg(cmd, flag):
    if flag in cmd:
        return cmd[cmd.index(flag) + 1]
    return None


def _write_tree(base, stems_by_split):
    """A lessons package / dataset tree in the shipped
    layout: <split>/images + <split>/labels, class-0 labels."""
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


def _yaml_text(names):
    """data.yaml in the shipped indexed-names format."""
    return ("train: train/images\nval: valid/images\n"
            "test: test/images\nnames:\n" + "".join(
                f"  {i}: {name}\n" for i, name in enumerate(names)))


def _materialise(spec, dest):
    """Write a spec dict as a downloaded dataset tree."""
    for split in SPLIT_NAMES:
        img_dir = os.path.join(dest, split, "images")
        lbl_dir = os.path.join(dest, split, "labels")
        os.makedirs(img_dir, exist_ok=True)
        os.makedirs(lbl_dir, exist_ok=True)
        for stem, lines in (spec["splits"].get(split) or {}).items():
            with open(os.path.join(img_dir, stem + ".jpg"), "wb") as fh:
                fh.write(FAKE_JPG)
            with open(os.path.join(lbl_dir, stem + ".txt"),
                      "w", encoding="utf-8") as fh:
                fh.write("".join(line + "\n" for line in lines))
    if spec.get("names") is not None:
        with open(os.path.join(dest, "data.yaml"), "w",
                  encoding="utf-8") as fh:
            fh.write(_yaml_text(spec["names"]))


def _snapshot(path):
    """Read a dataset dir (a create/version upload, or a
    merged tree) back into a spec dict for assertions."""
    spec = {"names": kaggle_cycle._parse_data_yaml_names(
        os.path.join(path, "data.yaml")), "splits": {}}
    spec["has_metadata"] = os.path.isfile(
        os.path.join(path, "dataset-metadata.json"))
    for split in SPLIT_NAMES:
        stems = {}
        labels_dir = os.path.join(path, split, "labels")
        if os.path.isdir(labels_dir):
            for name in sorted(os.listdir(labels_dir)):
                if name.endswith(".txt"):
                    with open(os.path.join(labels_dir, name),
                              encoding="utf-8") as fh:
                        stems[name[:-4]] = [
                            line for line in
                            fh.read().splitlines() if line.strip()]
        spec["splits"][split] = stems
    return spec


def _all_lines(spec):
    return [line for split in spec["splits"].values()
            for lines in split.values() for line in lines]


class BootstrapFakeKaggle:
    """Stateful fake `kaggle` CLI for bootstrap tests.

    spec: None -> the dataset does not exist (download
    fails); otherwise {"names": [...] | None, "splits":
    {split: {stem: [label lines]}}} — names None with empty
    splits is the half-created shell an interrupted create
    leaves. create/version snapshot the uploaded dir and
    adopt it as the dataset, like Kaggle. Kernel verbs mirror
    tests.test_kaggle_cycle.FakeKaggle's output contract.
    """

    def __init__(self, spec=None, private=True, create_rc=0):
        self.spec = spec
        self.private = private
        self.create_rc = create_rc
        self.calls = []
        self.created = []
        self.versioned = []
        self.version = 1
        self.push_count = 0
        self.expected_hash = ""
        self.on_output = None

    def verbs(self, *words):
        return [c for c in self.calls
                if c[1:1 + len(words)] == list(words)]

    def __call__(self, cmd, env=None):
        cmd = list(cmd)
        self.calls.append(cmd)
        if cmd[1:3] == ["datasets", "list"]:
            if self.private is None:
                return FakeProc(0, "not json")
            return FakeProc(0, json.dumps(
                [{"ref": REF, "is_private": self.private}]))
        if cmd[1:3] == ["datasets", "download"]:
            if self.spec is None:
                return FakeProc(1, "", "404 Not Found")
            _materialise(self.spec, _arg(cmd, "-p"))
            return FakeProc(0, "downloaded")
        if cmd[1:3] == ["datasets", "create"]:
            if self.create_rc != 0:
                return FakeProc(self.create_rc, "", "create boom")
            snap = _snapshot(_arg(cmd, "-p"))
            self.created.append(snap)
            self.spec = {"names": snap["names"],
                         "splits": snap["splits"]}
            return FakeProc(0, "created")
        if cmd[1:3] == ["datasets", "version"]:
            snap = _snapshot(_arg(cmd, "-p"))
            self.versioned.append(snap)
            self.spec = {"names": snap["names"],
                         "splits": snap["splits"]}
            self.version += 1
            return FakeProc(0, "version created")
        if cmd[1:3] == ["datasets", "status"]:
            if self.spec is None:
                # The real CLI fails status for a dataset that
                # does not exist (404) — the download-failure
                # probe in ensure_dataset_ready relies on it.
                return FakeProc(1, "", "404 Not Found")
            return FakeProc(0, json.dumps(
                {"status": "ready",
                 "current_version_number": self.version}))
        if cmd[1:3] == ["kernels", "push"]:
            self.push_count += 1
            return FakeProc(0, "Kernel version 3 successfully pushed. "
                               "Please check progress at http://x/")
        if cmd[1:3] == ["kernels", "status"]:
            return FakeProc(0, f"'{cmd[3]}' has status \"COMPLETE\"")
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
                        "bearded_dragon": {"precision": 0.9,
                                           "recall": 0.85},
                        "heating_lamp": {"precision": 0.8,
                                         "recall": 0.75}},
                    "confidence_threshold": 0.45, "imgsz": 640,
                    "test_images": test_count},
                "dataset": {"data_yaml_sha256": self.expected_hash},
            }
            with open(os.path.join(out_dir, "run_summary.json"),
                      "w") as fh:
                json.dump(summary, fh)
            return FakeProc(0, "downloaded")
        return FakeProc(1, "", "unknown command")


def _package(base, stems=("p1", "p2")):
    pkg = os.path.join(base, "pkg")
    _write_tree(pkg, {"train": list(stems), "valid": [], "test": []})
    return pkg


class BootstrapSyncCase(unittest.TestCase):
    def setUp(self):
        self.base = tempfile.mkdtemp(prefix="bootstrap-sync-")
        self.addCleanup(shutil.rmtree, self.base, True)
        self.staging = os.path.join(self.base, "staging")

    def test_missing_dataset_is_created_private_and_seeded(self):
        fake = BootstrapFakeKaggle(spec=None, private=True)
        result = kaggle_cycle.sync_cumulative_dataset(
            self.staging, _package(self.base), fake, USER, KEY)
        self.assertEqual(result["bootstrap"]["action"], "seeded")
        self.assertEqual(len(fake.created), 1)
        created = fake.created[0]
        # The create upload carries the metadata file the verb
        # needs and the merged class registry; privacy was
        # verified on the result (private=True here) before
        # the run proceeded.
        self.assertTrue(created["has_metadata"])
        self.assertEqual(created["names"], CURRENT)
        self.assertEqual(sorted(created["splits"]["train"]), ["p1", "p2"])
        # The same run proceeded: merged tree == the package.
        self.assertEqual(result["counts"]["train"], 2)
        self.assertEqual(_snapshot(result["merged_dir"])["names"],
                         CURRENT)

    def test_old_dataset_is_migrated_in_the_same_run(self):
        old = {"names": OLD, "splits": {
            "train": {"drag": [DRAGON], "both": [DRAGON, LAMP],
                      "lamp": [LAMP]},
            "valid": {"v1": [DRAGON]},
            "test": {"t1": [LAMP, DRAGON]}}}
        fake = BootstrapFakeKaggle(spec=old, private=True)
        result = kaggle_cycle.sync_cumulative_dataset(
            self.staging, _package(self.base), fake, USER, KEY)
        boot = result["bootstrap"]
        self.assertEqual(boot["action"], "migrated")
        self.assertEqual(boot["lamp_lines_stripped"], 3)
        self.assertEqual(boot["emptied_excluded"], 1)
        merged = _snapshot(result["merged_dir"])
        self.assertEqual(merged["names"], CURRENT)
        # The lamp-only picture is gone; no lamp line survives
        # anywhere in the merged tree.
        self.assertNotIn("lamp", merged["splits"]["train"])
        self.assertFalse(any(line.startswith("1 ")
                             for line in _all_lines(merged)))
        self.assertEqual(merged["splits"]["train"]["both"], [DRAGON])
        # At sync time the upload is deferred to the cycle's
        # own version step: nothing was versioned yet, and the
        # dataset on Kaggle still holds the old registry.
        self.assertEqual(fake.versioned, [])
        self.assertEqual(fake.spec["names"], OLD)

    def test_current_dataset_is_not_touched(self):
        current = {"names": CURRENT, "splits": {
            "train": {"c1": [DRAGON]}, "valid": {}, "test": {}}}
        fake = BootstrapFakeKaggle(spec=current, private=True)
        result = kaggle_cycle.sync_cumulative_dataset(
            self.staging, _package(self.base), fake, USER, KEY)
        self.assertEqual(result["bootstrap"]["action"], "none")
        self.assertEqual(fake.created, [])
        self.assertEqual(fake.versioned, [])
        self.assertIn("c1", _snapshot(
            result["merged_dir"])["splits"]["train"])

    def test_legacy_dataset_without_data_yaml_is_left_alone(self):
        legacy = {"names": None, "splits": {
            "train": {"c1": [DRAGON]}, "valid": {}, "test": {}}}
        fake = BootstrapFakeKaggle(spec=legacy, private=True)
        result = kaggle_cycle.sync_cumulative_dataset(
            self.staging, _package(self.base), fake, USER, KEY)
        self.assertEqual(result["bootstrap"]["action"], "none")
        self.assertEqual(fake.created, [])
        self.assertEqual(fake.versioned, [])

    def test_create_failure_refuses_plainly(self):
        fake = BootstrapFakeKaggle(spec=None, private=True, create_rc=1)
        with self.assertRaises(kaggle_cycle.CycleError) as ctx:
            kaggle_cycle.sync_cumulative_dataset(
                self.staging, _package(self.base), fake, USER, KEY)
        self.assertIn("dataset create failed", str(ctx.exception))
        self.assertEqual(fake.versioned, [])
        self.assertEqual(fake.push_count, 0)

    def test_created_but_unverifiable_privacy_refuses(self):
        fake = BootstrapFakeKaggle(spec=None, private=False)
        with self.assertRaises(kaggle_cycle.PrivacyRefused):
            kaggle_cycle.sync_cumulative_dataset(
                self.staging, _package(self.base), fake, USER, KEY)
        self.assertEqual(len(fake.created), 1)   # it WAS created
        self.assertEqual(fake.versioned, [])     # never used
        self.assertEqual(fake.push_count, 0)

    def test_empty_shell_from_an_interrupted_create_is_seeded(self):
        # A previous create succeeded but the seed/upload never
        # landed: the dataset exists as an empty shell. The
        # next run recognises it and seeds it in place.
        shell = {"names": None, "splits": {"train": {}, "valid": {},
                                           "test": {}}}
        fake = BootstrapFakeKaggle(spec=shell, private=True)
        result = kaggle_cycle.sync_cumulative_dataset(
            self.staging, _package(self.base), fake, USER, KEY)
        self.assertEqual(result["bootstrap"]["action"], "seeded")
        self.assertEqual(fake.created, [])       # no second create
        self.assertEqual(result["counts"]["train"], 2)
        self.assertEqual(_snapshot(result["merged_dir"])["names"],
                         CURRENT)

    def test_shell_without_a_package_refuses_plainly(self):
        shell = {"names": None, "splits": {"train": {}, "valid": {},
                                           "test": {}}}
        fake = BootstrapFakeKaggle(spec=shell, private=True)
        with self.assertRaises(kaggle_cycle.CycleError) as ctx:
            kaggle_cycle.ensure_dataset_ready(
                self.staging, fake, USER, KEY)
        self.assertIn("no training dataset exists yet",
                      str(ctx.exception))
        self.assertIn("no packaged lessons", str(ctx.exception))

    def test_old_dataset_with_an_unexpected_class_refuses(self):
        bad = {"names": OLD, "splits": {
            "train": {"x": ["4 0.5 0.5 0.2 0.2"]}, "valid": {},
            "test": {}}}
        fake = BootstrapFakeKaggle(spec=bad, private=True)
        with self.assertRaises(kaggle_cycle.CycleError) as ctx:
            kaggle_cycle.sync_cumulative_dataset(
                self.staging, _package(self.base), fake, USER, KEY)
        self.assertIn("unexpected class id 4", str(ctx.exception))
        self.assertEqual(fake.versioned, [])
        self.assertEqual(fake.spec["names"], OLD)

    def test_unknown_registry_refuses(self):
        weird = {"names": ["cat", "dog"], "splits": {
            "train": {"x": [DRAGON]}, "valid": {}, "test": {}}}
        fake = BootstrapFakeKaggle(spec=weird, private=True)
        with self.assertRaises(kaggle_cycle.CycleError) as ctx:
            kaggle_cycle.sync_cumulative_dataset(
                self.staging, _package(self.base), fake, USER, KEY)
        self.assertIn("neither the old heating_lamp registry",
                      str(ctx.exception))
        self.assertEqual(fake.created, [])
        self.assertEqual(fake.versioned, [])


class BootstrapCycleCase(unittest.TestCase):
    """The cycle-time backstop: full run_train_cycle runs
    where no sign-in-time bootstrap ever ran. Fixtures mirror
    tests.test_kaggle_cycle.TestOrchestrator."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = self._tmp.name
        self.state_path = os.path.join(self.base, "learn", "state.json")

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

    def _run(self, fake, feedback):
        def set_hash(cmd, env):
            out_dir = _arg(cmd, "-p")
            merged = os.path.join(
                os.path.dirname(out_dir), "dataset", "merged")
            fake.expected_hash = learn._sha256(
                os.path.join(merged, "data.yaml"))

        fake.on_output = set_hash
        return kaggle_cycle.run_train_cycle(
            self._config(), feedback, self.state_path, runner=fake,
            sleep=lambda s: None, today=date(2026, 10, 25),
            evaluator=self._fake_evaluator,
            script_src=os.path.abspath(os.path.join(
                os.path.dirname(__file__), "..", "app",
                "kaggle_train.py")))

    def test_cycle_seeds_a_missing_dataset_and_proceeds(self):
        # Pre-stage a prepared package (all splits populated)
        # so the run is deterministic; the dataset itself does
        # not exist on Kaggle.
        _base, package_dir, _wm = learn.learn_paths(self.state_path)
        _write_tree(package_dir, {"train": ["p1", "p2"],
                                  "valid": ["pv"], "test": ["pt"]})
        with open(os.path.join(package_dir, "data.yaml"), "w",
                  encoding="utf-8") as fh:
            fh.write(kaggle_cycle._data_yaml_text())
        state = learn.default_state()
        state.update({"status": "prepared",
                      "package": {"merged": 4, "out_dir": package_dir}})
        learn.save_state(self.state_path, state)
        fake = BootstrapFakeKaggle(spec=None, private=True)
        result = self._run(fake, os.path.join(self.base, "feedback"))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status"], "awaiting_approval")
        self.assertEqual(
            result["bootstrap"],
            "Seeded the training dataset from the app — no PC "
            "step needed")
        self.assertEqual(len(fake.created), 1)
        self.assertTrue(fake.created[0]["has_metadata"])
        self.assertEqual(fake.created[0]["names"], CURRENT)
        self.assertEqual(fake.push_count, 1)
        state = learn.load_state(self.state_path)
        self.assertEqual(state["last_cycle"]["bootstrap"],
                         result["bootstrap"])
        self.assertFalse(state["cycle_running"])

    def test_cycle_create_failure_trains_nothing(self):
        fake = BootstrapFakeKaggle(spec=None, private=True, create_rc=1)
        result = self._run(fake, self._feedback())
        self.assertFalse(result["ok"])
        self.assertIn("dataset create failed", result["reason"])
        self.assertEqual(fake.push_count, 0)
        state = learn.load_state(self.state_path)
        self.assertFalse(state["cycle_running"])
        self.assertIn("dataset create failed", state["last_error"])


# ------------------------------------------------------------ panel

class _SaveStub:
    """on_save double: PanelState expects the writer's
    (ok, message) tuple back."""

    def __init__(self):
        self.saved = []

    def __call__(self, settings):
        self.saved.append(dict(settings))
        return True, "Settings saved."


class SigninBootstrapCase(unittest.TestCase):
    def setUp(self):
        self.base = tempfile.mkdtemp(prefix="bootstrap-signin-")
        self.addCleanup(shutil.rmtree, self.base, True)
        self.state_path = os.path.join(self.base, "learn_state.json")

    def _panel(self, **kw):
        # Same construction as tests.test_learn_panel: real
        # defaults, real field list, masked panel settings.
        current = dict(DEFAULTS)
        current.update({"camera_entity": "camera.terrarium",
                        "scan_interval": 10})
        kw.setdefault("settings", worker_main.panel_settings(current))
        kw.setdefault("settings_fields", settings_fields())
        kw.setdefault("on_save", _SaveStub())
        kw.setdefault("learn_state_path", self.state_path)
        return PanelState("camera.terrarium", "model.onnx",
                          os.path.join(self.base, "snaps"),
                          os.path.join(self.base, "unc"), **kw)

    def _dataset_record(self):
        return learn.load_state(self.state_path).get("dataset")

    def _feedback(self, days=1, boxed_per_day=2):
        fb = os.path.join(self.base, "review")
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

    def test_signin_records_a_created_dataset(self):
        seen = {}

        def bootstrapper(username, key):
            seen["creds"] = (username, key)
            return {"action": "seeded"}

        state = self._panel(learn_bootstrapper=bootstrapper)
        ok, msg = state.learn_signin(USER, KEY)
        self.assertTrue(ok)
        # The bootstrap ran with the just-typed credentials.
        self.assertEqual(seen["creds"], (USER, KEY))
        self.assertIn("Training dataset created from the app", msg)
        record = self._dataset_record()
        self.assertEqual(record["action"], "created")
        self.assertIn("no PC step needed", record["text"])
        self.assertTrue(record["date"])
        # The panel status surface carries it too.
        self.assertEqual(state.learn_status()["dataset"]["action"],
                         "created")

    def test_signin_records_migrated_and_ready_outcomes(self):
        state = self._panel(learn_bootstrapper=lambda u, k: {
            "action": "migrated", "lamp_lines_stripped": 3,
            "emptied_excluded": 1})
        ok, msg = state.learn_signin(USER, KEY)
        self.assertTrue(ok)
        record = self._dataset_record()
        self.assertEqual(record["action"], "migrated")
        self.assertIn("3 heating-lamp labels removed", record["text"])
        self.assertIn("1 lamp-only pictures left out", record["text"])

        state2 = self._panel(learn_bootstrapper=lambda u, k: {
            "action": "none"})
        ok, msg = state2.learn_signin(USER, KEY)
        self.assertTrue(ok)
        self.assertEqual(self._dataset_record()["action"], "ready")

    def test_signin_survives_a_bootstrap_failure(self):
        def boom(username, key):
            raise RuntimeError("kaggle exploded")

        state = self._panel(learn_bootstrapper=boom)
        ok, msg = state.learn_signin(USER, KEY)
        self.assertTrue(ok)  # the login itself still succeeded
        self.assertIn("Signed in to Kaggle", msg)
        self.assertIn("Dataset check failed — kaggle exploded", msg)
        record = self._dataset_record()
        self.assertEqual(record["action"], "failed")
        self.assertEqual(record["detail"], "kaggle exploded")
        # Sign-in state itself was recorded normally.
        signed = learn.load_state(self.state_path)
        self.assertEqual(signed["username"], USER)
        self.assertTrue(signed["token_set"])

    def test_signin_records_waiting_when_nothing_to_seed_yet(self):
        def no_package(username, key):
            raise kaggle_cycle.CycleError(
                "no training dataset exists yet and there are no "
                "packaged lessons to seed it with — the dataset "
                "is created automatically once lessons are "
                "packaged")

        state = self._panel(learn_bootstrapper=no_package)
        ok, msg = state.learn_signin(USER, KEY)
        self.assertTrue(ok)
        self.assertEqual(self._dataset_record()["action"], "waiting")

    def test_real_bootstrap_at_signin_seeds_a_missing_dataset(self):
        # No injected bootstrapper: _bootstrap_outcome (the
        # entry the sign-in thread runs) drives the real
        # ensure_dataset_ready through the fake CLI runner,
        # staging the seed package from the feedback root.
        fake = BootstrapFakeKaggle(spec=None, private=True)
        state = self._panel(feedback_root=self._feedback(),
                            learn_test_runner=fake)
        outcome = state._bootstrap_outcome(USER, KEY)
        self.assertEqual(outcome["action"], "created")
        self.assertEqual(len(fake.created), 1)
        self.assertTrue(fake.created[0]["has_metadata"])
        self.assertEqual(fake.created[0]["names"], CURRENT)
        self.assertEqual(self._dataset_record()["action"], "created")
        # The lessons were staged by the bootstrap's provider.
        self.assertEqual(learn.load_state(self.state_path)["status"],
                         "prepared")

    def test_real_bootstrap_at_signin_migrates_an_old_dataset(self):
        old = {"names": OLD, "splits": {
            "train": {"both": [DRAGON, LAMP], "lamp": [LAMP]},
            "valid": {}, "test": {}}}
        fake = BootstrapFakeKaggle(spec=old, private=True)
        state = self._panel(learn_test_runner=fake)
        outcome = state._bootstrap_outcome(USER, KEY)
        self.assertEqual(outcome["action"], "migrated")
        self.assertEqual(fake.created, [])
        self.assertEqual(len(fake.versioned), 1)
        self.assertEqual(fake.versioned[0]["names"], CURRENT)
        self.assertFalse(any(line.startswith("1 ")
                             for line in _all_lines(fake.versioned[0])))
        self.assertNotIn("lamp", fake.versioned[0]["splits"]["train"])
        # No lessons were staged for a migration.
        _base, package_dir, _wm = learn.learn_paths(self.state_path)
        self.assertFalse(os.path.exists(package_dir))

    def test_bootstrap_defers_to_a_running_cycle(self):
        state_file = learn.default_state()
        state_file["cycle_running"] = True
        learn.save_state(self.state_path, state_file)
        fake = BootstrapFakeKaggle(spec=None, private=True)
        state = self._panel(learn_test_runner=fake)
        outcome = state._bootstrap_outcome(USER, KEY)
        self.assertEqual(outcome["action"], "deferred")
        self.assertEqual(fake.calls, [])


if __name__ == "__main__":
    unittest.main()
