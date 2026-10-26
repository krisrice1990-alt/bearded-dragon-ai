"""Object-move auto on explicit Re-baseline (2026-10-26 18:05).

Owner correction, quoting the old panel message:
"Re-remembered 2 object(s) from the latest frame — boxes did
not move. Boxes did not move — drag a box first if it is now
in the wrong place, then re-baseline that object alone."
Owner: "Ai should do this it self check for change and moved
objects."

New rule, Re-baseline taps only (single + all):
- The AI searches the latest frame for the object's own
  template FIRST. With the strict auto gates (score >= 0.85,
  margin >= 0.20, STARTING POINTS, synthetic only) at a
  different box, it moves the box itself there AND
  re-baselines it there — no drag, no separate re-baseline.
- It never moves a box on a tick: tick detection stays
  proposal + Confirm (existing test_object_move), because a
  box must not move silently while the owner is not looking.
  An explicit tap is the owner's consent to let the AI find it.
- If it cannot find the object confidently, it says so
  plainly, leaves the old box, and does NOT re-baseline
  the old box when the object already shows moved/not
  seen (that would hide the move). A manual drag remains
  only the fallback for that object.
- Every auto-move can be undone from the panel
  (object_move_undo_auto restores the old box + baseline).
"""
import io
import os
import sys
import tempfile
import unittest

import numpy as np
from PIL import Image

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

import object_move  # noqa: E402
from webui import PanelState  # noqa: E402


def _scene():
    rng = np.random.default_rng(5)
    base = (rng.random((180, 320, 3)) * 60 + 90).astype(np.uint8)
    patch = np.zeros((36, 64, 3), dtype=np.uint8)
    patch[:18, :32] = (240, 20, 10)
    patch[:18, 32:] = (20, 20, 10)
    patch[18:, :32] = (20, 240, 10)
    patch[18:, 32:] = (240, 240, 10)
    for x in range(64):
        patch[:, x, 0] = np.clip(patch[:, x, 0].astype(int) + x // 4, 0, 255)
        patch[:, x, 1] = np.clip(patch[:, x, 1].astype(int) - x // 8, 0, 255)
    base[36:72, 64:128] = patch
    return base, patch


def _moved_scene(base, patch, box):
    rng = np.random.default_rng(9)
    out = base.copy()
    out[36:72, 64:128] = (rng.random((36, 64, 3)) * 60 + 90).astype(np.uint8)
    x1, y1, x2, y2 = (int(box[0] * 320), int(box[1] * 180),
                      int(box[2] * 320), int(box[3] * 180))
    img = Image.fromarray(patch).resize((max(4, x2 - x1), max(4, y2 - y1)),
                                        Image.BILINEAR)
    out[y1:y2, x1:x2] = np.asarray(img)
    return out


def _jpeg(arr):
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="JPEG", quality=95)
    return buf.getvalue()


class AutoMoveTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(self.snaps)
        os.makedirs(self.uncertain)
        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            cage_objects_path=os.path.join(self._tmp.name, "cage.json"),
            on_save=lambda s: (True, "Settings saved (test)."))
        self.base, self.patch = _scene()
        self.box = [0.20, 0.20, 0.40, 0.40]
        self.new_box = [0.50, 0.30, 0.70, 0.50]
        self.state.update(frame=_jpeg(self.base),
                          frame_at="2026-10-26T01:00:00-02:30", stale=False)
        ok, msg = self.state.cage_save("Stick", self.box)
        self.assertTrue(ok, msg)
        self.obj_id = self.state.status()["cage_objects"][0]["id"]

    def _show(self):
        return self.state.status()["cage_objects"][0]

    def test_rebaseline_all_moves_box_itself_no_drag(self):
        moved = _moved_scene(self.base, self.patch, self.new_box)
        self.state.update(frame=_jpeg(moved),
                          frame_at="2026-10-26T01:01:00-02:30", stale=False)
        ok, message = self.state.cage_rebaseline_all()
        self.assertTrue(ok, message)
        self.assertIn("AI moved 1 object", message)
        self.assertNotIn("drag a box first", message)
        got = self._show()
        for g, w in zip(got["box"], self.new_box):
            self.assertAlmostEqual(g, w, delta=0.07)
        self.assertEqual(got["status"], "in_place")
        # Undo restores the old box.
        ok, message = self.state.object_move_undo_auto(self.obj_id)
        self.assertTrue(ok, message)
        self.assertEqual(self._show()["box"], self.box)

    def test_single_rebaseline_moves_box_itself_no_drag(self):
        moved = _moved_scene(self.base, self.patch, self.new_box)
        self.state.update(frame=_jpeg(moved),
                          frame_at="2026-10-26T01:01:00-02:30", stale=False)
        ok, message = self.state.cage_rebaseline(self.obj_id)
        self.assertTrue(ok, message)
        self.assertIn("AI found", message)
        self.assertIn("no drag needed", message)
        for g, w in zip(self._show()["box"], self.new_box):
            self.assertAlmostEqual(g, w, delta=0.07)

    def test_unmoved_object_stays_put_on_rebaseline_all(self):
        ok, message = self.state.cage_rebaseline_all()
        self.assertTrue(ok, message)
        self.assertIn("boxes did not move", message)
        self.assertEqual(self._show()["box"], self.box)
        self.assertEqual(self.state.status()["object_move"]["auto_moved"], [])

    def test_uniform_patch_is_not_silently_moved(self):
        flat = np.full((180, 320, 3), 128, dtype=np.uint8)
        self.state.update(frame=_jpeg(flat),
                          frame_at="2026-10-26T01:02:00-02:30", stale=False)
        # Force the object to moved/not_seen state as a scan
        # would after two mismatching frames, then re-baseline.
        self.state.update(frame=_jpeg(flat),
                          frame_at="2026-10-26T01:02:10-02:30", stale=False)
        status = self._show()["status"]
        if status in ("moved", "not_seen"):
            ok, message = self.state.cage_rebaseline_all()
            # Either plain refusal (nothing re-baselined) or a
            # "could not find" note — never a silent move.
            self.assertEqual(self._show()["box"], self.box)
            self.assertNotIn("AI moved", message)
        else:
            self.skipTest("object did not flip to moved on flat frame")


if __name__ == "__main__":
    unittest.main()


class FalseMoveTests(unittest.TestCase):
    """Basket-of-supply case (2026-10-26 18:13): an object that
    did NOT move must never be re-remembered as moved, and must
    never get a "new place" message. Mean-colour change alone
    (light, camera, frame) is not a move — the template
    search must confirm location, or the message must say
    plainly that the AI cannot tell."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(self.snaps)
        os.makedirs(self.uncertain)
        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            cage_objects_path=os.path.join(self._tmp.name, "cage.json"),
            on_save=lambda s: (True, "Settings saved (test)."))
        self.base, self.patch = _scene()
        self.box = [0.20, 0.20, 0.40, 0.40]
        self.state.update(frame=_jpeg(self.base),
                          frame_at="2026-10-26T01:00:00-02:30", stale=False)
        ok, msg = self.state.cage_save("Basket of supply", self.box)
        self.assertTrue(ok, msg)
        self.obj_id = self.state.status()["cage_objects"][0]["id"]
        self.baseline_before = dict(
            self.state._cage_objects[0]["baseline"])

    def test_single_rebaseline_unmoved_says_same_place_not_new(self):
        ok, message = self.state.cage_rebaseline(self.obj_id)
        self.assertTrue(ok, message)
        self.assertIn("same place", message)
        self.assertIn("did not move", message)
        self.assertNotIn("new place", message)
        self.assertEqual(
            self.state.status()["cage_objects"][0]["box"], self.box)

    def test_rebaseline_all_false_flip_says_same_place_not_moved(self):
        # Simulate a false mean-colour flip: status says moved
        # (as a scan flip would after a light/frame change),
        # but the patch is still at its old box.
        self.state._cage_objects[0]["status"] = "moved"
        ok, message = self.state.cage_rebaseline_all()
        self.assertTrue(ok, message)
        self.assertNotIn("AI moved", message)
        self.assertIn("same place", message)
        self.assertIn("not moved", message)
        self.assertEqual(
            self.state.status()["cage_objects"][0]["box"], self.box)

    def test_light_changed_moved_object_preserves_baseline(self):
        # IR version of the same scene: same patch location,
        # all channels equal, so template mode flips day->ir.
        gray = self.base.mean(axis=2).astype(np.uint8)
        ir = np.stack([gray, gray, gray], axis=2)
        self.state.update(frame=_jpeg(ir),
                          frame_at="2026-10-26T01:05:00-02:30", stale=False)
        self.state._cage_objects[0]["status"] = "moved"
        ok, message = self.state.cage_rebaseline_all()
        self.assertTrue(ok, message)
        self.assertIn("Light changed", message)
        self.assertIn("cannot tell", message)
        self.assertNotIn("AI moved", message)
        self.assertEqual(
            self.state.status()["cage_objects"][0]["box"], self.box)
        self.assertEqual(
            self.state._cage_objects[0]["baseline"], self.baseline_before)
        # Single rebaseline in the same situation refuses
        # plainly instead of re-remembering a false move.
        ok2, message2 = self.state.cage_rebaseline(self.obj_id)
        self.assertFalse(ok2)
        self.assertIn("cannot tell", message2)
        self.assertEqual(
            self.state._cage_objects[0]["baseline"], self.baseline_before)
