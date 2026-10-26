"""Reshape boxes around stuff it knows, on a NEW picture (Zones only).

Owner 2026-10-26 15:58 NDT: "If u put new pic in there ai has
to know where everything is and reshape the box around stuff
it knows" — not just shift a box by the same dx/dy (camera-shift
Phase 1), and not just keep the old box size/position — it must
re-locate each known zone/object in the new picture and reshape
(position AND size) the box to fit that thing in the new view.

What Phase 1 did (and did NOT do): shift_box/shift_zone moved
every box by the same (dx_frac, dy_frac), clipped 0..1, same
size. That fails when the camera moved closer/further (every
box gets bigger/smaller), when it tilted (no translation fits
at all), or when one object changed size in the picture.

What is built here, both builds, Confirm-gated only (dashed
proposal, never silent adoption):
1. Global scale: check_shift_with_scale tries a pure pan
   first (unchanged check_shift), then scale candidates
   (0.8, 0.9, 1.1, 1.25) — shrink the current frame by
   1/scale about the centre, phase-correlate, accept only
   with peak >= 0.5 and shrunk residual clearly beating the
   ORIGINAL current-frame residual (< 0.8x). transform_box /
   transform_zone scale every point about the centre, then
   add the scaled shift. A scale proposal resizes every box,
   not just shifts it.
2. Per-object re-fit: refit_box takes the reference patch at
   the object's OLD box, searches a bounded window around
   the proposed box (+/-20% of the frame, step 4 px) at
   relative sizes (1.0, 0.85, 1.18, 1.25, 0.8) by normalised
   cross-correlation, and only replaces the proposed box
   when score >= 0.65 AND margin over second-best >= 0.10
   AND centre within 0.25 of the proposed centre. Otherwise
   the proposed box stands — a failed re-fit must never
   invent a box.
3. Zones are NOT re-fitted individually: zones are places,
   not things — they follow the global transform only.

Honest limits, pinned by the tests in this file:
- Tilt/rotation still fails plainly (no scale candidate
  passes for a 5-degree rotation; Phase 1's tilt failure is
  unchanged).
- Flat patches cannot be re-fitted: a solid-colour patch
  (std < 1) returns the proposed box with score 0. That is
  exactly what a low-texture rock/stick looks like in IR —
  for those, the global shifted/scaled box is the best the
  app can honestly offer, and the panel must say so by
  NOT marking them "reshaped".
- Re-fit only finds sizes near the scale variants above;
  an arbitrary size change with no nearby variant falls
  back to the proposed box. Full identity (rock vs stick
  vs box, regardless of size/angle) still needs a trained
  object model — that is object-move Phase 2 / merged-model
  scope, NOT done here, and must not be claimed as done.
- All thresholds are STARTING POINTS from synthetic tests,
  not tuned on real cage frames.
"""
import os
import sys
import unittest

import numpy as np
from PIL import Image

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

import camera_shift  # noqa: E402


def _big_scene(seed=7):
    rng = np.random.default_rng(seed)
    return (rng.random((260, 460, 3)) * 255).astype(np.uint8)


def _window(big, dx=0, dy=0):
    return big[40 + dy:220 + dy, 70 + dx:390 + dx].copy()


def _zoom_window(big, scale):
    """Larger (scale<1) or smaller (scale>1) window, resized
    to the frame size — a realistic camera closer/further
    move, with real surrounding texture, not mean padding."""
    # Reference window is big[40:220, 70:390] (180x320).
    # A scale-s window centred on it is (180/scale) x (320/scale).
    h, w = int(round(180 / scale)), int(round(320 / scale))
    cy, cx = 130, 230
    y0, x0 = cy - h // 2, cx - w // 2
    crop = big[y0:y0 + h, x0:x0 + w]
    return np.asarray(Image.fromarray(crop).resize((320, 180), Image.BILINEAR))


class ScaleTests(unittest.TestCase):
    def test_zoom_in_is_scale_not_pan(self):
        ref = _window(_big_scene())
        refg = camera_shift.to_gray(ref)
        cur = _zoom_window(_big_scene(), 1.25)
        result = camera_shift.check_shift_with_scale(
            refg, camera_shift.to_gray(cur), "day", "day")
        self.assertTrue(result["ok"], result)
        self.assertAlmostEqual(result["scale"], 1.25)
        self.assertGreaterEqual(result["peak"], 0.5)

    def test_zoom_out_is_scale_not_pan(self):
        ref = _window(_big_scene())
        refg = camera_shift.to_gray(ref)
        cur = _zoom_window(_big_scene(), 0.8)
        result = camera_shift.check_shift_with_scale(
            refg, camera_shift.to_gray(cur), "day", "day")
        self.assertTrue(result["ok"], result)
        self.assertAlmostEqual(result["scale"], 0.8)

    def test_rotation_still_fails_plainly(self):
        ref = _window(_big_scene())
        refg = camera_shift.to_gray(ref)
        rotated = np.asarray(
            Image.fromarray(ref).rotate(5, resample=Image.BILINEAR))
        result = camera_shift.check_shift_with_scale(
            refg, camera_shift.to_gray(rotated), "day", "day")
        self.assertFalse(result["ok"])
        self.assertIn("tilt", result["reason"])

    def test_transform_box_resizes_not_just_shifts(self):
        box, lost = camera_shift.transform_box(
            [0.2, 0.2, 0.4, 0.4], 0.0, 0.0, 1.25)
        # Scale is about the FRAME centre (0.5, 0.5), not the
        # box centre: 0.5 + (0.2-0.5)*1.25 = 0.125, etc.
        self.assertAlmostEqual(box[0], 0.125, places=6)
        self.assertAlmostEqual(box[1], 0.125, places=6)
        self.assertAlmostEqual(box[2], 0.375, places=6)
        self.assertAlmostEqual(box[3], 0.375, places=6)
        self.assertAlmostEqual(lost, 0.0)
        # scale=1.0 is exactly the old shift.
        box1, _ = camera_shift.transform_box(
            [0.2, 0.2, 0.4, 0.4], -0.15, 0.05, 1.0)
        self.assertAlmostEqual(box1[0], 0.05, places=9)
        self.assertAlmostEqual(box1[1], 0.25, places=9)


class RefitTests(unittest.TestCase):
    def setUp(self):
        self.ref = _window(_big_scene())
        patch = np.random.default_rng(99).random((36, 64, 3)) * 255
        self.ref2 = self.ref.copy()
        self.ref2[36:72, 64:128] = patch.astype(np.uint8)
        self.patch = patch

    def test_refit_finds_moved_textured_object(self):
        cur = self.ref.copy()
        cur[54:90, 112:176] = self.patch.astype(np.uint8)
        box, score, margin, reshaped = camera_shift.refit_box(
            camera_shift.to_gray(self.ref2),
            camera_shift.to_gray(cur),
            [0.2, 0.2, 0.4, 0.4], [0.2, 0.2, 0.4, 0.4])
        self.assertTrue(reshaped)
        self.assertAlmostEqual(box[0], 0.35, places=6)
        self.assertAlmostEqual(box[1], 0.30, places=6)
        self.assertAlmostEqual(box[2], 0.55, places=6)
        self.assertAlmostEqual(box[3], 0.50, places=6)
        self.assertGreaterEqual(score, 0.65)
        self.assertGreaterEqual(margin, 0.10)

    def test_refit_resizes_box_to_fit_bigger_object(self):
        cur = self.ref.copy()
        big_patch = np.asarray(
            Image.fromarray(self.patch.astype(np.uint8)).resize(
                (80, 45), Image.BILINEAR))
        cur[54:99, 112:192] = big_patch
        box, score, margin, reshaped = camera_shift.refit_box(
            camera_shift.to_gray(self.ref2),
            camera_shift.to_gray(cur),
            [0.2, 0.2, 0.4, 0.4], [0.2, 0.2, 0.4, 0.4])
        self.assertTrue(reshaped)
        self.assertAlmostEqual(box[0], 0.35, places=6)
        self.assertAlmostEqual(box[1], 0.30, places=6)
        self.assertAlmostEqual(box[2], 0.60, places=6)
        self.assertAlmostEqual(box[3], 0.55, places=6)

    def test_flat_patch_cannot_be_refit_and_keeps_proposed(self):
        ref3 = self.ref.copy()
        ref3[36:72, 64:128] = (200, 50, 50)
        cur = self.ref.copy()
        cur[54:90, 112:176] = (200, 50, 50)
        box, score, margin, reshaped = camera_shift.refit_box(
            camera_shift.to_gray(ref3), camera_shift.to_gray(cur),
            [0.2, 0.2, 0.4, 0.4], [0.2, 0.2, 0.4, 0.4])
        self.assertFalse(reshaped)
        self.assertEqual(box, [0.2, 0.2, 0.4, 0.4])
        self.assertEqual(score, 0.0)

    def test_build_proposal_marks_reshaped_boxes_only(self):
        refg = camera_shift.to_gray(self.ref2)
        cur = self.ref.copy()
        cur[54:90, 112:176] = self.patch.astype(np.uint8)
        proposal = camera_shift.build_proposal(
            [], [{"id": "s", "name": "Stick", "box": [0.2, 0.2, 0.4, 0.4]}],
            0.0, 0.0, 0.9, 1.0, 50.0, "t",
            ref_gray=refg, cur_gray=camera_shift.to_gray(cur))
        self.assertIsNotNone(proposal)
        self.assertEqual(proposal["reshaped"], ["Stick"])
        self.assertTrue(proposal["boxes"][0]["reshaped"])
        self.assertAlmostEqual(proposal["boxes"][0]["box"][0], 0.35, places=6)


if __name__ == "__main__":
    unittest.main()


class PanelReshapeMessageTests(unittest.TestCase):
    def test_scale_and_reshaped_messages_are_in_server_code(self):
        path = os.path.join(
            os.path.dirname(__file__), "..", "app", "webui.py")
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("check_shift_with_scale", text)
        self.assertIn("closer/further", text)
        self.assertIn("Reshaped:", text)
        self.assertIn("re-fitted around the thing", text)
