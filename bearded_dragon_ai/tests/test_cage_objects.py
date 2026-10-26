"""Cage objects (held feature): named cage things remembered by
box + baseline, reported as in place / moved / not seen.

The model only knows bearded_dragon + heating_lamp, so these
tests pin the honest contract: identity comes from the owner's
drawn box + name, "moved" is a patch change plus a similar patch
found elsewhere, and "not seen" is patch change with no match
anywhere — never a model classification. Zones, activity, and
detection are untouched (status zones identical before/after).
"""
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

import cage_objects  # noqa: E402
from webui import PanelServer, PanelState  # noqa: E402

BOX = [0.2, 0.2, 0.4, 0.4]
MOVED_BOX = [0.6, 0.6, 0.8, 0.8]


def _frame(patch_box=None, patch_color=(200, 50, 50), brighten=0):
    arr = np.full((120, 160, 3), 40, dtype=np.uint8)
    if patch_box is not None:
        h, w = arr.shape[:2]
        x1, y1, x2, y2 = patch_box
        arr[int(y1 * h):int(y2 * h), int(x1 * w):int(x2 * w)] = patch_color
    if brighten:
        arr = np.clip(arr.astype(int) + brighten, 0, 255).astype(np.uint8)
    return arr


def _jpeg(arr):
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="JPEG", quality=95)
    return buf.getvalue()


class CageLogicTests(unittest.TestCase):
    def test_validate_box_and_name(self):
        with self.assertRaises(ValueError):
            cage_objects.validate_box([0.5, 0.5, 0.2, 0.6])
        with self.assertRaises(ValueError):
            cage_objects.validate_box([0.0, 0.0, 0.005, 0.005])
        with self.assertRaises(ValueError):
            cage_objects.validate_name("   ")
        self.assertEqual(cage_objects.validate_name(" Water bowl "),
                         "Water bowl")

    def test_in_place_identical_frame(self):
        frame = _frame(BOX)
        _objs, obj = cage_objects.add_object([], "Water bowl", BOX, frame)
        status, moved_to = cage_objects.classify(frame, obj)
        self.assertEqual(status, "in_place")
        self.assertIsNone(moved_to)

    def test_in_place_survives_uniform_brightness_shift(self):
        # Lamp on / day-night shift: the signature subtracts the
        # whole-frame mean, so a uniform +30 shift still matches.
        frame = _frame(BOX)
        _objs, obj = cage_objects.add_object([], "Water bowl", BOX, frame)
        status, _ = cage_objects.classify(_frame(BOX, brighten=30), obj)
        self.assertEqual(status, "in_place")

    def test_moved_found_elsewhere(self):
        frame = _frame(BOX)
        _objs, obj = cage_objects.add_object([], "Water bowl", BOX, frame)
        status, moved_to = cage_objects.classify(_frame(MOVED_BOX), obj)
        self.assertEqual(status, "moved")
        self.assertIsNotNone(moved_to)
        self.assertAlmostEqual(moved_to[0], MOVED_BOX[0], delta=0.06)
        self.assertAlmostEqual(moved_to[1], MOVED_BOX[1], delta=0.06)

    def test_not_seen_when_patch_gone_and_nowhere_else(self):
        frame = _frame(BOX)
        _objs, obj = cage_objects.add_object([], "Water bowl", BOX, frame)
        status, moved_to = cage_objects.classify(_frame(None), obj)
        self.assertEqual(status, "not_seen")
        self.assertIsNone(moved_to)

    def test_no_baseline_never_checked(self):
        _objs, obj = cage_objects.add_object([], "Branch", BOX, None)
        self.assertEqual(obj["status"], "no_baseline")
        status, _ = cage_objects.classify(_frame(None), obj)
        self.assertEqual(status, "no_baseline")

    def test_check_all_needs_two_scans_to_flip(self):
        objs, _obj = cage_objects.add_object(
            [], "Water bowl", BOX, _frame(BOX))
        pending = {}
        objs, changed = cage_objects.check_all(
            objs, _frame(None), "2026-10-26T01:00:00-02:30", pending)
        self.assertEqual(changed, [])
        self.assertEqual(objs[0]["status"], "in_place")
        objs, changed = cage_objects.check_all(
            objs, _frame(None), "2026-10-26T01:00:10-02:30", pending)
        self.assertEqual(len(changed), 1)
        self.assertEqual(changed[0]["status"], "not_seen")
        self.assertEqual(objs[0]["status"], "not_seen")

    def test_save_load_roundtrip_and_malformed_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "cage_objects.json")
            objs, _obj = cage_objects.add_object(
                [], "Water bowl", BOX, _frame(BOX))
            cage_objects.save(path, objs)
            loaded = cage_objects.load(path)
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0]["name"], "Water bowl")
            self.assertEqual(loaded[0]["status"], "in_place")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{not json")
            self.assertEqual(cage_objects.load(path), [])
            self.assertEqual(
                cage_objects.load(os.path.join(tmp, "missing.json")), [])

    def test_rebaseline_stops_alerting_on_new_place(self):
        objs, _obj = cage_objects.add_object(
            [], "Water bowl", BOX, _frame(BOX))
        pending = {}
        for _ in range(2):
            objs, _c = cage_objects.check_all(
                objs, _frame(MOVED_BOX), "2026-10-26T01:00:00-02:30",
                pending)
        self.assertEqual(objs[0]["status"], "moved")
        objs, obj = cage_objects.rebaseline(
            objs, objs[0]["id"], _frame(MOVED_BOX), MOVED_BOX)
        # Deliberate-move flow: the new box is where the object
        # is now, the baseline comes from that box, and the
        # moved frame now reads as in place.
        self.assertEqual(obj["status"], "in_place")
        self.assertEqual(obj["box"], MOVED_BOX)
        self.assertIsNotNone(obj["baseline"])
        status, _ = cage_objects.classify(_frame(MOVED_BOX), obj)
        self.assertEqual(status, "in_place")

    def test_remove_object(self):
        objs, _obj = cage_objects.add_object(
            [], "Water bowl", BOX, _frame(BOX))
        self.assertEqual(cage_objects.remove_object(objs, "nope"), objs)
        self.assertEqual(cage_objects.remove_object(objs, objs[0]["id"]), [])


class CagePanelTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(self.snaps)
        os.makedirs(self.uncertain)
        self.cage_path = os.path.join(self._tmp.name, "cage_objects.json")
        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            cage_objects_path=self.cage_path)

    def test_cage_save_needs_a_picture(self):
        ok, message = self.state.cage_save("Water bowl", BOX)
        self.assertFalse(ok)
        self.assertIn("No picture yet", message)

    def test_cage_save_status_and_zones_untouched(self):
        zones_before = self.state.status()["zones"]
        self.state.update(frame=_jpeg(_frame(BOX)),
                          frame_at="2026-10-26T01:00:00-02:30",
                          stale=False)
        ok, message = self.state.cage_save("Water bowl", BOX)
        self.assertTrue(ok, message)
        status = self.state.status()
        self.assertEqual(len(status["cage_objects"]), 1)
        self.assertEqual(status["cage_objects"][0]["name"], "Water bowl")
        self.assertEqual(status["cage_objects"][0]["status"], "in_place")
        self.assertEqual(status["zones"], zones_before)
        # File persisted, and the public view carries no baseline.
        with open(self.cage_path, encoding="utf-8") as fh:
            stored = json.load(fh)
        self.assertEqual(stored["objects"][0]["name"], "Water bowl")
        self.assertNotIn("signature", json.dumps(status["cage_objects"]))

    def test_panel_update_flips_status_after_two_scans(self):
        self.state.update(frame=_jpeg(_frame(BOX)),
                          frame_at="2026-10-26T01:00:00-02:30",
                          stale=False)
        self.state.cage_save("Water bowl", BOX)
        gone = _jpeg(_frame(None))
        self.state.update(frame=gone, frame_at="2026-10-26T01:00:10-02:30",
                          stale=False)
        self.assertEqual(
            self.state.status()["cage_objects"][0]["status"], "in_place")
        self.state.update(frame=gone, frame_at="2026-10-26T01:00:20-02:30",
                          stale=False)
        self.assertEqual(
            self.state.status()["cage_objects"][0]["status"], "not_seen")

    def test_cage_remove_and_rebaseline_via_state(self):
        self.state.update(frame=_jpeg(_frame(BOX)),
                          frame_at="2026-10-26T01:00:00-02:30",
                          stale=False)
        self.state.cage_save("Water bowl", BOX)
        obj_id = self.state.status()["cage_objects"][0]["id"]
        ok, _msg = self.state.cage_rebaseline(obj_id)
        self.assertTrue(ok)
        ok, _msg = self.state.cage_remove(obj_id)
        self.assertTrue(ok)
        self.assertEqual(self.state.status()["cage_objects"], [])

    def test_http_save_endpoint_token_guarded(self):
        self.server = PanelServer(self.state, 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        base = f"http://127.0.0.1:{self.server.port}"
        self.state.update(frame=_jpeg(_frame(BOX)),
                          frame_at="2026-10-26T01:00:00-02:30",
                          stale=False)
        data = urllib.parse.urlencode({
            "token": self.state.form_token, "name": "Water bowl",
            "box": json.dumps(BOX)}).encode()
        req = urllib.request.Request(
            base + "/api/cage-objects/save", data=data, method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            payload = json.loads(resp.read())
        self.assertTrue(payload["ok"])
        self.assertEqual(len(self.state.status()["cage_objects"]), 1)
        # No token -> refused, nothing added.
        data = urllib.parse.urlencode({
            "name": "Branch", "box": json.dumps(BOX)}).encode()
        req = urllib.request.Request(
            base + "/api/cage-objects/save", data=data, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                code = resp.status
        except urllib.error.HTTPError as exc:
            code = exc.code
        self.assertNotEqual(code, 200)
        self.assertEqual(len(self.state.status()["cage_objects"]), 1)

    def test_zones_section_renders_cage_objects(self):
        with open(os.path.join(
                os.path.dirname(__file__), "..", "app", "webui.py"),
                encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn('id="cageobjects"', src)
        self.assertIn("renderCageObjects(s)", src)
        self.assertIn('"api/cage-objects/save"', src)
        self.assertNotIn('fetch("/api/cage-objects/save"', src)
        self.assertIn("does not recognise", src)
        # Zones drawer and zones storage untouched by this feature.
        self.assertIn('id="zones"', src)
        self.assertIn("zones_json", src)


if __name__ == "__main__":
    unittest.main()
