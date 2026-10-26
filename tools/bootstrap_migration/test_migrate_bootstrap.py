"""Tests for migrate_bootstrap.py (stdlib only, synthetic trees only).

Run from this directory:  python3 -m unittest test_migrate_bootstrap -v
These tests never touch Kaggle, a real dataset, or live HA.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "migrate_bootstrap.py")


def build_tree(root, cases):
    os.makedirs(root, exist_ok=True)
    with open(os.path.join(root, "data.yaml"), "w") as fh:
        fh.write("train: train/images\nval: valid/images\n"
                 "test: test/images\nnames:\n"
                 "  0: bearded_dragon\n  1: heating_lamp\n")
    for split, items in cases.items():
        os.makedirs(os.path.join(root, split, "images"))
        os.makedirs(os.path.join(root, split, "labels"))
        for stem, label in items:
            with open(os.path.join(root, split, "images",
                                   stem + ".jpg"), "wb") as fh:
                fh.write(b"fake-jpeg")
            with open(os.path.join(root, split, "labels",
                                   stem + ".txt"), "w") as fh:
                fh.write(label)


CASES = {
    "train": [("d1", "0 0.5 0.5 0.2 0.2\n"),
              ("dl1", "0 0.5 0.5 0.2 0.2\n1 0.8 0.2 0.1 0.1\n"),
              ("l1", "1 0.8 0.2 0.1 0.1\n")],
    "valid": [("dl2", "0 0.4 0.4 0.3 0.3\n1 0.9 0.9 0.05 0.05\n"),
              ("l2", "1 0.5 0.5 0.2 0.2\n")],
    "test": [("d2", "0 0.5 0.5 0.2 0.2\n")],
}


class MigrateCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="migrate-test-")
        self.src = os.path.join(self.tmp, "src")
        build_tree(self.src, CASES)
        self.out = os.path.join(self.tmp, "out")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_script(self, *args):
        return subprocess.run(
            [sys.executable, SCRIPT, "--input", self.src,
             "--output", self.out, *args],
            capture_output=True, text=True)

    def test_dry_run_writes_nothing(self):
        proc = self.run_script()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(report["totals"]["images"], 6)
        self.assertEqual(report["totals"]["lamp_lines_stripped"], 4)
        self.assertEqual(report["totals"]["kept"], 4)
        self.assertEqual(report["totals"]["emptied"], 2)
        self.assertFalse(os.path.exists(self.out))

    def test_apply_quarantines_emptied(self):
        proc = self.run_script("--apply")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(report["validation"],
                         "passed (new 6-class registry)")
        with open(os.path.join(self.out, "train", "labels",
                               "dl1.txt")) as fh:
            self.assertEqual(fh.read(), "0 0.5 0.5 0.2 0.2\n")
        with open(os.path.join(self.out, "data.yaml")) as fh:
            self.assertIn("  1: rock\n", fh.read())
        # Emptied images are NOT in the training tree.
        self.assertFalse(os.path.exists(os.path.join(
            self.out, "train", "images", "l1.jpg")))
        # ... but preserved in quarantine, with original labels.
        q = self.out + ".quarantine"
        with open(os.path.join(q, "train", "labels", "l1.txt")) as fh:
            self.assertIn("1 0.8", fh.read())
        # Input untouched.
        with open(os.path.join(self.src, "train", "labels",
                               "l1.txt")) as fh:
            self.assertIn("1 0.8", fh.read())

    def test_keep_negative_requires_review_flag(self):
        proc = self.run_script("--apply", "--keep-emptied-as-negative")
        self.assertEqual(proc.returncode, 2)
        self.assertFalse(os.path.exists(self.out))
        proc = self.run_script("--apply", "--keep-emptied-as-negative",
                               "--confirm-reviewed-emptied")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(report["emptied_kept_as_negative"],
                         ["train/l1", "valid/l2"])
        self.assertEqual(report["totals"]["output_images"], 6)

    def test_unknown_class_refuses_with_no_output(self):
        with open(os.path.join(self.src, "test", "labels",
                               "d2.txt"), "a") as fh:
            fh.write("2 0.5 0.5 0.2 0.2\n")
        proc = self.run_script("--apply")
        self.assertEqual(proc.returncode, 2)
        self.assertFalse(os.path.exists(self.out))

    def test_already_migrated_refuses(self):
        # A tree whose data.yaml is already the merged registry is
        # not the old bootstrap set: refuse, never re-migrate.
        proc = self.run_script("--apply")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        second = subprocess.run(
            [sys.executable, SCRIPT, "--input", self.out,
             "--output", os.path.join(self.tmp, "out2"), "--apply"],
            capture_output=True, text=True)
        self.assertEqual(second.returncode, 2)


if __name__ == "__main__":
    unittest.main()
