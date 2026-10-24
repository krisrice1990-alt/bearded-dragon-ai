"""NCNN backend + armv7 engine-selection tests (stubbed ncnn module).

The real ncnn armv7l wheel cannot import on this x86_64 host, so these
tests inject a fake `ncnn` module whose Net returns a canned YOLO
output tensor; decode/selection logic is then checked exactly. The
real-wheel proof is separate (QEMU armv7 emulation run, 2026-10-24
hardware package): NCNN 0.6984 vs ONNX 0.6979 on the labelled photo,
70/70 presence agreement over the prepared test set.
"""
import hashlib
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import detector as detector_mod
from detector import DetectorUnavailable, MotionDetector, make_detector
from ncnn_detector import NcnnDetector, _param_blob_names

PARAM_TEXT = "7767517\n2 2\nInput in0 0 1 in0\nStub outlayer 1 1 in0 out0\n"

# Canned YOLO output, (4 + nc, N) layout like the real model:
# cand0: clear class-0 hit; cand1: overlapping weaker duplicate (NMS
# food); cand2: below the 0.45 presence threshold.
CANNED = np.array(
    [
        [160.0, 162.0, 40.0],   # cx
        [160.0, 160.0, 40.0],   # cy
        [64.0, 64.0, 20.0],     # w
        [64.0, 64.0, 20.0],     # h
        [0.90, 0.80, 0.30],     # class 0 score
        [0.10, 0.05, 0.60],     # class 1 score
    ],
    dtype=np.float32,
)


class FakeMat:
    def __init__(self, array=None, batch_index=None):
        if array is None:
            self._arr = None
        elif batch_index is not None:
            self._arr = np.asarray(array)[batch_index]
        else:
            self._arr = np.asarray(array)

    def numpy(self):
        return self._arr


class FakeExtractor:
    def __init__(self, net):
        self._net = net
        self.inputs = {}

    def input(self, name, mat):
        self.inputs[name] = mat
        return 0

    def extract(self, name):
        self._net.extracted.append(name)
        return 0, FakeMat(self._net.canned.copy())


class FakeNet:
    canned = CANNED

    def __init__(self):
        self.loaded_param = None
        self.loaded_model = None
        self.extracted = []

    def load_param(self, path):
        self.loaded_param = path
        return 0 if "badparam" not in path else -1

    def load_model(self, path):
        self.loaded_model = path
        return 0 if "badmodel" not in path else -1

    def create_extractor(self):
        return FakeExtractor(self)


def fake_ncnn_module():
    return types.SimpleNamespace(Net=FakeNet, Mat=FakeMat)


def _write(directory, name, data: bytes) -> str:
    path = os.path.join(directory, name)
    with open(path, "wb") as fh:
        fh.write(data)
    return path


def _sha(path) -> str:
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


class NcnnModuleFixture(unittest.TestCase):
    def setUp(self):
        self._saved = sys.modules.get("ncnn", "ABSENT")
        sys.modules["ncnn"] = fake_ncnn_module()
        self.addCleanup(self._restore)

    def _restore(self):
        if self._saved == "ABSENT":
            sys.modules.pop("ncnn", None)
        else:
            sys.modules["ncnn"] = self._saved


class TestNcnnDetector(NcnnModuleFixture):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp()
        self.param = _write(self.tmp, "m.ncnn.param", PARAM_TEXT.encode())
        self.bin = _write(self.tmp, "m.ncnn.bin", b"\x00\x01\x02\x03")

    def test_detect_decodes_like_onnx(self):
        det = NcnnDetector(
            self.param, self.bin, confidence_threshold=0.45,
            class_names=("bearded_dragon", "heating_lamp"),
        )
        dets = det.detect(np.zeros((640, 640, 3), dtype=np.uint8))
        # Decode takes the argmax class per candidate: cand1 is a
        # weaker duplicate of cand0 and is NMS-dropped; cand2's best
        # class is heating_lamp (0.60), so it survives as a lamp.
        by_label = {d.label: d for d in dets}
        self.assertIn("bearded_dragon", by_label)
        dragon = by_label["bearded_dragon"]
        self.assertAlmostEqual(dragon.confidence, 0.90, places=5)
        # 640x640 frame -> letterbox scale 0.5, no padding:
        # box = (160-32)/320 .. (160+32)/320
        self.assertAlmostEqual(dragon.x1, 0.4, places=5)
        self.assertAlmostEqual(dragon.y1, 0.4, places=5)
        self.assertAlmostEqual(dragon.x2, 0.6, places=5)
        self.assertAlmostEqual(dragon.y2, 0.6, places=5)
        self.assertEqual(len([d for d in dets if d.label == "bearded_dragon"]), 1)
        self.assertEqual(det.mode, "model")
        self.assertEqual(det._in_blob, "in0")
        self.assertEqual(det._out_blob, "out0")

    def test_missing_files_raise(self):
        with self.assertRaises(DetectorUnavailable):
            NcnnDetector(os.path.join(self.tmp, "nope.param"), self.bin)
        with self.assertRaises(DetectorUnavailable):
            NcnnDetector(self.param, os.path.join(self.tmp, "nope.bin"))

    def test_hash_verification(self):
        det = NcnnDetector(
            self.param, self.bin,
            param_sha256=_sha(self.param), bin_sha256=_sha(self.bin),
        )
        self.assertEqual(det.mode, "model")
        with self.assertRaises(DetectorUnavailable):
            NcnnDetector(self.param, self.bin, param_sha256="0" * 64)
        with self.assertRaises(DetectorUnavailable):
            NcnnDetector(self.param, self.bin, bin_sha256="f" * 64)

    def test_unloadable_param_raises(self):
        bad = _write(self.tmp, "badparam.ncnn.param", PARAM_TEXT.encode())
        with self.assertRaises(DetectorUnavailable):
            NcnnDetector(bad, self.bin)

    def test_ncnn_module_missing_raises(self):
        sys.modules["ncnn"] = None  # makes `import ncnn` raise ImportError
        with self.assertRaises(DetectorUnavailable):
            NcnnDetector(self.param, self.bin)


class TestParamBlobNames(unittest.TestCase):
    def test_parse(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(tmp, "m.param", PARAM_TEXT.encode())
            self.assertEqual(_param_blob_names(path), ("in0", "out0"))

    def test_fallback_on_unparsable(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(tmp, "m.param", b"")
            self.assertEqual(_param_blob_names(path), ("in0", "out0"))


class TestEngineSelection(NcnnModuleFixture):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp()
        self.param = _write(self.tmp, "bearded_dragon.ncnn.param",
                            PARAM_TEXT.encode())
        self.bin = _write(self.tmp, "bearded_dragon.ncnn.bin", b"\x00")
        self.model_path = os.path.join(self.tmp, "bearded_dragon.onnx")

    def test_ncnn_paths_derivation(self):
        param, bin_ = detector_mod._ncnn_model_paths(
            {}, "/share/animal_detector/bearded_dragon.onnx")
        self.assertEqual(param, "/share/animal_detector/bearded_dragon.ncnn.param")
        self.assertEqual(bin_, "/share/animal_detector/bearded_dragon.ncnn.bin")
        param, bin_ = detector_mod._ncnn_model_paths(
            {"ncnn_model_param": "/x/p", "ncnn_model_bin": "/x/b"},
            "/share/animal_detector/bearded_dragon.onnx")
        self.assertEqual((param, bin_), ("/x/p", "/x/b"))

    @mock.patch("platform.machine", return_value="armv7l")
    def test_armv7_picks_ncnn(self, _m):
        config = {
            "model_path": self.model_path,  # .onnx itself absent: fine
            "ncnn_model_param": self.param,
            "ncnn_model_bin": self.bin,
            "confidence_threshold": 0.45,
        }
        det, mode = make_detector(config)
        self.assertIsInstance(det, NcnnDetector)
        self.assertEqual(mode, "model")

    @mock.patch("platform.machine", return_value="armv7l")
    def test_armv7_derived_paths_used(self, _m):
        # model file placed beside model_path with the derived names
        config = {"model_path": self.model_path,
                  "confidence_threshold": 0.45}
        det, mode = make_detector(config)
        self.assertIsInstance(det, NcnnDetector)
        self.assertEqual(mode, "model")

    @mock.patch("platform.machine", return_value="armv7l")
    def test_armv7_missing_ncnn_files_falls_back_loudly(self, _m):
        config = {"model_path": "/nonexistent_dir_xyz/model.onnx",
                  "confidence_threshold": 0.45}
        det, mode = make_detector(config)
        self.assertIsInstance(det, MotionDetector)
        self.assertEqual(mode, "motion (model unavailable)")

    @mock.patch("platform.machine", return_value="x86_64")
    def test_x86_64_ignores_ncnn(self, _m):
        config = {"model_path": "/nonexistent_dir_xyz/model.onnx",
                  "confidence_threshold": 0.45}
        det, mode = make_detector(config)
        self.assertIsInstance(det, MotionDetector)
        self.assertTrue(mode.startswith("motion"))


if __name__ == "__main__":
    unittest.main()
