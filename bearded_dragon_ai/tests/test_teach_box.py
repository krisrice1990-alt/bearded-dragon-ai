"""The AI's unsure-band box on the phone's Teach picture (v1.12.79).

The bug: the Dragon Learner app's "Is this Spike?" showed the raw
frame with no box over Spike — the phone never received the box,
because the collector saved only the frame + confidence and threw
the box away.

Pinned end to end: the collector saves the box in a .json sidecar
beside the frame (never drawn into the frame — the frame is
training data); pruning takes the sidecar with its frame and
sweeps orphans; the teach listing carries the box; build_question
draws it on the SEALED VIEW COPY only — the opened picture carries
the dashed amber box, the stored frame bytes are untouched, the
meta field set stays closed (SPEC §4.2), and a frame without a
box publishes byte-identically to before.
"""
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

import teach_phone  # noqa: E402
from teach_phone import build_question, list_teach_frames, open_view  # noqa: E402
from uncertain import UncertainFrameCollector, normalise_box  # noqa: E402

TOKEN = "teach-box-test-token"
BOX = {"x": 0.5, "y": 0.1, "w": 0.4, "h": 0.3}
META_KEYS = {
    "type", "version", "question_id", "captured_at", "confidence",
    "enc", "view", "frame",
}


def jpeg_bytes(size=(800, 600), color=(90, 100, 80)):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def open_question(entry):
    sealed, meta = build_question(entry, TOKEN)
    from teach_phone import _b64url_decode
    plain = open_view(TOKEN, _b64url_decode(meta["enc"]["nonce"]),
                      sealed, _b64url_decode(meta["enc"]["tag"]))
    assert plain is not None
    return plain, meta


def is_amber(px):
    r, g, b = px[0], px[1], px[2]
    return r > 170 and 110 < g < 210 and b < 130


class TestNormaliseBox(unittest.TestCase):
    def test_valid_box_passes(self):
        self.assertEqual(normalise_box(BOX), BOX)

    def test_slight_overshoot_is_clamped(self):
        out = normalise_box({"x": 0.75, "y": 0.0, "w": 0.2505, "h": 0.5})
        self.assertIsNotNone(out)
        self.assertAlmostEqual(out["x"] + out["w"], 1.0)

    def test_rejects_unusable_boxes(self):
        for bad in (None, "box", [0.1, 0.1, 0.2, 0.2], {},
                    {"x": 0.1, "y": 0.1, "w": 0.2},               # missing h
                    {"x": -0.1, "y": 0.1, "w": 0.2, "h": 0.2},    # origin out
                    {"x": 0.1, "y": 0.1, "w": 0.0, "h": 0.2},     # zero size
                    {"x": 0.1, "y": 0.1, "w": 0.95, "h": 0.2},    # far corner out
                    {"x": float("nan"), "y": 0.1, "w": 0.2, "h": 0.2},
                    {"x": 0.1, "y": 0.1, "w": "wide", "h": 0.2}):
            self.assertIsNone(normalise_box(bad), bad)


class TestCollectorSidecar(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.collector = UncertainFrameCollector(self.dir, max_frames=10)

    def _save(self, conf=0.31, box=BOX, now=1_700_000_000):
        return self.collector.consider(
            jpeg_bytes(), conf, low=0.2, high=0.45, now=now, box=box)

    def test_box_written_as_sidecar(self):
        path = self._save()
        sidecar = path[:-len(".jpg")] + ".json"
        self.assertTrue(os.path.isfile(sidecar))
        with open(sidecar, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), {"box": BOX})
        # The frame itself is the untouched JPEG that was handed in.
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), jpeg_bytes())

    def test_no_box_no_sidecar(self):
        path = self._save(box=None)
        self.assertFalse(os.path.exists(path[:-len(".jpg")] + ".json"))

    def test_invalid_box_saves_frame_without_sidecar(self):
        path = self._save(box={"x": 2.0, "y": 0.0, "w": 0.5, "h": 0.5})
        self.assertTrue(os.path.isfile(path))
        self.assertFalse(os.path.exists(path[:-len(".jpg")] + ".json"))

    def test_out_of_band_saves_nothing(self):
        self.assertIsNone(self._save(conf=0.9))
        self.assertEqual(os.listdir(self.dir), [])

    def test_same_second_collision_keeps_own_box(self):
        first = self._save(box=BOX)
        other = {"x": 0.05, "y": 0.05, "w": 0.2, "h": 0.2}
        second = self._save(box=other)
        self.assertNotEqual(first, second)
        for path, want in ((first, BOX), (second, other)):
            with open(path[:-len(".jpg")] + ".json", encoding="utf-8") as fh:
                self.assertEqual(json.load(fh), {"box": want})

    def test_prune_takes_the_sidecar_with_the_frame(self):
        collector = UncertainFrameCollector(self.dir, max_frames=2)
        paths = [
            collector.consider(jpeg_bytes(), 0.31, low=0.2, high=0.45,
                               now=1_700_000_000 + 3600 * i, box=BOX)
            for i in range(3)
        ]
        self.assertFalse(os.path.exists(paths[0]))
        self.assertFalse(os.path.exists(paths[0][:-len(".jpg")] + ".json"))
        for path in paths[1:]:
            self.assertTrue(os.path.isfile(path))
            self.assertTrue(os.path.isfile(path[:-len(".jpg")] + ".json"))

    def test_orphan_sidecar_is_swept_on_next_save(self):
        path = self._save()
        sidecar = path[:-len(".jpg")] + ".json"
        os.remove(path)  # what feedback's filing does to the frame
        self._save(now=1_700_003_600)
        self.assertFalse(os.path.exists(sidecar))


class TestListingCarriesBox(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.collector = UncertainFrameCollector(self.dir, max_frames=10)

    def test_entry_carries_the_sidecar_box(self):
        self.collector.consider(jpeg_bytes(), 0.31, low=0.2, high=0.45,
                                now=1_700_000_000, box=BOX)
        (entry,) = list_teach_frames(self.dir)
        self.assertEqual(entry["box"], BOX)
        self.assertFalse(entry["requested"])

    def test_entry_without_sidecar_has_no_box(self):
        self.collector.consider(jpeg_bytes(), 0.31, low=0.2, high=0.45,
                                now=1_700_000_000)
        (entry,) = list_teach_frames(self.dir)
        self.assertNotIn("box", entry)

    def test_corrupt_sidecar_costs_the_box_not_the_question(self):
        path = self.collector.consider(
            jpeg_bytes(), 0.31, low=0.2, high=0.45,
            now=1_700_000_000, box=BOX)
        with open(path[:-len(".jpg")] + ".json", "w", encoding="utf-8") as fh:
            fh.write("{not json")
        (entry,) = list_teach_frames(self.dir)
        self.assertNotIn("box", entry)

    def test_requested_entries_never_carry_a_box(self):
        entry = teach_phone.save_requested_frame(self.dir, jpeg_bytes())
        (listed,) = [e for e in list_teach_frames(self.dir)
                     if e["filename"] == entry["filename"]]
        self.assertTrue(listed["requested"])
        self.assertNotIn("box", listed)


class TestBuildQuestionDraws(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.collector = UncertainFrameCollector(self.dir, max_frames=10)

    def _entry(self, box=BOX):
        path = self.collector.consider(
            jpeg_bytes(), 0.31, low=0.2, high=0.45,
            now=1_700_000_000, box=box)
        (entry,) = [e for e in list_teach_frames(self.dir)
                    if e["path"] == path]
        return entry

    def test_box_is_drawn_on_the_opened_picture(self):
        from PIL import Image
        entry = self._entry()
        plain, meta = open_question(entry)
        img = Image.open(io.BytesIO(plain)).convert("RGB")
        self.assertEqual(img.size, (800, 600))
        # Box {0.5, 0.1, 0.4, 0.3} on 800x600: corners (400, 60) to
        # (720, 240). The first dash of the top edge starts at the
        # corner; its middle is amber. The box interior is NOT
        # filled — the centre keeps the frame's own colour.
        self.assertTrue(is_amber(img.getpixel((408, 60))),
                        img.getpixel((408, 60)))
        self.assertTrue(is_amber(img.getpixel((400, 68))),
                        img.getpixel((400, 68)))
        centre = img.getpixel((560, 150))
        self.assertFalse(is_amber(centre), centre)
        for got, want in zip(centre, (90, 100, 80)):
            self.assertAlmostEqual(got, want, delta=12)

    def test_no_box_publishes_byte_identical_view(self):
        entry = self._entry(box=None)
        plain, _meta = open_question(entry)
        with open(entry["path"], "rb") as fh:
            self.assertEqual(plain, fh.read())

    def test_meta_field_set_stays_closed(self):
        for box in (BOX, None):
            entry = self._entry(box=box)
            _plain, meta = open_question(entry)
            self.assertEqual(set(meta), META_KEYS)

    def test_stored_frame_is_never_drawn_on(self):
        entry = self._entry()
        before = open(entry["path"], "rb").read()
        open_question(entry)
        self.assertEqual(open(entry["path"], "rb").read(), before)

    def test_unusable_box_on_entry_is_ignored(self):
        entry = self._entry(box=None)
        entry["box"] = {"x": 5.0, "y": 5.0, "w": 1.0, "h": 1.0}
        plain, _meta = open_question(entry)
        with open(entry["path"], "rb") as fh:
            self.assertEqual(plain, fh.read())


if __name__ == "__main__":
    unittest.main()
