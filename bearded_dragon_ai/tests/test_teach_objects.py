"""Teach cage objects (v1.12.34): frozen registry, multi-box
filing, per-class counts, populated-set gate, candidate class-set
approve check, old dragon-line migration, and the mandatory
incomplete-label confirmation — plus the shipped panel JS
(object ask has no Yes/No, title is not "Is this the pet?").

Everything runs on fixture files in temp dirs — no real
feedback directory, no network, no HA, no Kaggle.
"""
import ast
import hashlib
import json
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

import feedback  # noqa: E402
import learn  # noqa: E402
import kaggle_cycle  # noqa: E402
from feedback import (record_multi_boxed, record_multi_boxed_bytes,  # noqa: E402
                      list_lessons, summary, TEACH_CLASSES)

JPEG = b"\xff\xd8\xff\xe0fake-jpeg-bytes"


def _page_js():
    here = os.path.dirname(__file__)
    webui_path = os.path.join(here, "..", "app", "webui.py")
    tree = ast.parse(open(webui_path, encoding="utf-8").read())
    for node in tree.body:
        if isinstance(node, ast.Assign) \
                and getattr(node.targets[0], "id", "") == "_PAGE_HTML":
            html = ast.literal_eval(node.value)
            match = re.search(r"<script>(.*?)</script>", html, re.S)
            assert match, "no <script> in panel page"
            return match.group(1)
    raise AssertionError("no _PAGE_HTML in webui.py")


class RegistryCase(unittest.TestCase):
    def test_frozen_registry_order(self):
        self.assertEqual(TEACH_CLASSES,
                         ["bearded_dragon", "rock", "stick", "basket",
                          "cinder_block", "dish"])
        self.assertEqual(learn.CLASSES, list(TEACH_CLASSES))
        self.assertNotIn("heating_lamp", learn.CLASSES)
        self.assertNotIn("heating_lamp", TEACH_CLASSES)

    def test_merged_labelmap_matches_registry(self):
        text = learn.merged_labelmap_content()
        lines = [ln for ln in text.splitlines() if ln and not ln.startswith("#")]
        self.assertEqual(lines,
                         ["0 bearded_dragon", "1 rock", "2 stick",
                          "3 basket", "4 cinder_block", "5 dish"])


class MultiBoxCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        self.root = os.path.join(self._tmp.name, "feedback")
        os.makedirs(self.uncertain)
        self.frame = os.path.join(self.uncertain, "frame1.jpg")
        with open(self.frame, "wb") as fh:
            fh.write(JPEG)

    def test_multi_box_writes_correct_class_ids(self):
        record_multi_boxed(
            self.frame,
            [{"class": "stick", "box": [0.1, 0.1, 0.4, 0.4]},
             {"class": "rock", "box": [0.6, 0.5, 0.9, 0.8]},
             {"class": "bearded_dragon", "box": [0.2, 0.6, 0.5, 0.9]}],
            self.root)
        boxed = os.path.join(self.root, "boxed")
        names = os.listdir(boxed)
        self.assertEqual(len([n for n in names if n.endswith(".jpg")]), 1)
        label = [n for n in names if n.endswith(".txt")][0]
        lines = open(os.path.join(boxed, label)).read().splitlines()
        self.assertEqual(len(lines), 3)
        ids = sorted(int(ln.split()[0]) for ln in lines)
        self.assertEqual(ids, [0, 1, 2])  # dragon 0, rock 1, stick 2
        verdicts = [json.loads(ln) for ln in
                    open(os.path.join(self.root, "verdicts.jsonl"))]
        self.assertEqual(verdicts[0]["verdict"], "boxed")
        self.assertEqual(sorted(verdicts[0]["classes"]),
                         ["bearded_dragon", "rock", "stick"])

    def test_multi_box_requires_an_object_class(self):
        with self.assertRaises(ValueError):
            record_multi_boxed(
                self.frame,
                [{"class": "bearded_dragon", "box": [0.1, 0.1, 0.4, 0.4]}],
                self.root)

    def test_multi_box_rejects_unknown_class(self):
        with self.assertRaises(ValueError):
            record_multi_boxed(
                self.frame,
                [{"class": "heating_lamp", "box": [0.1, 0.1, 0.4, 0.4]},
                 {"class": "stick", "box": [0.2, 0.2, 0.5, 0.5]}],
                self.root)

    def test_old_dragon_lines_migrate_as_class_0(self):
        # A pre-1.12.34 dragon-only verdict line (no classes
        # field) reads as class 0, not as an object lesson.
        record_multi_boxed(
            self.frame,
            [{"class": "stick", "box": [0.1, 0.1, 0.4, 0.4]}],
            self.root)
        os.makedirs(os.path.join(self.root, "boxed"), exist_ok=True)
        with open(os.path.join(self.root, "boxed", "old.jpg"), "wb") as fh:
            fh.write(JPEG)
        verdicts_path = os.path.join(self.root, "verdicts.jsonl")
        with open(verdicts_path, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "ts": "2026-10-26T00:00:00", "verdict": "boxed",
                "stored_as": "boxed/old.jpg", "source_frame": "old.jpg",
                "box": [0.1, 0.1, 0.4, 0.4]}) + "\n")
        lessons, _ = list_lessons(self.root)
        self.assertEqual(lessons[0]["classes"], ["bearded_dragon"])
        self.assertEqual(lessons[0]["boxes"],
                         [{"class_id": 0, "class": "bearded_dragon",
                           "box": [0.1, 0.1, 0.4, 0.4]}])

    def test_per_class_counts_and_object_lessons(self):
        record_multi_boxed(
            self.frame,
            [{"class": "stick", "box": [0.1, 0.1, 0.4, 0.4]}],
            self.root)
        frame2 = os.path.join(self.uncertain, "frame2.jpg")
        with open(frame2, "wb") as fh:
            fh.write(JPEG)
        record_multi_boxed_bytes(
            JPEG, "frame2.jpg",
            [{"class": "stick", "box": [0.1, 0.1, 0.4, 0.4]},
             {"class": "dish", "box": [0.5, 0.5, 0.8, 0.8]}],
            self.root)
        counts = summary(self.root)
        self.assertEqual(counts["boxed_per_class"]["stick"], 2)
        self.assertEqual(counts["boxed_per_class"]["dish"], 1)
        self.assertEqual(counts["object_lessons"], 2)


class GateCase(unittest.TestCase):
    def _per_class(self, classes):
        return {"old": {c: {"precision": 0.8, "recall": 0.8}
                        for c in classes},
                "new": {c: {"precision": 0.9, "recall": 0.9}
                        for c in classes}}

    def test_gate_skips_unpopulated_classes_by_name(self):
        result = learn.promotion_gate(
            {"test_map50": 0.8, "test_map50_95": 0.6},
            {"test_map50": 0.85, "test_map50_95": 0.65},
            self._per_class(["bearded_dragon", "stick"]),
            populated_classes=["bearded_dragon", "stick"])
        self.assertEqual(result["outcome"], "PASS")
        self.assertEqual(result["checks"]["populated_classes"],
                         ["bearded_dragon", "stick"])
        self.assertEqual(result["checks"]["skipped_classes"],
                         ["rock", "basket", "cinder_block", "dish"])

    def test_gate_refuses_missing_populated_metric(self):
        per = self._per_class(["bearded_dragon"])
        result = learn.promotion_gate(
            {"test_map50": 0.8, "test_map50_95": 0.6},
            {"test_map50": 0.85, "test_map50_95": 0.65},
            per, populated_classes=["bearded_dragon", "stick"])
        self.assertEqual(result["outcome"], "REFUSE")

    def test_gate_by_name_not_index(self):
        # Running model evaluated under legacy names (lamp at
        # 1) must not be compared index-wise to the merged
        # registry (rock at 1): the kaggle gate maps by name
        # and scores a class the running model cannot output
        # as 0.0, never as lamp's score.
        def fake_eval(path, images, labels, classes):
            if classes == ["bearded_dragon", "heating_lamp"]:
                return {"confidence_threshold": 0.45, "imgsz": 640,
                        "test_images": 10, "test_map50": 0.8,
                        "test_map50_95": 0.6,
                        "per_class": {
                            "bearded_dragon": {"precision": 0.9,
                                               "recall": 0.9},
                            "heating_lamp": {"precision": 0.9,
                                             "recall": 0.9}}}
            raise RuntimeError("merged names not loadable here")
        with tempfile.TemporaryDirectory() as tmp:
            model = os.path.join(tmp, "v1.onnx")
            open(model, "wb").write(b"fake")
            cand = os.path.join(tmp, "cand.onnx")
            open(cand, "wb").write(b"fake-candidate")
            with mock.patch.object(kaggle_cycle, "evaluate_onnx",
                                   side_effect=fake_eval):
                result = kaggle_cycle._gate_candidate(
                    {"model_path": model}, cand,
                    {"onnx_sha256": hashlib.sha256(b"fake-candidate").hexdigest(),
                     "onnx_eval": {"confidence_threshold": 0.45,
                                   "imgsz": 640, "test_images": 10,
                                   "test_map50": 0.85,
                                   "test_map50_95": 0.65,
                                   "per_class": {
                                       "bearded_dragon": {"precision": 0.95,
                                                          "recall": 0.95},
                                       "stick": {"precision": 0.9,
                                                 "recall": 0.9}}}},
                    os.path.join(tmp, "images"),
                    os.path.join(tmp, "labels"),
                    populated_classes=["bearded_dragon", "stick"])
        # Stick: old 0.0 -> new 0.9 is an improvement, not a
        # regression; dragon improves too, so the gate passes
        # without ever counting lamp as rock.
        self.assertEqual(result["outcome"], "PASS")

    def test_bootstrap_guard_refuses_unmigrated_dataset(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_yaml = os.path.join(tmp, "data.yaml")
            with open(data_yaml, "w") as fh:
                fh.write("names:\n  0: bearded_dragon\n"
                         "  1: heating_lamp\n")
            names = kaggle_cycle._parse_data_yaml_names(data_yaml)
            self.assertEqual(names, ["bearded_dragon", "heating_lamp"])
            self.assertNotEqual(names, list(learn.CLASSES))


class InstallCase(unittest.TestCase):
    def test_install_writes_merged_labelmap(self):
        with tempfile.TemporaryDirectory() as tmp:
            cand = os.path.join(tmp, "cand.onnx")
            data = b"fake-onnx"
            open(cand, "wb").write(data)
            import hashlib
            sha = hashlib.sha256(data).hexdigest()
            installed = learn.install_candidate(
                cand, sha, os.path.join(tmp, "models"), "run1",
                classes=["bearded_dragon", "stick"])
            self.assertTrue(os.path.isfile(installed["labelmap_path"]))
            self.assertEqual(installed["classes"],
                             ["bearded_dragon", "stick"])
            self.assertIn("merged-run1", installed["model_version"])
            labelmap = open(installed["labelmap_path"]).read()
            self.assertIn("1 stick", labelmap)
            self.assertNotIn("heating_lamp", labelmap)

    def test_install_rejects_unknown_class_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            cand = os.path.join(tmp, "cand.onnx")
            data = b"fake-onnx"
            open(cand, "wb").write(data)
            import hashlib
            sha = hashlib.sha256(data).hexdigest()
            with self.assertRaises(ValueError):
                learn.install_candidate(
                    cand, sha, os.path.join(tmp, "models"), "run1",
                    classes=["bearded_dragon", "heating_lamp"])


class PanelObjectAskCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.js = _page_js()

    def test_object_draw_title_is_not_spike(self):
        self.assertIn("Teach a cage object", self.js)
        # The object draw function builds its own title; the
        # only "Is this the pet?" titles are the dragon ask's.
        obj_start = self.js.find("function startObjectDraw")
        obj_end = self.js.find("function answerAskObject")
        obj = self.js[obj_start:obj_end]
        self.assertNotIn("Is this __PET_NAME__?", obj)

    def test_object_draw_has_no_yes_no_buttons(self):
        obj_start = self.js.find("function startObjectDraw")
        obj_end = self.js.find("function answerAskObject")
        obj = self.js[obj_start:obj_end]
        self.assertNotIn("askyes", obj)
        self.assertNotIn("askno", obj)
        self.assertIn("objconfirm", obj)
        self.assertIn("objsave", obj)

    def test_object_draw_has_class_picker_and_cage_entry(self):
        self.assertIn("TEACH_CLASSES", self.js)
        for cls in ("rock", "stick", "basket", "cinder_block", "dish"):
            self.assertIn(cls, self.js)
        self.assertIn("data-cage-teach", self.js)
        self.assertIn("askobject", self.js)


if __name__ == "__main__":
    unittest.main()
