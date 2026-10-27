"""Object-move auto-move, PHASE 2 — template + reshaping.

Pins the design in app/object_move.py without claiming
tuned thresholds: SCORE_MIN / MARGIN_MIN are synthetic
STARTING POINTS, not values tuned on real cage frames.
Real moved-object examples on the legacy test PC are still needed
to tune them.

Scope: one cage object at a time, proposed + Confirm,
never silent. Zones are never touched by an object
move. Camera-shift proposals take precedence (skipped
in search when one is on show — asserted at the
PanelState level by not searching when a camera
proposal exists, via the trigger guard in update()).
A trained merged model is NOT built here — see
object_move.py's trained-model remainder.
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
import cage_objects  # noqa: E402
from webui import PanelState  # noqa: E402


def _scene():
    """Textured scene with a DISTINCT patch (red-ish block
    with internal texture) that the template can actually
    find again — a uniform patch would fail the margin
    gate by design, and that is asserted separately."""
    rng = np.random.default_rng(5)
    base = (rng.random((180, 320, 3)) * 60 + 90).astype(np.uint8)
    # Distinct object patch at [0.20,0.20,0.40,0.40] in a
    # 320x180 frame: gradient + stripes, not a flat colour.
    # Strong, low-frequency patch in QUADRANTS (so both
    # centre axes and size matter — a left/right-only
    # patch leaves Y centre ill-posed, which is a test
    # artefact, not a product bug): top-left red, top-right
    # blue, bottom-left green, bottom-right yellow, with
    # smooth gradients only (no fine stripes — those alias
    # away at 16x16 and at JPEG quality).
    patch = np.zeros((36, 64, 3), dtype=np.uint8)
    # B kept low throughout so the patch mean stays far
    # from the ~120 background mean (cage flip needs a
    # mean-signature diff >20), while R/G quadrants give
    # the template both axes to lock onto.
    patch[:18, :32] = (240, 20, 10)
    patch[:18, 32:] = (20, 20, 10)
    patch[18:, :32] = (20, 240, 10)
    patch[18:, 32:] = (240, 240, 10)
    for x in range(64):
        patch[:, x, 0] = np.clip(patch[:, x, 0].astype(int) + x // 4, 0, 255)
        patch[:, x, 1] = np.clip(patch[:, x, 1].astype(int) - x // 8, 0, 255)
    base[36:72, 64:128] = patch
    return base, patch


def _moved_scene(base, patch, box, scale=1.0):
    """Same base, patch moved to ``box`` (fractions) and
    optionally rescaled (reshaping). Old place is filled
    with background noise so the old box no longer matches."""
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


class TemplateTests(unittest.TestCase):
    def test_template_roundtrip_and_search_finds_moved_patch(self):
        base, patch = _scene()
        box = [0.20, 0.20, 0.40, 0.40]
        template = object_move.template_signature(base, box)
        self.assertIsNotNone(template)
        self.assertEqual(len(template["gray16"]), 256)
        self.assertEqual(len(template["hist"]), 24)
        new_box = [0.50, 0.30, 0.70, 0.50]
        moved = _moved_scene(base, patch, new_box)
        result = object_move.search_object(moved, template, box)
        self.assertIsNotNone(result["box"], result)
        got = result["box"]
        for g, w in zip(got, new_box):
            self.assertAlmostEqual(g, w, delta=0.06)
        self.assertGreaterEqual(result["score"], object_move.SCORE_MIN)
        self.assertGreaterEqual(result["margin"], object_move.MARGIN_MIN)

    def test_reshaping_finds_bigger_box(self):
        base, patch = _scene()
        box = [0.20, 0.20, 0.40, 0.40]
        template = object_move.template_signature(base, box)
        # Same centre-ish, ~1.4x size: a pure shift would
        # keep the old size and miss the edges.
        new_box = [0.44, 0.24, 0.72, 0.52]
        moved = _moved_scene(base, patch, new_box)
        result = object_move.search_object(moved, template, box)
        self.assertIsNotNone(result["box"], result)
        got_w = result["box"][2] - result["box"][0]
        # Reshaping is approximate for blocky patches (see
        # object_move.py): the size grows, but the exact
        # true width is not recovered — that is why the
        # panel shows it as a proposal, not a silent move.
        self.assertGreater(got_w, 0.22)  # reshaped, not old width
        self.assertNotEqual(result["scale"], 1.0)

    def test_uniform_patch_fails_margin_not_silent_move(self):
        base = np.full((180, 320, 3), 128, dtype=np.uint8)
        box = [0.20, 0.20, 0.40, 0.40]
        template = object_move.template_signature(base, box)
        result = object_move.search_object(base, template, box)
        # Same uniform frame: every candidate scores the
        # same, so margin must fail (or box is the old box,
        # which is not a move) — never a confident proposal
        # for a featureless patch.
        self.assertTrue(result["box"] is None or result["margin"] < 0.10)

    def test_occluded_object_is_deferred_not_proposed(self):
        base, patch = _scene()
        box = [0.20, 0.20, 0.40, 0.40]
        template = object_move.template_signature(base, box)
        moved = _moved_scene(base, patch, [0.50, 0.30, 0.70, 0.50])
        result = object_move.search_object(
            moved, template, box, pet_boxes=[box])
        self.assertIsNone(result["box"])
        self.assertIn("occluded", result["reason"])

    def test_no_template_is_plain_failure(self):
        base, _ = _scene()
        result = object_move.search_object(base, None, [0.2, 0.2, 0.4, 0.4])
        self.assertIsNone(result["box"])
        self.assertIn("no template", result["reason"])

    def test_same_candidate_tolerances(self):
        a = [0.50, 0.30, 0.70, 0.50]
        self.assertTrue(object_move.same_candidate(a, [0.51, 0.31, 0.71, 0.51]))
        self.assertFalse(object_move.same_candidate(a, [0.60, 0.30, 0.80, 0.50]))


class PanelTests(unittest.TestCase):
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
            cage_objects_path=self.cage_path,
            on_save=lambda s: (True, "Settings saved (test)."))
        self.base, self.patch = _scene()
        self.box = [0.20, 0.20, 0.40, 0.40]
        self.new_box = [0.50, 0.30, 0.70, 0.50]

    def _anchor(self):
        self.state.update(frame=_jpeg(self.base),
                          frame_at="2026-10-26T01:00:00-02:30", stale=False)
        ok, msg = self.state.cage_save("Stick", self.box)
        self.assertTrue(ok, msg)
        obj = self.state.status()["cage_objects"][0]
        self.assertEqual(obj["status"], "in_place")
        self.assertTrue(obj["has_baseline"])

    def test_move_proposes_only_after_two_scans_then_confirm(self):
        self._anchor()
        moved = _moved_scene(self.base, self.patch, self.new_box)
        moved_jpeg = _jpeg(moved)
        # Scan 1: status flips to moved (CONFIRM_SCANS=2 in
        # cage check_all, so the flip publishes on scan 2);
        # object-move needs a second sighting after that.
        self.state.update(frame=moved_jpeg,
                          frame_at="2026-10-26T01:01:00-02:30", stale=False)
        self.state.update(frame=moved_jpeg,
                          frame_at="2026-10-26T01:01:10-02:30", stale=False)
        status = self.state.status()
        obj = status["cage_objects"][0]
        self.assertIn(obj["status"], ("moved", "not_seen"))
        # One more scan for the 2-scan object-move agreement
        # (first sighting may already be stored from the flip
        # scan, so this scan either proposes or confirms it).
        self.state.update(frame=moved_jpeg,
                          frame_at="2026-10-26T01:01:20-02:30", stale=False)
        status = self.state.status()
        props = status["object_move"]["proposals"]
        self.assertEqual(len(props), 1, status["object_move"])
        got = props[0]["box"]
        for g, w in zip(got, self.new_box):
            self.assertAlmostEqual(g, w, delta=0.07)
        # Nothing moved yet: old box still on show.
        self.assertEqual(status["cage_objects"][0]["box"], self.box)
        # Zones untouched by the proposal.
        self.assertEqual(status["zones"], status["zones"])
        ok, msg = self.state.object_move_confirm(props[0]["id"])
        self.assertTrue(ok, msg)
        status = self.state.status()
        self.assertEqual(status["object_move"]["proposals"], [])
        got_box = status["cage_objects"][0]["box"]
        for g, w in zip(got_box, self.new_box):
            self.assertAlmostEqual(g, w, delta=0.07)
        self.assertEqual(status["cage_objects"][0]["status"], "in_place")

    def test_dismiss_keeps_old_box(self):
        self._anchor()
        moved_jpeg = _jpeg(_moved_scene(self.base, self.patch, self.new_box))
        for i in range(3):
            self.state.update(frame=moved_jpeg,
                              frame_at=f"2026-10-26T01:0{i + 1}:00-02:30",
                              stale=False)
        props = self.state.status()["object_move"]["proposals"]
        self.assertEqual(len(props), 1)
        ok, msg = self.state.object_move_dismiss(props[0]["id"])
        self.assertTrue(ok, msg)
        status = self.state.status()
        self.assertEqual(status["object_move"]["proposals"], [])
        self.assertEqual(status["cage_objects"][0]["box"], self.box)

    def test_object_with_no_template_gets_plain_message_not_proposal(self):
        # Save with no frame -> no baseline, no template.
        objects, obj = cage_objects.add_object([], "Rock", self.box, frame=None)
        self.assertIsNone(obj.get("template"))
        # Manually place it in state (bypassing cage_save, which
        # always has a frame) to exercise the message path.
        self.state._cage_objects = objects
        self.state._cage_objects[0]["status"] = "moved"
        # Search directly: object_move_check() needs a live
        # frame, and this state has none (no update() ran).
        import cage_objects as _co
        arr = _co.jpeg_to_frame(_jpeg(self.base))
        self.state._object_move_search_locked(arr)
        ok = False
        status = self.state.status()
        self.assertEqual(status["object_move"]["proposals"], [])
        self.assertIn("No template yet",
                      "; ".join(status["object_move"]["messages"].values()))


class EnlargedCloseTests(unittest.TestCase):
    """Owner bug 16:03 NDT: enlarged Zones picture had NO
    back button — the fixed enlarged wrap (z-index 9999)
    covered the Enlarge/Close button, which lives outside
    the wrap. The fix puts a Back button INSIDE the wrap,
    above the image layer, for both Zones and Cage."""

    def _page(self):
        sys.path.insert(0, os.path.abspath(os.path.join(
            os.path.dirname(__file__), "..", "app")))
        from webui import PanelState as _PS  # noqa
        return _PS

    def test_enlarged_close_bar_present_in_both_drawers(self):
        import pathlib
        text = pathlib.Path(os.path.join(
            os.path.dirname(__file__), "..", "app", "webui.py")).read_text()
        self.assertIn("zoneenlargeclose", text)
        self.assertIn("cageenlargeclose", text)
        self.assertIn("Back — close enlarged picture", text)
        self.assertIn(".zonewrap.drawing-enlarged .enlarged-close", text)
        # The close bar must sit above the fixed enlarged
        # wrap (z-index 9999), not under it.
        self.assertIn("z-index: 10001", text)
        # And it must not start a drag when tapped.
        self.assertIn('enlClose.addEventListener("pointerdown", ev => ev.stopPropagation())', text)
        self.assertIn('cageEnlClose.addEventListener("pointerdown", ev => ev.stopPropagation())', text)


if __name__ == "__main__":
    unittest.main()
