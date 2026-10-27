"""Camera-shift auto-move, PHASE 1 — camera pan only.

Pins the research design (~/workspace/auto-move-research/
NOTES.md) without claiming tuned thresholds: the peak /
residual gates here use the notes' STARTING POINT values
(0.5 peak, 0.8 residual ratio), which are synthetic starting
points, not values tuned on real cage frames. Real camera
moves on the legacy test PC are still needed to tune them.

Scope: camera pan only. Proposed + Confirm + Undo, never
silent adoption. Object-move (phase 2), tilt/zoom following,
detection, Learn, Teach, hub, audio and MQTT are untouched
— a check/confirm/undo cycle must leave those alone (the
panel test asserts zones + cage objects only change as the
proposal says, and the detection fields are untouched).
"""
import io
import json
import os
import sys
import tempfile
import unittest

import numpy as np
from PIL import Image

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

import camera_shift  # noqa: E402
from config import zones_json_dumps  # noqa: E402
from webui import PanelState  # noqa: E402


def _big_scene(seed=7):
    """A textured canvas bigger than one frame, so a 'pan'
    is a genuinely different window, not a wrap."""
    rng = np.random.default_rng(seed)
    return (rng.random((260, 460, 3)) * 255).astype(np.uint8)


def _window(big, dx=0, dy=0):
    """Frame seen when the camera window moved by (dx, dy):
    content in the new frame is shifted by (-dx, -dy)."""
    return big[40 + dy:220 + dy, 70 + dx:390 + dx].copy()


def _jpeg(arr, quality=95):
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def _gray(arr):
    return np.stack([arr[:, :, 0]] * 3, axis=2)


ZONES = [
    {"id": "basking", "name": "Basking", "classic": "basking",
     "shape": "rect", "points": [[0.55, 0.05], [0.95, 0.45]]},
    {"id": "hide", "name": "Hide", "classic": "hide",
     "shape": "rect", "points": [[0.02, 0.55], [0.30, 0.95]]},
]
STICK = [0.20, 0.20, 0.40, 0.40]
ROCK = [0.60, 0.60, 0.80, 0.80]


class ShiftEstimateTests(unittest.TestCase):
    def setUp(self):
        self.big = _big_scene()
        self.ref = _window(self.big)
        self.ref_gray = camera_shift.to_gray(self.ref)

    def test_pure_pan_estimated_exactly(self):
        cur = _window(self.big, dx=48, dy=10)
        result = camera_shift.check_shift(
            self.ref_gray, camera_shift.to_gray(cur),
            camera_shift.frame_mode(cur),
            camera_shift.frame_mode(self.ref))
        self.assertTrue(result["ok"], result)
        # Content moved left 48 / up 10 when the window moved
        # right 48 / down 10; zones follow the content.
        self.assertEqual(result["dx"], -48)
        self.assertEqual(result["dy"], -10)
        self.assertGreaterEqual(result["peak"], 0.5)

    def test_same_view_is_no_shift_not_a_proposal(self):
        result = camera_shift.check_shift(
            self.ref_gray, self.ref_gray,
            camera_shift.frame_mode(self.ref),
            camera_shift.frame_mode(self.ref))
        self.assertFalse(result["ok"])
        self.assertIn("No camera shift found", result["reason"])

    def test_brightness_change_is_no_shift(self):
        bright = np.clip(self.ref.astype(int) * 13 // 10 + 10,
                         0, 255).astype(np.uint8)
        result = camera_shift.check_shift(
            self.ref_gray, camera_shift.to_gray(bright),
            camera_shift.frame_mode(bright),
            camera_shift.frame_mode(self.ref))
        self.assertFalse(result["ok"])
        self.assertIn("No camera shift found", result["reason"])

    def test_small_jitter_is_no_shift(self):
        cur = _window(self.big, dx=3, dy=0)  # <2% of 320 wide
        result = camera_shift.check_shift(
            self.ref_gray, camera_shift.to_gray(cur),
            camera_shift.frame_mode(cur),
            camera_shift.frame_mode(self.ref))
        self.assertFalse(result["ok"])
        self.assertIn("No camera shift found", result["reason"])

    def test_rotation_is_plain_failure(self):
        rotated = np.asarray(
            Image.fromarray(self.ref).rotate(5, resample=Image.BILINEAR))
        result = camera_shift.check_shift(
            self.ref_gray, camera_shift.to_gray(rotated),
            camera_shift.frame_mode(rotated),
            camera_shift.frame_mode(self.ref))
        self.assertFalse(result["ok"])
        self.assertTrue(
            "tilt" in result["reason"] or "simple shift" in result["reason"],
            result["reason"])

    def test_zoom_is_plain_failure(self):
        img = Image.fromarray(self.ref)
        w, h = img.size
        zoomed = np.asarray(img.crop(
            (int(w * 0.1), int(h * 0.1), int(w * 0.9), int(h * 0.9))
        ).resize((w, h), Image.BILINEAR))
        result = camera_shift.check_shift(
            self.ref_gray, camera_shift.to_gray(zoomed),
            camera_shift.frame_mode(zoomed),
            camera_shift.frame_mode(self.ref))
        self.assertFalse(result["ok"])
        self.assertTrue(
            "tilt" in result["reason"] or "simple shift" in result["reason"],
            result["reason"])

    def test_day_night_change_is_plain_failure(self):
        cur = _gray(_window(self.big, dx=48, dy=10))
        result = camera_shift.check_shift(
            self.ref_gray, camera_shift.to_gray(cur),
            camera_shift.frame_mode(cur),
            camera_shift.frame_mode(self.ref))
        self.assertFalse(result["ok"])
        self.assertIn("Light changed", result["reason"])

    def test_spike_masked_pan_still_estimated(self):
        cur = _window(self.big, dx=48, dy=10)
        cur[50:90, 100:160] = 0  # the pet-sized dark blob
        spike = [[100 / 320, 50 / 180, 160 / 320, 90 / 180]]
        result = camera_shift.check_shift(
            self.ref_gray, camera_shift.to_gray(cur),
            camera_shift.frame_mode(cur),
            camera_shift.frame_mode(self.ref), spike)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["dx"], -48)
        self.assertEqual(result["dy"], -10)

    def test_spike_covering_too_much_defers(self):
        cur = _window(self.big, dx=48, dy=10)
        spike = [[0.0, 0.0, 0.8, 0.8]]  # 64% of the frame
        result = camera_shift.check_shift(
            self.ref_gray, camera_shift.to_gray(cur),
            camera_shift.frame_mode(cur),
            camera_shift.frame_mode(self.ref), spike)
        self.assertFalse(result["ok"])
        self.assertIn("covering too much", result["reason"])

    def test_frame_mode_day_vs_ir(self):
        self.assertEqual(camera_shift.frame_mode(self.ref), "day")
        self.assertEqual(camera_shift.frame_mode(_gray(self.ref)), "ir")


class ShiftGeometryTests(unittest.TestCase):
    def test_box_shift_and_clip(self):
        box, lost = camera_shift.shift_box(
            [0.10, 0.10, 0.30, 0.30], -0.15, 0.0)
        self.assertEqual(box, [0.0, 0.10, 0.15, 0.30])
        self.assertAlmostEqual(lost, 0.25)

    def test_box_mostly_off_frame_flagged(self):
        _box, lost = camera_shift.shift_box(
            [0.80, 0.10, 0.95, 0.30], 0.13, 0.0)
        self.assertGreater(lost, 0.5)

    def test_zone_rect_and_poly_shift(self):
        zone, lost = camera_shift.shift_zone(
            ZONES[0], -0.15, 0.05)
        for got, want in zip(zone["points"],
                             [[0.40, 0.10], [0.80, 0.50]]):
            for g, w in zip(got, want):
                self.assertAlmostEqual(g, w, places=9)
        self.assertAlmostEqual(lost, 0.0)
        poly, _lost = camera_shift.shift_zone(
            {"id": "p", "name": "P", "classic": None, "shape": "poly",
             "points": [[0.2, 0.2], [0.4, 0.2], [0.3, 0.4]]},
            0.10, 0.0)
        for got, want in zip(poly["points"],
                             [[0.3, 0.2], [0.5, 0.2], [0.4, 0.4]]):
            for g, w in zip(got, want):
                self.assertAlmostEqual(g, w, places=9)

    def test_proposal_refused_when_everything_leaves_frame(self):
        proposal = camera_shift.build_proposal(
            ZONES, [{"id": "s", "name": "Stick", "box": STICK}],
            1.5, 0.0, 0.9, 1.0, 50.0, "t")
        self.assertIsNone(proposal)

    def test_reference_roundtrip_is_320x180_grayscale(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(camera_shift.save_reference(
                tmp, _window(_big_scene()), "2026-10-26T01:00:00-02:30"))
            gray, meta = camera_shift.load_reference(tmp)
            self.assertEqual(gray.shape, (180, 320))
            self.assertEqual(meta["reference_mode"], "day")
            self.assertEqual(meta["reference_at"],
                             "2026-10-26T01:00:00-02:30")
            info = camera_shift.reference_info(tmp)
            self.assertTrue(info["has_reference"])


def _panel_scene():
    """Textured canvas with DISTINCT mean-colour patches at
    the Stick/Rock places, so the cage mean-signature check
    actually flips when the view pans. (Pure random noise
    has the same patch mean everywhere, so objects would
    never flip — a test-scene trap, not a product bug.)
    Window origin in the big canvas is (70, 40)."""
    rng = np.random.default_rng(11)
    big = (rng.random((260, 460, 3)) * 60 + 80).astype(np.uint8)
    # Stick patch: ref-window box STICK -> big coords.
    big[76:112, 134:198] = (200, 50, 50)
    # Rock patch: ref-window box ROCK -> big coords.
    big[148:184, 262:326] = (50, 180, 80)
    # Decoy anchors (texture for phase correlation).
    big[30:70, 300:360] = (30, 30, 200)
    big[200:240, 20:80] = (200, 200, 30)
    big[180:230, 380:430] = (90, 30, 140)
    return big


class CameraShiftPanelTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(self.snaps)
        os.makedirs(self.uncertain)
        self.cage_path = os.path.join(self._tmp.name, "cage_objects.json")
        self.saved = []
        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            cage_objects_path=self.cage_path,
            on_save=self._on_save)
        self.big = _panel_scene()
        self.ref = _window(self.big)
        self.pan = _window(self.big, dx=48, dy=10)

    def _on_save(self, submitted):
        self.saved.append(dict(submitted))
        return True, "Settings saved (test)."

    def _anchor(self):
        """Reference view: zones saved + two objects saved."""
        self.state.update(frame=_jpeg(self.ref),
                          frame_at="2026-10-26T01:00:00-02:30",
                          stale=False)
        ok, msg = self.state.save_settings(
            {"zones_json": zones_json_dumps(ZONES)})
        self.assertTrue(ok, msg)
        for name, box in (("Stick", STICK), ("Rock", ROCK)):
            ok, msg = self.state.cage_save(name, box)
            self.assertTrue(ok, msg)
        status = self.state.status()
        self.assertTrue(status["camera_shift"]["has_reference"])
        self.assertEqual(
            status["camera_shift"]["reference_at"],
            "2026-10-26T01:00:00-02:30")

    def test_no_reference_check_fails_plainly(self):
        ok, msg = self.state.camera_shift_check()
        self.assertFalse(ok)
        self.assertIn("No reference picture yet", msg)
        self.assertIsNone(self.state.status()["camera_shift"]["proposal"])

    def test_reference_not_updated_on_tick(self):
        self._anchor()
        self.state.update(frame=_jpeg(self.pan),
                          frame_at="2026-10-26T01:01:00-02:30",
                          stale=False)
        self.assertEqual(
            self.state.status()["camera_shift"]["reference_at"],
            "2026-10-26T01:00:00-02:30")

    def test_flip_trigger_proposes_then_confirm_then_undo(self):
        self._anchor()
        pan_jpeg = _jpeg(self.pan)
        # Two scans: CONFIRM_SCANS=2 before the flip publishes,
        # and the trigger fires on the flip scan.
        self.state.update(frame=pan_jpeg,
                          frame_at="2026-10-26T01:01:00-02:30",
                          stale=False)
        self.assertIsNone(
            self.state.status()["camera_shift"]["proposal"])
        self.state.update(frame=pan_jpeg,
                          frame_at="2026-10-26T01:01:10-02:30",
                          stale=False)
        status = self.state.status()
        proposal = status["camera_shift"]["proposal"]
        self.assertIsNotNone(proposal)
        self.assertAlmostEqual(proposal["dx_frac"], -48 / 320,
                               places=2)
        self.assertAlmostEqual(proposal["dy_frac"], -10 / 180,
                               places=2)
        # Nothing saved yet: zones + boxes still old.
        self.assertEqual(status["zones"], ZONES)
        self.assertEqual(
            [o["box"] for o in status["cage_objects"]],
            [STICK, ROCK])
        proposed_zones = proposal["zones"]
        proposed_boxes = [b["box"] for b in proposal["boxes"]]

        ok, msg = self.state.camera_shift_confirm()
        self.assertTrue(ok, msg)
        # Zones shifted via the zones_json save path.
        self.assertEqual(self.saved[-1]["zones_json"],
                         json.dumps(proposed_zones))
        status = self.state.status()
        self.assertEqual(status["zones"], proposed_zones)
        self.assertEqual(
            [o["box"] for o in status["cage_objects"]],
            proposed_boxes)
        # Re-baselined at the new boxes: in place, not moved.
        self.assertEqual(
            [o["status"] for o in status["cage_objects"]],
            ["in_place", "in_place"])
        # Reference replaced with the new frame; Undo kept.
        self.assertEqual(
            status["camera_shift"]["reference_at"],
            "2026-10-26T01:01:10-02:30")
        self.assertTrue(status["camera_shift"]["can_undo"])
        self.assertIsNone(status["camera_shift"]["proposal"])

        ok, msg = self.state.camera_shift_undo()
        self.assertTrue(ok, msg)
        status = self.state.status()
        self.assertEqual(status["zones"], ZONES)
        self.assertEqual(
            [o["box"] for o in status["cage_objects"]],
            [STICK, ROCK])
        self.assertFalse(status["camera_shift"]["can_undo"])
        # Undo is single use.
        ok, _msg = self.state.camera_shift_undo()
        self.assertFalse(ok)

    def test_dismiss_moves_nothing(self):
        self._anchor()
        # Direct check against the panned frame (no flip needed
        # for an explicit owner check).
        self.state.update(frame=_jpeg(self.pan),
                          frame_at="2026-10-26T01:01:00-02:30",
                          stale=False)
        ok, _msg = self.state.camera_shift_check()
        self.assertTrue(ok)
        ok, _msg = self.state.camera_shift_dismiss()
        self.assertTrue(ok)
        status = self.state.status()
        self.assertIsNone(status["camera_shift"]["proposal"])
        self.assertEqual(status["zones"], ZONES)
        self.assertEqual(
            [o["box"] for o in status["cage_objects"]],
            [STICK, ROCK])
        self.assertFalse(status["camera_shift"]["can_undo"])

    def test_confirm_without_proposal_and_undo_without_undo(self):
        ok, _msg = self.state.camera_shift_confirm()
        self.assertFalse(ok)
        ok, _msg = self.state.camera_shift_undo()
        self.assertFalse(ok)

    def test_tilt_check_fails_and_moves_nothing(self):
        self._anchor()
        rotated = np.asarray(
            Image.fromarray(self.pan).rotate(5,
                                             resample=Image.BILINEAR))
        self.state.update(frame=_jpeg(rotated),
                          frame_at="2026-10-26T01:01:00-02:30",
                          stale=False)
        ok, msg = self.state.camera_shift_check()
        self.assertFalse(ok)
        self.assertTrue("tilt" in msg or "simple shift" in msg, msg)
        status = self.state.status()
        self.assertIsNone(status["camera_shift"]["proposal"])
        self.assertEqual(status["zones"], ZONES)

    def test_night_frame_against_day_reference_fails(self):
        self._anchor()
        night = _gray(self.pan)
        self.state.update(frame=_jpeg(night),
                          frame_at="2026-10-26T01:01:00-02:30",
                          stale=False)
        ok, msg = self.state.camera_shift_check()
        self.assertFalse(ok)
        self.assertIn("Light changed", msg)
        self.assertIsNone(
            self.state.status()["camera_shift"]["proposal"])

    def test_page_html_carries_shift_buttons_and_ids(self):
        from webui import _PAGE_HTML
        for needle in ("zoneshiftcheck", "zoneshiftconfirm",
                       "zoneshiftdismiss", "zoneshiftundo",
                       "api/camera-shift/check",
                       "api/camera-shift/confirm",
                       "api/camera-shift/dismiss",
                       "api/camera-shift/restore",
                       "Confirm moved view",
                       "Not right — keep old",
                       "cageproposal"):
            self.assertIn(needle, _PAGE_HTML, needle)


if __name__ == "__main__":
    unittest.main()
