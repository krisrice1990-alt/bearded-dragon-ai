"""Zones no-alerts: cage/Zones messages must never use alert language.

Owner directive 2026-10-26 ~19:04 NDT: no alerts for moved /
re-baselined objects. Re-baseline and moved are silent learning,
or at most a plain learning note ("learned where X is now").
Statuses (In place / Moved / Not seen) stay as learning state.
No alert toggle or alert setting is built here — the wording
(and any alert behaviour) is simply removed.
"""
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(HERE, "..", "app")
SCOPE_FILES = ["webui.py", "cage_objects.py", "object_move.py",
               "camera_shift.py"]


class NoAlertsTests(unittest.TestCase):
    def test_no_alert_word_in_scope_files(self):
        for name in SCOPE_FILES:
            path = os.path.join(APP, name)
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            self.assertNotIn("alert", text.lower(),
                             f"{name} still contains alert language")

    def test_moved_message_is_learning_wording(self):
        with open(os.path.join(APP, "webui.py"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("learned where it is now", text)
        self.assertNotIn("stop alerting", text)
        self.assertNotIn("alerting on the new place", text)

    def test_no_alert_toggle_or_setting(self):
        with open(os.path.join(APP, "webui.py"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertNotIn("alert_enabled", text)
        self.assertNotIn("alerts_enabled", text)


if __name__ == "__main__":
    unittest.main()

# --- Missed-move regression (2026-10-26 19:05) -------------------------
# An object that DID move, but whose old spot still looks similar
# enough that mean-colour never flips it, must NOT be re-baselined
# at its old box by Re-baseline all, and must NOT be reported as
# "boxes did not move". The template search is the check; when it
# cannot find the object confidently, the baseline is preserved
# and the message says plainly that the AI could not tell.

import io as _io
import tempfile as _tempfile

import numpy as _np
from PIL import Image as _Image

import sys as _sys
_sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'app')))
from webui import PanelState as _PanelState  # noqa: E402


def _jpeg(arr):
    buf = _io.BytesIO()
    _Image.fromarray(arr).save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def _scene(patch_box):
    rng = _np.random.default_rng(5)
    base = (rng.random((180, 320, 3)) * 60 + 90).astype(_np.uint8)
    patch = _np.zeros((36, 64, 3), dtype=_np.uint8)
    patch[:18, :32] = (240, 20, 10)
    patch[:18, 32:] = (20, 20, 10)
    patch[18:, :32] = (20, 240, 10)
    patch[18:, 32:] = (240, 240, 10)
    for x in range(64):
        patch[:, x, 0] = _np.clip(patch[:, x, 0].astype(int) + x // 4, 0, 255)
        patch[:, x, 1] = _np.clip(patch[:, x, 1].astype(int) - x // 8, 0, 255)
    x1, y1, x2, y2 = patch_box
    base[int(y1 * 180):int(y2 * 180), int(x1 * 320):int(x2 * 320)] = patch
    return base


class MissedMoveTests(unittest.TestCase):
    def setUp(self):
        self._tmp = _tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        snaps = os.path.join(self._tmp.name, "snapshots")
        uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(snaps)
        os.makedirs(uncertain)
        self.state = _PanelState(
            "camera.terrarium", "model", snaps, uncertain,
            cage_objects_path=os.path.join(self._tmp.name, "cage.json"),
            on_save=lambda s: (True, "Settings saved (test)."))
        self.box = [0.20, 0.20, 0.40, 0.40]
        self.state.update(frame=_jpeg(_scene(self.box)),
                          frame_at="2026-10-26T01:00:00-02:30",
                          stale=False)
        ok, msg = self.state.cage_save("Stick", self.box)
        self.assertTrue(ok, msg)
        self.baseline_before = dict(
            self.state._cage_objects[0]["baseline"])

    def test_moved_far_object_is_not_relearned_at_old_box(self):
        # Patch moved far outside the +-30% search window, and
        # the status is left in_place (mean-colour never flipped
        # it) — exactly the 19:05 screenshot case.
        moved = _scene([0.70, 0.60, 0.90, 0.80])
        self.state._frame = _jpeg(moved)
        self.assertEqual(
            self.state._cage_objects[0]["status"], "in_place")
        ok, message = self.state.cage_rebaseline_all()
        self.assertTrue(ok, message)
        self.assertIn("Could not tell", message)
        self.assertNotIn("Re-remembered", message)
        obj = self.state._cage_objects[0]
        self.assertEqual(obj["box"], self.box)
        self.assertEqual(obj["baseline"], self.baseline_before)
