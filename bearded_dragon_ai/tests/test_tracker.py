"""v1.10.0: cross-frame tracker (app/tracker.py).

One track for one animal. A still dragon is one continuing
track, not a new event every scan; a short obstruction does
not drop the track; a long absence does.
"""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from tracker import SpikeTracker, box_iou

UTC = timezone.utc


def t(seconds=0):
    return datetime(2026, 10, 24, 12, 0, 0, tzinfo=UTC) + timedelta(seconds=seconds)


class FakeDet:
    def __init__(self, box, confidence=0.9):
        self.box = box
        self.confidence = confidence
        self.label = "bearded_dragon"

    @property
    def center(self):
        return ((self.box[0] + self.box[2]) / 2,
                (self.box[1] + self.box[3]) / 2)


BOX = [0.60, 0.10, 0.85, 0.40]
BOX_MOVED = [0.65, 0.12, 0.90, 0.42]
BOX_FAR = [0.05, 0.60, 0.25, 0.90]


class TestBoxIou(unittest.TestCase):
    def test_identical_is_one(self):
        self.assertAlmostEqual(box_iou(BOX, BOX), 1.0)

    def test_disjoint_is_zero(self):
        self.assertEqual(box_iou(BOX, BOX_FAR), 0.0)

    def test_partial_between_zero_and_one(self):
        value = box_iou(BOX, BOX_MOVED)
        self.assertTrue(0.0 < value < 1.0)


class TestSpikeTracker(unittest.TestCase):
    def test_first_detection_starts_one_track(self):
        tracker = SpikeTracker({})
        report = tracker.update(t(), [FakeDet(BOX)])
        self.assertEqual(report["track_id"], 1)
        self.assertTrue(report["is_new"])
        self.assertTrue(report["is_new_event"])
        self.assertTrue(report["matched"])

    def test_still_animal_is_same_track_not_new_event(self):
        tracker = SpikeTracker({})
        tracker.update(t(), [FakeDet(BOX)])
        for seconds in (10, 20, 30, 40, 50, 60):
            report = tracker.update(t(seconds), [FakeDet(BOX)])
            self.assertEqual(report["track_id"], 1)
            self.assertFalse(report["is_new_event"])
            self.assertFalse(report["moved"])

    def test_small_move_is_same_track_and_flagged_moved(self):
        tracker = SpikeTracker({})
        tracker.update(t(), [FakeDet(BOX)])
        report = tracker.update(t(10), [FakeDet(BOX_MOVED)])
        self.assertEqual(report["track_id"], 1)
        self.assertTrue(report["moved"])

    def test_short_obstruction_keeps_track(self):
        tracker = SpikeTracker({"track_grace_seconds": 30})
        tracker.update(t(), [FakeDet(BOX)])
        missed = tracker.update(t(20), [])
        self.assertEqual(missed["track_id"], 1)
        self.assertFalse(missed["lost"])
        back = tracker.update(t(25), [FakeDet(BOX)])
        self.assertEqual(back["track_id"], 1)
        self.assertFalse(back["is_new_event"])

    def test_long_absence_loses_track_then_new_track(self):
        tracker = SpikeTracker({"track_grace_seconds": 30})
        tracker.update(t(), [FakeDet(BOX)])
        lost = tracker.update(t(40), [])
        self.assertTrue(lost["lost"])
        self.assertIsNone(lost["track_id"])
        report = tracker.update(t(50), [FakeDet(BOX)])
        self.assertEqual(report["track_id"], 2)
        self.assertTrue(report["is_new_event"])

    def test_best_detection_wins_when_two_boxes(self):
        tracker = SpikeTracker({})
        report = tracker.update(
            t(), [FakeDet(BOX_FAR, 0.5), FakeDet(BOX, 0.9)])
        self.assertEqual(report["box"], BOX)

    def test_no_detections_and_no_track_is_quiet(self):
        tracker = SpikeTracker({})
        report = tracker.update(t(), [])
        self.assertIsNone(report["track_id"])
        self.assertFalse(report["lost"])


if __name__ == "__main__":
    unittest.main()
