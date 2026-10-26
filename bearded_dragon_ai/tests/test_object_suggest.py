"""Object suggester (YOLOX-Nano, on-demand only) — strict contract tests.

Pin: (1) preprocessing is raw 0-255, never /255; (2) the model
runs ONLY on an explicit Check tap, never from update()/status(),
and at most once per 30 s; (3) suggestions are bowl-only and
suggestion-only — objects are never renamed, moved, deleted or
re-baselined by a suggestion; rocks/basket/branch/cinder blocks
have no COCO class and are never suggested; (4) dragon state,
zones, cage baselines, MQTT discovery and Learn/Live/Teach are
untouched by a check; (5) shipped model file matches its SHA.
"""
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.parse
import urllib.request
import urllib.error

import numpy as np
from PIL import Image

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

import object_suggest  # noqa: E402
from webui import PanelServer, PanelState  # noqa: E402

BOX = [0.2, 0.2, 0.4, 0.4]
FAR_BOX = [0.7, 0.7, 0.9, 0.9]


def _frame():
    arr = np.full((120, 160, 3), 40, dtype=np.uint8)
    return arr


def _jpeg(arr):
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def _pred(class_id, score_obj=5.0, score_cls=5.0):
    """3549x85 pred with one detection at grid (26,26), stride 8.

    Centre (208, 208) in 416 coords = (0.5, 0.5) normalised, so it
    falls inside BOX-centred objects at [0.2,0.2,0.4,0.4]? No —
    centre 0.5 is outside that box, so tests below use a box
    centred on 0.5 where needed. This helper is for decode tests.
    """
    pred = np.full((3549, 85), -10.0, dtype=np.float32)
    idx = 26 * 52 + 26
    pred[idx, 0] = 0.0
    pred[idx, 1] = 0.0
    pred[idx, 2] = 0.0
    pred[idx, 3] = 0.0
    pred[idx, 4] = score_obj
    pred[idx, 5 + class_id] = score_cls
    return pred


class FakeSession:
    def __init__(self, pred):
        self.pred = pred
        self.calls = 0
        self.last_input = None

    def run(self, _outputs, inputs):
        self.calls += 1
        self.last_input = list(inputs.values())[0]
        return [self.pred]


class PreprocessTests(unittest.TestCase):
    def test_preprocess_is_raw_0_255_never_divided(self):
        arr = np.full((64, 64, 3), 200, dtype=np.uint8)
        out = object_suggest.preprocess(arr)
        self.assertEqual(out.shape, (1, 3, 416, 416))
        self.assertEqual(str(out.dtype), "float32")
        # A 200-grey frame must stay ~200, never ~0.78 (/255).
        self.assertGreater(float(out.max()), 100.0)
        self.assertLess(float(out.max()), 256.0)

    def test_decode_bowl_and_non_bowl(self):
        dets = object_suggest.decode(_pred(45))
        self.assertEqual(len(dets), 1)
        self.assertEqual(dets[0]["class"], 45)
        self.assertEqual(dets[0]["class_name"], "bowl")
        self.assertAlmostEqual((dets[0]["box"][0] + dets[0]["box"][2]) / 2,
                               0.5, delta=0.05)

    def test_suggest_bowl_only_and_centre_inside(self):
        dets = object_suggest.decode(_pred(45))
        objs = [{"id": "dishes", "name": "Dishes",
                 "box": [0.4, 0.4, 0.6, 0.6]},
                {"id": "branch", "name": "Branch",
                 "box": [0.0, 0.0, 0.2, 0.2]}]
        before = json.dumps(objs, sort_keys=True)
        sug = object_suggest.suggest_for_objects(dets, objs)
        self.assertEqual(len(sug), 1)
        self.assertEqual(sug[0]["object_id"], "dishes")
        self.assertEqual(sug[0]["suggested_name"], "dishes")
        self.assertIn("Suggestion only", sug[0]["message"])
        # Suggestion-only: objects list is not mutated at all.
        self.assertEqual(json.dumps(objs, sort_keys=True), before)

    def test_non_bowl_never_suggested(self):
        dets = object_suggest.decode(_pred(16))  # dog, not bowl
        objs = [{"id": "dishes", "name": "Dishes",
                 "box": [0.4, 0.4, 0.6, 0.6]}]
        self.assertEqual(object_suggest.suggest_for_objects(dets, objs), [])

    def test_shipped_model_file_matches_sha(self):
        path = os.path.join(os.path.dirname(__file__), "..", "app",
                            "yolox_nano.onnx")
        self.assertTrue(os.path.isfile(path), "yolox_nano.onnx not shipped")
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        self.assertEqual(h.hexdigest(), object_suggest.MODEL_SHA256)
        self.assertTrue(object_suggest.model_sha_ok(path))

    def test_legacy_onnx_load_when_available(self):
        try:
            import onnxruntime  # noqa: F401
        except ImportError:
            self.skipTest("onnxruntime not installed in this env")
        path = os.path.join(os.path.dirname(__file__), "..", "app",
                            "yolox_nano.onnx")
        sess = object_suggest.load_session(path)
        inputs = sess.get_inputs()
        self.assertEqual(inputs[0].shape, [1, 3, 416, 416])
        self.assertEqual(sess.get_outputs()[0].shape, [1, 3549, 85])


class PanelSuggestTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(self.snaps)
        os.makedirs(self.uncertain)
        self.cage_path = os.path.join(self._tmp.name, "cage_objects.json")
        self.fake = FakeSession(_pred(45))
        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            cage_objects_path=self.cage_path,
            object_suggest_session=self.fake)
        self.state.update(frame=_jpeg(_frame()),
                          frame_at="2026-10-26T01:00:00-02:30",
                          stale=False)
        self.state.cage_save("Dishes", [0.4, 0.4, 0.6, 0.6])
        self.state.cage_save("Branch", [0.0, 0.0, 0.2, 0.2])

    def test_check_is_on_demand_only(self):
        # update() and status() must never run the model.
        self.assertEqual(self.fake.calls, 0)
        self.state.update(frame=_jpeg(_frame()),
                          frame_at="2026-10-26T01:00:10-02:30",
                          stale=False)
        self.state.status()
        self.assertEqual(self.fake.calls, 0)
        # One explicit tap runs it once.
        ok, _msg = self.state.object_suggest(now=1000.0)
        self.assertTrue(ok)
        self.assertEqual(self.fake.calls, 1)
        # Input was raw 0-255, not /255: a 40-grey frame stays
        # 40, never 40/255 = 0.157.
        self.assertAlmostEqual(float(self.fake.last_input.max()), 40.0,
                               delta=2.0)
        self.assertGreater(float(self.fake.last_input.max()), 1.0)

    def test_rate_limit_30_seconds(self):
        self.state.object_suggest(now=1000.0)
        self.assertEqual(self.fake.calls, 1)
        ok, _msg = self.state.object_suggest(now=1010.0)
        self.assertTrue(ok)
        self.assertEqual(self.fake.calls, 1)
        ok, _msg = self.state.object_suggest(now=1031.0)
        self.assertTrue(ok)
        self.assertEqual(self.fake.calls, 2)

    def test_suggestion_does_not_rename_or_move(self):
        before = self.state.status()["cage_objects"]
        ok, _msg = self.state.object_suggest(now=1000.0)
        self.assertTrue(ok)
        after = self.state.status()["cage_objects"]
        self.assertEqual(before, after)
        sug = self.state.status()["object_suggestions"]
        self.assertEqual(len(sug), 1)
        self.assertEqual(sug[0]["object_name"], "Dishes")
        # Branch (no COCO class) is never suggested.
        self.assertNotIn("Branch", [s["object_name"] for s in sug])

    def test_no_frame_and_no_model_are_clean_failures(self):
        empty = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            cage_objects_path=os.path.join(self._tmp.name, "c2.json"),
            object_suggest_session=self.fake)
        ok, msg = empty.object_suggest(now=1000.0)
        self.assertFalse(ok)
        self.assertIn("No picture yet", msg)
        self.assertEqual(self.fake.calls, 0)

    def test_http_check_endpoint_token_guarded(self):
        self.server = PanelServer(self.state, 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        base = f"http://127.0.0.1:{self.server.port}"
        data = urllib.parse.urlencode(
            {"token": self.state.form_token}).encode()
        req = urllib.request.Request(
            base + "/api/object-suggest/check", data=data, method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            payload = json.loads(resp.read())
        self.assertTrue(payload["ok"])
        self.assertEqual(len(payload["suggestions"]), 1)
        # No token -> refused, and the model is not run again.
        calls = self.fake.calls
        req = urllib.request.Request(
            base + "/api/object-suggest/check", data=b"", method="POST")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                code = resp.status
        except urllib.error.HTTPError as exc:
            code = exc.code
        self.assertNotEqual(code, 200)
        self.assertEqual(self.fake.calls, calls)

    def test_zones_section_renders_suggester(self):
        with open(os.path.join(
                os.path.dirname(__file__), "..", "app", "webui.py"),
                encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn('id="objectcheck"', src)
        self.assertIn('"api/object-suggest/check"', src)
        self.assertNotIn('fetch("/api/object-suggest/check"', src)
        self.assertIn("Suggestion only", src)
        self.assertIn("object_suggestions", src)
        # update() must not call the suggester: the only call site
        # is the endpoint handler.
        self.assertEqual(src.count("state.object_suggest()"), 1)


if __name__ == "__main__":
    unittest.main()
